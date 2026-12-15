# llm-kvcache-affinity

WASM affinity plugin for [magnet](../../../magnet/) implementing KV-cache-aware
routing for LLM workloads on vLLM.

Compiled as a WASM component (`wasm32-wasip2`) and loaded by `magnet-bin` at runtime via the
`plugin.affinity_plugin` config field.

## How it works

For each incoming request, the plugin:

1. Parses the request body (`/v1/completions` or `/v1/chat/completions`)
2. Tokenizes the prompt using the configured HuggingFace tokenizer
3. Computes the `sha256_cbor` block hash chain (identical to vLLM's internal algorithm)
4. Queries the host-state KV store for each block hash (populated by `on_backend_event`)
5. Counts consecutive prefix cache hits per backend
6. Returns scores: `hits × block_size − LOAD_PENALTY × active_cost`

On tokenization or template error: logs the error and returns an empty score list.
magnet then falls back to least-loaded routing (selects the backend with the lowest
`active_cost`, tracking `cost=1` for the duration of the request).

## KV-cache events

The plugin receives raw MsgPack `KVEventBatch` bytes from vLLM via ZMQ (forwarded by
magnet's ZMQ transport). Expected format:

```
[ts: f64, events: [
  ["BlockStored",    [hash_u64, ...], parent, [tokens], block_size, lora, medium],
  ["BlockRemoved",   [hash_u64, ...], medium],
  ["AllBlocksCleared"],
]]
```

Block hashes must be `u64` (last 8 bytes of SHA-256, big-endian), which requires
`VLLM_KV_EVENTS_USE_INT_BLOCK_HASHES=1` on the vLLM side.

## Build

```bash
# WASM release build
cargo build --release --target wasm32-wasip2

# Host tests (hasher, MsgPack parsing, host_state mock, tokenizer)
cargo test
```

**Note on WIT path:** `src/lib.rs` references
`../../../magnet/src/wit/affinity-strategy.wit`. Update this path if
`magnet` is renamed.

## Configuration — WASI environment variables

Set these via `plugin.wasi_env` in the magnet config YAML:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `PYTHON_HASH_SEED` | **yes** | — | Must match `PYTHONHASHSEED` on the vLLM process |
| `KV_BLOCK_SIZE` | no | `16` | Must match `--block-size` on vLLM |
| `LOAD_PENALTY` | no | `0.1` | Weight of active_cost in scoring |
| `TOKENIZER_PATH` | **yes** | — | Absolute path to `tokenizer.json` (WASI filesystem) |
| `TOKENIZER_CONFIG_PATH` | no | — | Absolute path to `tokenizer_config.json` (chat template) |

Expose the host tokenizer directory read-only inside the WASM guest with `wasi_dirs`:

```yaml
plugin:
  affinity_plugin: "/opt/magnet/llm_kvcache_affinity.wasm"
  wasm_pool_size: 4
  wasi_env:
    PYTHON_HASH_SEED: "42"
    KV_BLOCK_SIZE: "16"
    LOAD_PENALTY: "0.01"
    TOKENIZER_PATH: "/tokenizer/tokenizer.json"
    TOKENIZER_CONFIG_PATH: "/tokenizer/tokenizer_config.json"
  wasi_dirs:
    "/path/to/model": "/tokenizer"
```

## vLLM requirements

```bash
PYTHONHASHSEED=42 \
VLLM_KV_EVENTS_USE_INT_BLOCK_HASHES=1 \
  vllm serve <model> \
    --enable-prefix-caching \
    --prefix-caching-hash-algo sha256_cbor \
    --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}'
```

Magnet subscribes to vLLM's live event publisher on `5557` and requests replay on the configured `5558` endpoint.

```yaml
event_transport:
  type: zmq
  pub_port: 5557
  replay_port: 5558
```

## Dependencies

| Crate | Purpose |
| --- | --- |
| `tokenizers` (`fancy-regex` on host; `+unstable_wasm` on wasm32) | HuggingFace tokenizer |
| `minijinja` | Jinja2 chat template rendering |
| `sha2` + `ciborium` | SHA-256/CBOR block hash (`sha256_cbor` algorithm) |
| `rmpv` | MsgPack `KVEventBatch` deserialization |
| `serde_json` | Request body parsing |
| `wit-bindgen` | WIT component model bindings |
