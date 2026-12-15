# Affinity Plugin

Magnet supports routing plugins written in any language that compiles to the **WASM Component Model** (`wasm32-wasip2`). The plugin implements a small WIT interface and is loaded at runtime via `wasmtime`.

---

## WIT Interface

Source file: [`src/wit/affinity-strategy.wit`](../src/wit/affinity-strategy.wit)

```wit
package magnet:affinity@0.1.0;

world affinity-plugin {
    import host-state;   // shared KV store provided by the host
    export affinity;     // scoring logic to implement
}
```

### `interface affinity` — **export**

| Function | When called |
|---|---|
| `init()` | Once when the instance is created. Use it to initialize the plugin's state, if any. |
| `score-instances(headers, body, loads) -> list<instance-score>` | On every incoming request. Returns one score per backend; Magnet picks the highest. |
| `on-backend-event(instance-id, payload)` | When a backend sends an event (eviction, cache-fill, …). The payload is raw bytes as received from the transport. |

**Records:**

```wit
record instance-load {
    instance-id: u32,   // backend ID assigned by Magnet
    active-cost: u64,   // cumulative cost of in-flight requests
}

record instance-score {
    instance-id: u32,
    score: f64,         // higher = more preferred
    cost: u64,          // cost added to the counter while the response is in-flight
}
```

### `interface host-state` — **import**

Per-instance KV store shared across all pool slots:

| Function | Semantics |
|---|---|
| `query(instance-id, key) -> option<list<u8>>` | Read a value |
| `store(instance-id, key, value)` | Write / overwrite |
| `delete(instance-id, key)` | Remove a key |
| `clear(instance-id)` | Wipe the entire map for an instance |
| `test-and-set(instance-id, key, value) -> option<list<u8>>` | Atomically insert if absent. Returns `none` on insertion or the existing value. |

---

## Writing a plugin in Rust

### 1. Project layout

```
my-plugin/
  Cargo.toml
  src/
    lib.rs
```

**`Cargo.toml`** — note `forced-target` and `crate-type = ["cdylib"]`:

```toml
cargo-features = ["per-package-target"]

[package]
name = "my-plugin"
version = "0.1.0"
edition = "2024"
forced-target = "wasm32-wasip2"

[lib]
crate-type = ["cdylib"]

[dependencies]
wit-bindgen = "0.57.1"
```

### 2. Implementation

```rust
// src/lib.rs
wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../src/wit/affinity-strategy.wit",  // relative to Cargo.toml
});

use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};

struct MyPlugin;

impl Guest for MyPlugin {
    fn init() {
        // Initialize plugin state here, if any. Leave empty otherwise.
    }

    fn score_instances(
        _headers: Vec<(String, String)>,
        _body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        instance_loads
            .iter()
            .map(|l| InstanceScore {
                instance_id: l.instance_id,
                score: 1.0 / (l.active_cost as f64 + 1.0),
                cost: 1,
            })
            .collect()
    }

    fn on_backend_event(instance_id: u32, payload: Vec<u8>) {
        // parse payload and update state via host-state imports
        // e.g.: magnet::affinity::host_state::store(instance_id, key, value);
    }
}

export!(MyPlugin);
```

Using the KV store inside `on_backend_event`:

```rust
use magnet::affinity::host_state as kv;

fn on_backend_event(instance_id: u32, payload: Vec<u8>) {
    // recommended payload format: {"type":"cached","media_ids":["abc","def"]}
    kv::store(instance_id, b"last_event".to_vec(), payload);
}
```

### 3. Build

For a workspace member, run `cargo build -p my-plugin --release` from `magnet/`.
For a standalone crate, run `cargo +nightly build --release --target wasm32-wasip2`
from the crate directory with the WASI target installed and the WIT path set as above.

---

## Configuration

In `config.yaml`:

```yaml
plugin:
  affinity_plugin: "./path/to/my_plugin.wasm"
  wasm_pool_size: 2          # concurrent WASM instances (default: 1)
  affinity_plugin_timeout_ms: 5000   # 0 = no timeout

  # Environment variables forwarded into the WASM component's WASI context.
  wasi_env:
    MY_SETTING: "value"

  # Host filesystem directories to preopen read-only inside the WASM sandbox.
  # Required if the plugin reads files (e.g. a tokenizer model).
  # Keys are absolute host paths; values are the paths the plugin sees.
  wasi_dirs:
    "/path/to/model": "/path/to/model"
```

`wasi_env` and `wasi_dirs` both default to empty and are optional. Plugins that do not access the filesystem do not need `wasi_dirs`.

If `plugin` is omitted, the built-in **no-op** strategy assigns equal scores and unit cost.

### Resilience

If a plugin call traps (e.g. due to a panic or epoch timeout), the affected pool slot is **automatically re-instantiated** before the next request — a trapped WASM component cannot be reused. The slot is recreated with the same `wasi_env` and `wasi_dirs` settings. Other pool slots are unaffected.

---

## Event Transport

`on_backend_event` is invoked whenever an event arrives from a backend. The delivery mechanism is configured with `event_transport`:

```yaml
# Backends call POST /event/{backend_id} on the scheduler
event_transport:
  type: http

# Scheduler polls GET /events on each backend at a fixed interval
event_transport:
  type: poll
  interval_ms: 500   # default: 1000

# Magnet subscribes to each backend's PUB socket. Replay is optional.
event_transport:
  type: zmq
  pub_port: 5557
  replay_port: 5558

# No transport; on_backend_event is never called (default)
event_transport:
  type: none
```

### Payload format

The payload is opaque: Magnet forwards the raw bytes to the plugin without interpretation. Recommended structure:

```json
{ "type": "evicted", "media_ids": ["abc", "def"] }
{ "type": "cached",  "media_ids": ["abc"] }
```

### HTTP endpoint (`type: http`)

| Method | Path | Body |
|---|---|---|
| `POST` | `/event/{backend_idx}` | raw bytes (e.g. JSON) |

`backend_idx` is the 0-based index into the `backends` array in config. The scheduler translates it internally to the real `instance_id` used by the plugin.

Returns `200 OK` for a valid index, `404` otherwise.

---

## Reporting cache hits and misses

When a backend completes a request via `POST /api/complete/{request_id}`, it can set an `X-Cache` header to signal whether the result was served from a local cache:

| Header value | Meaning |
|---|---|
| `X-Cache: HIT` | All data for this request came from the backend's local cache |
| `X-Cache: MISS` | At least one item required a remote fetch (e.g. database) |

Magnet uses `X-Cache` to update the request-level counters in `GET /metrics`. The callback body is streamed to the original client. Only callbacks carrying the header contribute to the cache counters.

**Example (Rust/reqwest):**

```rust
client
    .post(&complete_url)
    .header("content-type", "application/json")
    .header("x-cache", if all_cached { "HIT" } else { "MISS" })
    .body(response_body)
    .send()
    .await?;
```

---

## Bundled example plugins

See [`plugins/`](../plugins/):

| Plugin | Strategy |
|---|---|
| `round-robin` | Cycles through backends in order, ignores load |
| `least-loaded` | Score = `1 / (active_cost + 1)`, prefers the least loaded backend |
