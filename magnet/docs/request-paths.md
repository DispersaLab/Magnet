# Request paths and passthrough paths

## Overview

magnet distinguishes three categories of HTTP paths:

| Category | Config key | Handler | Purpose |
| --- | --- | --- | --- |
| **Scheduling** | `request_paths` | `handle_request` | Full routing/scheduling pipeline |
| **Passthrough** | `passthrough_paths` | `passthrough_handler` | Proxied as-is to first active backend |
| **Local** | hardcoded | built-in | Scheduler-internal (`/health`, `/metrics`, `/api/pull/*`, etc.) |

## Scheduling paths (`request_paths`)

All paths in `request_paths` are registered with the same scheduling handler. The handler:

1. Calls `maybe_update_scaling()` (if scaling is enabled).
2. Scores all active backends via the WASM plugin.
3. Dispatches the request to the best-scoring backend.
4. Tracks the request cost via `LoadCostGuard` until the response stream closes.

**Default:** `["/request"]`

**Example (OpenAI-compatible endpoints with an `/api` prefix):**

```yaml
request_paths:
  - "/api/v1/completions"
  - "/api/v1/chat/completions"
```

**CLI:** `--request-path /api/v1/completions --request-path /api/v1/chat/completions`

Multiple paths allow a single magnet instance to accept requests from clients that use different OpenAI API versions or path prefixes.

## Passthrough paths (`passthrough_paths`)

Passthrough paths are proxied to the **first active backend** without invoking the scheduling logic. Useful for:

- `/v1/models` — model listing (any backend can answer)
- Tokenization endpoints exposed by the backend
- Any backend-specific endpoint that does not need affinity routing

The passthrough handler forwards `GET`, `POST`, `PUT`, `DELETE`, and `PATCH` with the original path and query string. It bypasses affinity scoring and load accounting.

**Example:**

```yaml
passthrough_paths:
  - "/api/v1/models"
  - "/v1/models"
```

**CLI:** `--passthrough-path /api/v1/models`

## Local scheduler endpoints

The scheduler exposes the following local endpoints:

| Path | Description |
| --- | --- |
| `GET /health` | Probes all backends at their `health_endpoint`. Returns `503` if any active backend is unhealthy. |
| `GET /metrics` | Aggregated scheduler counters (requests, cache hits, latency, etc.) |
| `POST /api/pull/{id}` | Pull queued requests (push-pull mode only) |
| `POST /api/complete/{id}` | Stream a response back to the scheduler (push-pull mode only) |
| `POST /api/ready/{id}` | Signal backend ready (push-pull mode only) |
| `POST /event/{id}` | Receive a cache event (HTTP transport only) |

## Scaling CLI flags

```
--scaling-enabled              Enable auto-scaling (default: false)
--scale-up-threshold <n>       Saturate threshold for scale-up (default: 100000)
--scale-down-threshold <f>     Fraction for scale-down (default: 0.2)
--initial-active <n>           Number of active backends at startup (default: all)
```

## ZMQ transport CLI flags

```
--zmq-pub-port <port>          Default ZMQ PUB port for KV-cache events (default: 5557)
--zmq-replay-port <port>       ZMQ REQ port for replay on startup (default: disabled)
```
