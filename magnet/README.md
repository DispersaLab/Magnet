# magnet

**magnet** is an HTTP request scheduler that routes traffic across *N* backends using a pluggable affinity strategy compiled to WebAssembly. It runs in two dispatch modes that map directly onto two deployment models:

| Mode | Deployment model | How it works |
|------|------------------|--------------|
| **`push-pull`** | **Serverless** | magnet holds a per-backend queue; backends (e.g. on-demand serverless instances) **pull** work when ready and stream results back. Workers can scale to zero between pulls; magnet holds no long-lived connection to them. |
| **`direct`** *(default)* | **Serverful** | magnet synchronously proxies each request to a selected, always-on backend and streams the response to the client. Pairs with **built-in auto-scaling** that activates/deactivates backends from a standby pool based on load. |

The routing decision (which backend to pick and at what cost) is defined by a user-supplied WASM plugin compiled against a stable WIT interface. When no plugin is provided, magnet falls back to uniform routing.

## Getting started

```bash
cd magnet
cargo build --release
./target/release/magnet-bin --config config.example.yaml
```

From there:

- **End-to-end workloads** under [`examples/`](examples/):
  - [`examples/face-detection`](examples/face-detection): minimal single-backend demo
  - [`examples/social-network`](examples/social-network): DeathStarBench cache-affinity experiment (serverless push-pull)
- **Write a routing plugin**: [`docs/affinity-plugin.md`](docs/affinity-plugin.md) (WIT interface + bundled `round-robin` / `least-loaded`)
- **Configure request routing**: [`docs/request-paths.md`](docs/request-paths.md)
- **Full config reference**: [`config.example.yaml`](config.example.yaml)

## Dispatch modes

### Direct

Serverful mode (default). magnet forwards each request synchronously to the selected, always-on backend and streams the response back to the client.

```
client → POST /api/v1/completions → magnet → POST {backend}/v1/completions → client
```

### Push-Pull

Serverless mode. Designed for on-demand instances and long-running jobs (e.g. GPU inference) where backends control their own concurrency. Requests are queued inside magnet and delivered in batches.

**Cycle:**

1. magnet's executor collects a batch and **pushes** it to the backend:
   ```
   magnet → POST {backend}/push  { instance_id, requests: [...] }
   ```
2. Backend processes the batch and **pulls** remaining items:
   ```
   backend → POST /api/pull/{backend_id}  ← returns next batch; 204 when empty
   ```
3. Backend streams results back:
   ```
   backend → POST /api/complete/{request_id}   ← body forwarded to the original client
   ```
4. Backend signals readiness:
   ```
   backend → POST /api/ready/{backend_id}
   ```

## HTTP API

| Method | Path | Description |
|--------|------|-------------|
| `POST` | configurable (`request_paths`) | Submit a request for scheduling |
| `POST` | `/api/pull/{backend_id}` | Pull queued requests; long-polls if empty (push-pull) |
| `POST` | `/api/complete/{request_id}` | Stream a response for a queued request (push-pull) |
| `POST` | `/api/ready/{backend_id}` | Signal backend ready for more work (push-pull) |
| `GET`  | `/health` | Per-backend liveness check + active load |
| `GET`  | `/metrics` | Scheduler-level counters |
| any    | configurable (`passthrough_paths`) | Proxied directly to first active backend |

The scheduling endpoint path is configurable (default `/request`). For LLM experiments:

```yaml
request_paths:
  - "/api/v1/completions"
  - "/api/v1/chat/completions"
passthrough_paths:
  - "/api/v1/models"
```

See [`docs/request-paths.md`](docs/request-paths.md) for details.

### `/health` response

```json
{
  "status": "ok",
  "dispatch_mode": "direct",
  "active_backends": 2,
  "total_backends": 4,
  "backends": [
    { "id": 0, "addr": "http://vllm1:8000", "active": true,  "healthy": true  },
    { "id": 1, "addr": "http://vllm2:8000", "active": true,  "healthy": true  },
    { "id": 2, "addr": "http://vllm3:8000", "active": false, "healthy": true  },
    { "id": 3, "addr": "http://vllm4:8000", "active": false, "healthy": false }
  ]
}
```

Each backend is probed at its `health_endpoint` (default `/health`; use `/v1/health` for vLLM/Usagi). `active` indicates whether the backend is currently in the routing pool (scaling-aware). Always returns HTTP 200.

### `/metrics` response

```json
{
  "requests_total": 1200, "requests_ok": 1195, "requests_failed": 5,
  "cache_hits": 870, "cache_misses": 325, "cache_hit_ratio_pct": 72.80,
  "active_instances": 2,
  "per_backend_requests": [320, 298, 285, 292],
  "load_imbalance_ratio": 1.09,
  "ttfb_avg_us": 8200.5, "service_time_avg_us": 76400.2,
  "plugin_score_avg_us": 35.1, "plugin_score_count": 1195,
  "plugin_event_avg_us": 28.7, "plugin_event_count": 412
}
```

## Auto-scaling

Auto-scaling works in both dispatch modes. magnet automatically activates/deactivates backends from a standby pool based on `active_cost`:

```yaml
scaling:
  enabled: true
  scale_up_threshold: 100000   # cost threshold for scale-up
  scale_down_threshold: 0.2    # fraction of threshold for scale-down
  initial_active: 1            # start with 1 active backend
```

- **Scale-up**: all active backends have `active_cost >= scale_up_threshold` → activate the next standby backend.
- **Scale-down**: average `active_cost` across all active backends < `threshold × scale_up_threshold` → deactivate the last active backend.

Default is **disabled**. See [`docs/request-paths.md`](docs/request-paths.md) for the CLI flags.

## Affinity plugins

Plugins are WASM components compiled against the WIT world in [`src/wit/affinity-strategy.wit`](src/wit/affinity-strategy.wit). See [`docs/affinity-plugin.md`](docs/affinity-plugin.md) for the full guide.

### Built-in plugins

| Plugin | Location | Strategy |
|--------|----------|----------|
| Round-Robin | [`plugins/round-robin`](plugins/round-robin) | Cycles through backends in order |
| Least-Loaded | [`plugins/least-loaded`](plugins/least-loaded) | Prefers the backend with the lowest active cost |

To write your own plugin, see the [`docs/affinity-plugin.md`](docs/affinity-plugin.md) guide and the WIT world in [`src/wit/affinity-strategy.wit`](src/wit/affinity-strategy.wit).

## ZMQ Event Transport

When `event_transport.type = zmq`, magnet connects a ZMQ SUB socket to each backend and receives raw MsgPack KVEventBatch messages. The raw bytes are forwarded to the WASM plugin's `on_backend_event` without modification — all parsing happens inside the plugin.

On startup, if `replay_port` is configured, magnet first replays historical events (via a ZMQ REQ socket) before starting the live subscription. This ensures the plugin's cache state is up to date after a scheduler restart.

Both the startup replay and the live SUB connection use the same `connect_timeout_ms` and `max_retries` settings. `max_retries` (default: 0) means retry forever with capped exponential backoff; the replay always completes (or exhausts its retries) before the SUB connects, so retrying the replay can never race with a live event for the same backend.

CLI equivalent:
```bash
magnet-bin --config config.yaml \
  --zmq-pub-port 5557 \
  --zmq-replay-port 5558
```

## Configuration

See [`config.example.yaml`](config.example.yaml) for a fully annotated reference. Key CLI flags:

```
--config <path>                YAML config file (default: config.yaml)
--listen <addr>                Override listen address
--listen-port <port>           Override listen port
--backend <url>                Backend URL (repeatable, replaces config backends)
--mode <direct|push-pull>      Override dispatch mode
--request-path <path>          Scheduling path (repeatable)
--passthrough-path <path>      Passthrough path (repeatable)
--max-body-size <bytes>        Max HTTP request body size (default: 67108864 = 64 MiB)
--scaling-enabled              Enable auto-scaling
--scale-up-threshold <n>       Cost threshold for scale-up
--scale-down-threshold <f>     Fraction threshold for scale-down
--initial-active <n>           Number of initially active backends
--zmq-pub-port <port>          Default ZMQ PUB port for KV-cache events
--zmq-replay-port <port>       ZMQ REQ port for event replay on startup
```

## Building

```bash
# Main binary
cargo build --release

# Bundled plugins (requires the wasm32-wasip2 target)
# See rust-toolchain.toml — nightly is required.
cargo build -p round-robin -p least-loaded --release

# LLM KV-cache affinity plugin (standalone crate, outside this workspace)
cargo build --release --target wasm32-wasip2 \
  --manifest-path ../evaluation/code/llm-kvcache-affinity/Cargo.toml
```

### Known issues

With native TLS roots enabled, concurrent HTTP client initialization can delay startup. For HTTP-only backends, build with `cargo build --release --no-default-features`.

## Running

```bash
./target/release/magnet-bin --config config.yaml
```
