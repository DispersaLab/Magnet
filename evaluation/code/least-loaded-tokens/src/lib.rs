//! Least-loaded (active-tokens) affinity plugin for magnet.
//!
//! # Configuration (via WASI environment variables)
//!
//! | Variable                    | Required | Default | Description |
//! |-----------------------------|----------|---------|-------------|
//! | `TOKENIZER_PATH`            | yes      | —       | Path to `tokenizer.json` (WASI filesystem). |
//! | `TOKENIZER_CONFIG_PATH`     | no       | —       | Path to `tokenizer_config.json` (chat template). |
//! | `DEFAULT_MAX_OUTPUT_TOKENS` | no       | `250`   | Fallback output token estimate added to `cost` when `max_tokens`/`max_completion_tokens` is absent from the request body. |

use std::sync::OnceLock;

#[cfg(target_arch = "wasm32")]
wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../../magnet/src/wit/affinity-strategy.wit",
});

#[cfg(target_arch = "wasm32")]
use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};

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

    fn on_backend_event(_instance_id: u32, _payload: Vec<u8>) {}

    fn init() {
        get_state();
    }
}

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

struct PluginState {
    tokenizer: TokenizerImpl,
    // Fallback max output token
    default_max_output_tokens: u64,
}

static STATE: OnceLock<PluginState> = OnceLock::new();

fn get_state() -> &'static PluginState {
    STATE.get_or_init(|| {
        let default_max_output_tokens: u64 = std::env::var("DEFAULT_MAX_OUTPUT_TOKENS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(250);
        PluginState {
            tokenizer: TokenizerImpl::load(),
            default_max_output_tokens,
        }
    })
}

pub fn score_instances_impl(body: &[u8], instance_loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    let state = get_state();
    let (tokens, output_tokens) = match serde_json::from_slice::<serde_json::Value>(body) {
        Ok(ref v) => (
            extract_and_tokenize(v, state),
            count_output_tokens(v, state.default_max_output_tokens),
        ),
        Err(_) => {
            eprintln!("least-loaded-plugin: failed to parse request body as JSON");
            (vec![], 0)
        }
    };

    // cost = 0 on tokenization failure so the load signal isn't distorted (an empty
    // Vec would trigger the host fallback with cost = 1).
    let cost = if tokens.is_empty() {
        0
    } else {
        tokens.len() as u64 + output_tokens
    };

    // With a single active instance routing is trivial.
    if instance_loads.len() == 1 {
        return vec![InstanceScore {
            instance_id: instance_loads[0].instance_id,
            score: 0.0,
            cost,
        }];
    }

    instance_loads
        .iter()
        .map(|il| InstanceScore {
            instance_id: il.instance_id,
            score: 1.0 / (il.active_cost as f64 + 1.0),
            cost,
        })
        .collect()
}

fn count_output_tokens(value: &serde_json::Value, default: u64) -> u64 {
    value
        .get("max_completion_tokens")
        .and_then(|v| v.as_i64())
        .or_else(|| value.get("max_tokens").and_then(|v| v.as_i64()))
        .filter(|&n| n >= 0)
        .map(|n| n as u64)
        .unwrap_or(default)
}

pub struct TokenizerImpl {
    pub tokenizer: tokenizers::Tokenizer,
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
                let mut env = minijinja::Environment::new();
                if let Err(e) = env.add_template_owned("chat", tmpl) {
                    eprintln!("least-loaded-plugin: failed to compile chat template: {}", e);
                    return None;
                }
                Some(env)
            });
        Self { tokenizer, chat_env }
    }

    pub fn tokenize_text(&self, text: &str) -> Vec<u32> {
        match self.tokenizer.encode(text, false) {
            Ok(enc) => enc.get_ids().to_vec(),
            Err(e) => {
                eprintln!("least-loaded-plugin: tokenization failed: {}", e);
                vec![]
            }
        }
    }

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
                eprintln!("least-loaded-plugin: chat template rendering failed: {}", e);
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
    eprintln!("least-loaded-plugin: request has neither 'prompt' nor 'messages' field");
    vec![]
}
