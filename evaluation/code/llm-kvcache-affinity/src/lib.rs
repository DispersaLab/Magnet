//! LLM KV-cache affinity plugin for magnet.
//!
//! Implements `score_instances` and `on_backend_event` for vLLM-based workloads.
//!
//! # Key design: block hash format
//!
//! vLLM computes block hashes as SHA-256(CBOR([parent_hash, token_ids, extra_keys])).
//! When `VLLM_KV_EVENTS_USE_INT_BLOCK_HASHES=1` is set, vLLM sends block hashes
//! over ZMQ as u64 integers — specifically the LAST 8 bytes of the 32-byte SHA-256
//! digest interpreted as big-endian u64 (vLLM's `int_to_hash`).
//!
//! - `on_backend_event`: receives u64 hashes from vLLM ZMQ events, stores them in
//!   host-state as 8-byte big-endian keys.
//! - `score_instances`: recomputes the SHA-256 chain locally for the request, queries
//!   host-state with the same 8-byte key (hash[24..32] = last 8 bytes = vLLM's u64).
//! - First miss stops prefix counting (consecutive prefix cache matching).
//!
//! # Configuration (via WASI environment variables)
//!
//! | Variable               | Required | Default | Description |
//! |------------------------|----------|---------|-------------|
//! | `PYTHON_HASH_SEED`     | yes      | —       | Must match `PYTHONHASHSEED` on vLLM. |
//! | `KV_BLOCK_SIZE`        | no       | `16`    | Must match `--block-size` on vLLM. |
//! | `LOAD_PENALTY`         | no       | `0.1`   | Weight of active cost in scoring. |
//! | `TOKENIZER_PATH`       | yes      | —       | Path to `tokenizer.json` (WASI filesystem). |
//! | `TOKENIZER_CONFIG_PATH`| no       | —       | Path to `tokenizer_config.json` (chat template). |
//! | `DEFAULT_MAX_OUTPUT_TOKENS` | no  | `250`   | Fallback output token estimate added to `cost` when `max_tokens`/`max_completion_tokens` is absent from the request body. |
//!
//! # Scoring formula
//!
//! ```text
//! score(i) = (consecutive_prefix_hits(i) × block_size) − LOAD_PENALTY × active_cost(i)
//! cost(i)  = total_input_tokens + max_completion_tokens
//! ```

use std::sync::OnceLock;

// ── WIT bindings and WASM exports (WASM target only) ─────────────────────────

#[cfg(target_arch = "wasm32")]
wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../../magnet/src/wit/affinity-strategy.wit",
});

#[cfg(target_arch = "wasm32")]
use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};

#[cfg(target_arch = "wasm32")]
use magnet::affinity::host_state;

#[cfg(target_arch = "wasm32")]
struct Plugin;

#[cfg(target_arch = "wasm32")]
export!(Plugin);

#[cfg(target_arch = "wasm32")]
impl Guest for Plugin {
    fn score_instances(
        _headers: Vec<(String, String)>,
        body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        score_instances_impl(&body, &instance_loads)
    }

    fn on_backend_event(instance_id: u32, payload: Vec<u8>) {
        let Ok(batch) = rmpv::decode::read_value(&mut payload.as_slice()) else {
            return;
        };
        apply_event_batch(instance_id, &batch);
    }

    fn init() {
        // Eagerly build PluginState (tokenizer + compiled chat template) so the
        // first score_instances call on this instance doesn't pay a cold-start.
        get_state();
    }
}

// ── Mock host_state for host (non-WASM) builds and tests ─────────────────────

#[cfg(not(target_arch = "wasm32"))]
pub mod host_state {
    use std::collections::HashMap;
    use std::sync::{LazyLock, Mutex};

    static KV: LazyLock<Mutex<HashMap<(u32, Vec<u8>), Vec<u8>>>> =
        LazyLock::new(|| Mutex::new(HashMap::new()));

    pub fn query(instance_id: u32, key: &[u8]) -> Option<Vec<u8>> {
        KV.lock()
            .unwrap()
            .get(&(instance_id, key.to_vec()))
            .cloned()
    }

    pub fn store(instance_id: u32, key: &[u8], value: &[u8]) {
        KV.lock()
            .unwrap()
            .insert((instance_id, key.to_vec()), value.to_vec());
    }

    pub fn delete(instance_id: u32, key: &[u8]) {
        KV.lock().unwrap().remove(&(instance_id, key.to_vec()));
    }

    pub fn clear(instance_id: u32) {
        KV.lock().unwrap().retain(|(id, _), _| *id != instance_id);
    }
}

// ── Type stubs for host builds ────────────────────────────────────────────────

#[cfg(not(target_arch = "wasm32"))]
pub struct InstanceLoad {
    pub instance_id: u32,
    pub active_cost: u64,
}

#[cfg(not(target_arch = "wasm32"))]
pub struct InstanceScore {
    pub instance_id: u32,
    pub score: f64,
    pub cost: u64,
}

// ── Plugin state ──────────────────────────────────────────────────────────────

struct PluginState {
    block_size: usize,
    load_penalty: f64,
    /// SHA-256(CBOR(PYTHONHASHSEED_string)) — zero parent of the hash chain.
    none_hash: [u8; 32],
    tokenizer: TokenizerImpl,
    // Fallback max output token
    default_max_output_tokens: u64,
}

static STATE: OnceLock<PluginState> = OnceLock::new();

fn get_state() -> &'static PluginState {
    STATE.get_or_init(|| {
        let seed = std::env::var("PYTHON_HASH_SEED")
            .expect("PYTHON_HASH_SEED is required (must match PYTHONHASHSEED on vLLM process)");
        let block_size: usize = std::env::var("KV_BLOCK_SIZE")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(16);
        let load_penalty: f64 = std::env::var("LOAD_PENALTY")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(0.1);
        let default_max_output_tokens: u64 = std::env::var("DEFAULT_MAX_OUTPUT_TOKENS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(250);

        assert!(block_size > 0, "KV_BLOCK_SIZE must be > 0");

        PluginState {
            block_size,
            load_penalty,
            none_hash: compute_none_hash(&seed),
            tokenizer: TokenizerImpl::load(),
            default_max_output_tokens,
        }
    })
}

// ── Core scoring logic (platform-independent) ─────────────────────────────────

fn count_output_tokens(value: &serde_json::Value, default: u64) -> u64 {
    value.get("max_completion_tokens").and_then(|v| v.as_i64())
        .or_else(|| value.get("max_tokens").and_then(|v| v.as_i64()))
        .filter(|&n| n >= 0)
        .map(|n| n as u64)
        .unwrap_or(default)
}

pub fn score_instances_impl(body: &[u8], instance_loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    let state = get_state();
    let Ok(value) = serde_json::from_slice::<serde_json::Value>(body) else {
        eprintln!("llm-plugin: failed to parse request body as JSON");
        return vec![];
    };
    let tokens = extract_and_tokenize(&value, state);

    if tokens.is_empty() {
        return vec![];
    }

    let cost = tokens.len() as u64 + count_output_tokens(&value, state.default_max_output_tokens);

    // With a single active instance routing is trivial — skip the hash chain and all
    // host_state queries to avoid unnecessary mutex contention on the host side.
    if instance_loads.len() == 1 {
        return vec![InstanceScore {
            instance_id: instance_loads[0].instance_id,
            score: 0.0,
            cost,
        }];
    }

    let block_hashes = compute_hashes(&tokens, state.block_size, &state.none_hash);

    instance_loads
        .iter()
        .map(|il| {
            let hits = count_cache_hits(il.instance_id, &block_hashes);
            InstanceScore {
                instance_id: il.instance_id,
                score: (hits * state.block_size) as f64
                    - state.load_penalty * il.active_cost as f64,
                cost,
            }
        })
        .collect()
}

// ── Tokenization ──────────────────────────────────────────────────────────────

pub struct TokenizerImpl {
    pub tokenizer: tokenizers::Tokenizer,
    /// Chat template parsed once at load (registered under the name "chat").
    /// `None` when no `TOKENIZER_CONFIG_PATH`/`chat_template` is configured.
    pub chat_env: Option<minijinja::Environment<'static>>,
}

impl TokenizerImpl {
    pub fn load() -> Self {
        let path = std::env::var("TOKENIZER_PATH")
            .expect("TOKENIZER_PATH is required (path to tokenizer.json on WASI filesystem)");
        let tokenizer = tokenizers::Tokenizer::from_file(&path)
            .unwrap_or_else(|e| panic!("failed to load tokenizer from {}: {}", path, e));
        let chat_env = std::env::var("TOKENIZER_CONFIG_PATH")
            .ok()
            .and_then(|p| std::fs::read_to_string(p).ok())
            .and_then(|s| {
                let v: serde_json::Value = serde_json::from_str(&s).ok()?;
                v.get("chat_template")?.as_str().map(str::to_owned)
            })
            .and_then(|tmpl| {
                // Parse the Jinja template once here, not on every score call.
                let mut env = minijinja::Environment::new();
                if let Err(e) = env.add_template_owned("chat", tmpl) {
                    eprintln!("llm-plugin: failed to compile chat template: {}", e);
                    return None;
                }
                Some(env)
            });
        Self {
            tokenizer,
            chat_env,
        }
    }

    /// On error: log + return empty Vec → least-loaded fallback.
    pub fn tokenize_text(&self, text: &str) -> Vec<u32> {
        match self.tokenizer.encode(text, false) {
            Ok(enc) => enc.get_ids().to_vec(),
            Err(e) => {
                eprintln!("llm-plugin: tokenization failed: {}", e);
                vec![]
            }
        }
    }

    /// On error or missing template: return None → least-loaded fallback.
    pub fn apply_chat_template(
        &self,
        messages: &[serde_json::Value],
        add_generation_prompt: bool,
    ) -> Option<String> {
        let tmpl = self.chat_env.as_ref()?.get_template("chat").ok()?;
        let ctx = minijinja::context! {
            messages              => messages,
            add_generation_prompt => add_generation_prompt,
        };
        match tmpl.render(ctx) {
            Ok(s) => Some(s),
            Err(e) => {
                eprintln!("llm-plugin: chat template rendering failed: {}", e);
                None
            }
        }
    }
}

fn extract_and_tokenize(value: &serde_json::Value, state: &PluginState) -> Vec<u32> {
    if let Some(prompt) = value.get("prompt").and_then(|v| v.as_str()) {
        return state.tokenizer.tokenize_text(prompt);
    }
    if let Some(messages) = value.get("messages").and_then(|v| v.as_array()) {
        let add_gen = value
            .get("add_generation_prompt")
            .and_then(|v| v.as_bool())
            .unwrap_or(true);
        let Some(text) = state.tokenizer.apply_chat_template(messages, add_gen) else {
            return vec![];
        };
        return state.tokenizer.tokenize_text(&text);
    }
    eprintln!("llm-plugin: request has neither 'prompt' nor 'messages' field");
    vec![]
}

// ── Block hashing (vLLM v0.11+ sha256_cbor algorithm) ────────────────────────

/// SHA-256(CBOR(seed_string)) — vLLM's NONE_HASH.
///
/// Requires `PYTHONHASHSEED` fixed on vLLM; without it hashes are non-reproducible.
pub fn compute_none_hash(seed: &str) -> [u8; 32] {
    use ciborium::Value as Cbor;
    use sha2::{Digest, Sha256};
    let mut buf = Vec::new();
    ciborium::into_writer(&Cbor::Text(seed.to_string()), &mut buf).unwrap();
    Sha256::digest(&buf).into()
}

/// Compute SHA-256 block hash chain for `tokens`.
///
/// Each hash = SHA-256(CBOR([parent_bytes, token_ids, null])).
/// Partial blocks (< block_size) are discarded, identical to vLLM.
pub fn compute_hashes(tokens: &[u32], block_size: usize, none_hash: &[u8; 32]) -> Vec<[u8; 32]> {
    use ciborium::Value as Cbor;
    use sha2::{Digest, Sha256};
    if tokens.is_empty() || block_size == 0 {
        return vec![];
    }
    let mut parent = *none_hash;
    let mut hashes = Vec::new();
    for chunk in tokens.chunks(block_size) {
        if chunk.len() < block_size {
            break;
        }
        let payload = Cbor::Array(vec![
            Cbor::Bytes(parent.to_vec()),
            Cbor::Array(chunk.iter().map(|&t| Cbor::Integer(t.into())).collect()),
            Cbor::Null,
        ]);
        let mut buf = Vec::new();
        ciborium::into_writer(&payload, &mut buf).unwrap();
        let digest: [u8; 32] = Sha256::digest(&buf).into();
        hashes.push(digest);
        parent = digest;
    }
    hashes
}

/// Count consecutive prefix cache hits for this instance.
///
/// Key = hash[24..32] (last 8 bytes of SHA-256 = the u64 key vLLM sent via ZMQ).
pub fn count_cache_hits(instance_id: u32, block_hashes: &[[u8; 32]]) -> usize {
    let mut hits = 0;
    for hash in block_hashes {
        let key = &hash[24..32];
        if host_state::query(instance_id, key).is_none() {
            break;
        }
        hits += 1;
    }
    hits
}

// ── KV event parsing (MsgPack KVEventBatch from vLLM) ────────────────────────

pub fn apply_event_batch(instance_id: u32, value: &rmpv::Value) {
    let Some(arr) = value.as_array() else { return };
    let Some(events) = arr.get(1).and_then(|v| v.as_array()) else {
        return;
    };
    for event in events {
        apply_single_event(instance_id, event);
    }
}

pub fn apply_single_event(instance_id: u32, value: &rmpv::Value) {
    let Some(arr) = value.as_array() else { return };
    let Some(tag) = arr.first().and_then(|v| v.as_str()) else {
        return;
    };

    match tag {
        "BlockStored" => {
            if let Some(hashes) = arr.get(1).and_then(|v| v.as_array()) {
                for h in hashes {
                    if let Some(hash_u64) = msgpack_as_u64(h) {
                        host_state::store(instance_id, &hash_u64.to_be_bytes(), b"1");
                    }
                }
            }
        }
        "BlockRemoved" => {
            if let Some(hashes) = arr.get(1).and_then(|v| v.as_array()) {
                for h in hashes {
                    if let Some(hash_u64) = msgpack_as_u64(h) {
                        host_state::delete(instance_id, &hash_u64.to_be_bytes());
                    }
                }
            }
        }
        "AllBlocksCleared" => {
            host_state::clear(instance_id);
        }
        _ => {}
    }
}

pub fn msgpack_as_u64(v: &rmpv::Value) -> Option<u64> {
    v.as_u64().or_else(|| v.as_i64().map(|n| n as u64))
}

#[cfg(test)]
mod tests;
