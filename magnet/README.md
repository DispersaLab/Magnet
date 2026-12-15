# magnet

**Magnet** is a serverless scheduling framework built on workload-agnostic primitives. It exposes an HTTP API and combines hybrid push-and-pull scheduling with pluggable WebAssembly affinity functions.

| Dispatch mode | How it works |
|---------------|--------------|
| **`push-pull`** | Magnet pushes batches from per-instance queues. Instances can pull more work as capacity becomes available and stream results back through Magnet. |
| **`direct`** *(default)* | Magnet forwards each request immediately to the selected backend and streams its response to the client. |

Affinity functions return per-instance scores and request costs through a WIT interface. With no plugin configured, all instances receive the same score and unit cost. For explicit load balancing, configure the `round-robin` or `least-loaded` plugin.

## Getting started

```bash
cd magnet
cargo build --release
cargo build -p round-robin --release
./target/release/magnet-bin --config config.example.yaml
```

From there:

- **End-to-end workloads** under [`examples/`](examples/):
  - [`examples/face-detection`](examples/face-detection): minimal two-backend demo
  - [`examples/social-network`](examples/social-network): DeathStarBench cache-affinity experiment (serverless push-pull)
- **Write a routing plugin**: [`docs/affinity-plugin.md`](docs/affinity-plugin.md) (WIT interface + bundled `round-robin` / `least-loaded`)
- **Configure request routing**: [`docs/request-paths.md`](docs/request-paths.md)
- **Full config reference**: [`config.example.yaml`](config.example.yaml)

## Dispatch modes

### Direct

Magnet forwards each request to the selected backend's configured `endpoint` and streams its response back to the client.

```
client → POST /request → Magnet → POST {backend.addr}{backend.endpoint} → client
```

### Push-Pull

Magnet queues work per instance and pushes batches. Backends can pull additional requests as they free capacity.

**Cycle:**

1. magnet's executor collects a batch and **pushes** it to the backend:
   ```
   magnet → POST {backend}/push  { instance_id, requests: [...] }
   ```
2. As capacity becomes available, the backend **pulls** queued requests:
   ```
   backend → POST /api/pull/{backend_id}  ← returns the next batch; 204 on long-poll timeout
   ```
3. Backend streams results back:
   ```
   backend → POST /api/complete/{request_id}   ← body forwarded to the original client
   ```
4. Backend signals readiness for the next pushed batch:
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
| `GET`  | `/health` | Per-backend liveness and routing eligibility |
| `GET`  | `/metrics` | Scheduler-level counters |
| `GET`, `POST`, `PUT`, `DELETE`, `PATCH` | configurable (`passthrough_paths`) | Proxied directly to first active backend |

The scheduling endpoint path is configurable (default `/request`). Example with an `/api` prefix for OpenAI-compatible endpoints:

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

Magnet probes each backend at its `health_endpoint` (default `/health`, also exposed by Usagi). `active` indicates routing eligibility. The endpoint returns HTTP 200 when all active backends are healthy and HTTP 503 otherwise.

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

Scaling works in both dispatch modes. Magnet changes which pre-allocated backends are eligible for routing based on `active_cost`. Backends removed from the routing pool can finish their assigned work.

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

When `event_transport.type = zmq`, Magnet subscribes to each backend and forwards event payloads as raw bytes to `on_backend_event`. The LLM affinity function decodes vLLM's MessagePack events.

When a replay endpoint is configured, Magnet attempts to replay available events before starting the live subscription. It also attempts replay when it detects a gap in live sequence numbers.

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
