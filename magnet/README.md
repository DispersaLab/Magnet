# Magnet - The Scheduler

Magnet is a scheduling framework for serverless LLM inference, written in Rust. It introduces a **hybrid push-and-pull scheduling model** to maximise continuous resource utilisation across serverless instances, and a **pluggable cache-affinity routing abstraction** that routes each request to the instance most likely to hold the relevant KV-cache entries, reducing redundant prefill computation in multi-turn, multi-instance deployments.

## Overview

```text
Clients  →  Scheduler (this)  →  vLLM workers
                  ↑
         ZMQ KV-cache events
```

The scheduler subscribes to KV-cache events published by each vLLM worker over ZMQ. It maintains an in-memory map of cached blocks per instance and uses prefix matching to route each incoming request to the worker most likely to have already computed the relevant KV cache.

## Dispatch Modes

| Mode | Flag | Description |
|------|------|-------------|
| **Direct** | `direct` | The scheduler selects a backend and forwards the request immediately. The client connection is proxied end-to-end. *(default)* |
| **Push-Pull** | `push-pull` | Requests are enqueued in a per-instance queue. The per-instance Executor pushes a batch to Usagi; Usagi workers then pull additional requests and stream responses back via `/complete/{id}`. |

## Routing Policies

| Policy | Flag | Description |
|--------|------|-------------|
| **Precise** | `precise` | KV-cache prefix matching. Scores each instance by the number of consecutive cached blocks matching the request prefix. Adjusts score by active token load. Requires `--model` and `--python-hash-seed`. |
| **Load-aware** | `load-aware` | Routes to the instance with the fewest active (input + output) tokens. Tokenizes the request to count input tokens accurately. Requires `--model`. |
| **Random** | `random` | Uniform random selection (baseline). |

## Requirements

- Rust toolchain (nightly, edition 2024)
- vLLM workers with ZMQ KV-cache event publishing enabled (`--kv-transfer-config`)
- `PYTHONHASHSEED` set to a fixed integer on each vLLM worker (required for `precise` policy)

## Building

```bash
cargo build --release
```

## Usage

```text
scheduler --policy <POLICY> --server-addrs <ADDR>... [OPTIONS]
```

### Examples

**Direct + Precise routing (KV-cache aware):**

```bash
scheduler \
  --mode direct \
  --policy precise \
  --server-addrs 192.168.1.10 192.168.1.11 \
  --server-port 8000 \
  --model meta-llama/Llama-3-8B-Instruct \
  --python-hash-seed 42 \
  --http-port 8080
```

**Hybrid Push-Pull + Precise routing:**

```bash
scheduler \
  --mode push-pull \
  --policy precise \
  --server-addrs 192.168.1.10 192.168.1.11 \
  --model meta-llama/Llama-3-8B-Instruct \
  --python-hash-seed 42 \
  --push-batch-size 256 \
  --push-batch-timeout-ms 10 \
  --pull-batch-size 32
```

**Direct + Load-aware routing:**

```bash
scheduler \
  --mode direct \
  --policy load-aware \
  --server-addrs 192.168.1.10 192.168.1.11 \
  --model meta-llama/Llama-3-8B-Instruct
```

**Direct + Random routing (baseline):**

```bash
scheduler \
  --mode direct \
  --policy random \
  --server-addrs 192.168.1.10 192.168.1.11
```

### All Options

| Flag | Default | Description |
|------|---------|-------------|
| `--server-addrs` | *(required)* | vLLM worker IP addresses (one per instance) |
| `--policy` | *(required)* | Routing policy: `precise`, `load-aware`, `random` |
| `--mode` | `direct` | Dispatch mode: `direct` or `push-pull` |
| `--server-port` | `8000` | HTTP port exposed by vLLM workers |
| `--server-prefix` | `/api` | URL path prefix on vLLM workers |
| `--model` | — | HuggingFace model ID or local path (required for `precise` and `load-aware`) |
| `--python-hash-seed` | — | `PYTHONHASHSEED` of the vLLM process (required for `precise`) |
| `--pub-port` | `5557` | ZMQ SUB port for KV-cache events |
| `--replay-port` | `5558` | ZMQ REQ port for event replay / gap recovery |
| `--http-port` | `8080` | HTTP port this scheduler listens on |
| `--kv-cache-block-size` | `16` | Block size; must match vLLM `--block-size` |
| `--push-batch-size` | `16` | Max requests the Executor accumulates before pushing to Usagi (`push-pull` mode only) |
| `--push-batch-timeout-ms` | `100` | Max time (ms) the Executor waits to fill a push batch (`push-pull` mode only) |
| `--pull-batch-size` | `1` | Max requests returned by `GET /api/pull` per call (`push-pull` mode only) |
| `--pull-timeout-ms` | `5000` | Long-polling timeout (ms) for `GET /api/pull` when the queue is empty (`push-pull` mode only) |
| `--load-penalty` | `0.1` | Load penalty multiplier for cache-aware and load-aware routing |
| `--seed` | `42` | RNG seed for tie-breaking |
| `--summary-interval-secs` | `30` | Interval (s) for printing per-instance cache statistics |
| `--metrics` | `false` | Enable per-request metrics collection (TTFT, latency, serving instance) |
| `--metrics-dir` | `.` | Directory where the metrics CSV file is written (requires `--metrics`) |

### Logging

Set the `RUST_LOG` environment variable:

```bash
RUST_LOG=info scheduler --policy precise ...
RUST_LOG=debug scheduler --policy precise ...  # verbose
```

## API Endpoints

### Standard proxy (all policies)

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/v1/chat/completions` | OpenAI chat completion |
| `POST` | `/v1/completions` | OpenAI text completion |
| `GET` | `/v1/models` | List available models |
| `GET` | `/health` | Health check across all workers |

### Direct proxy (bypass routing — for testing)

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/{n}/v1/chat/completions` | Forward directly to worker `n` |
| `POST` | `/api/{n}/v1/completions` | Forward directly to worker `n` |
| `GET` | `/api/{n}/v1/models` | Models from worker `n` |
| `GET` | `/api/{n}/health` | Health of worker `n` |

### Pull scheduling endpoints (pull policy only)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/pull/{instance_id}` | Usagi pulls up to `--pull-batch-size` requests. If the queue is empty, the call long-polls up to `--pull-timeout-ms` waiting for a new request. Returns 204 if still empty after the timeout. |
| `POST` | `/api/complete/{request_id}` | Usagi streams response bytes back to the waiting client |
| `POST` | `/api/ready/{instance_id}` | Usagi signals the Executor in push-only mode (when `SCHEDULER_PULL=false`) |

## Architecture

```text
src/
├── main.rs                      # CLI entry point, server setup
├── api/
│   ├── endpoints.rs             # HTTP route handlers
│   └── models/
│       ├── openai.rs            # OpenAI request/response types
│       └── push.rs              # Batch push types (pull scheduling)
├── cache_affinity/
│   ├── index.rs                 # Cache scoring: tokenize → hash → prefix match
│   ├── listener.rs              # ZMQ subscriber, per-instance block map
│   ├── kv_event.rs              # MessagePack event deserialization
│   └── stats.rs                 # Block lifetime statistics
├── routing/
│   ├── routing.rs               # Policy selection, proxy forwarding, RAII load tracking
│   ├── queue.rs                 # Per-instance FIFO queues (pull scheduling)
│   ├── executor.rs              # Batch executor (accumulates and pushes to Usagi)
│   └── metrics.rs               # Per-request metrics (TTFT, latency) — CSV writer and stream wrapper
└── utils/
    ├── tokenizer.rs             # HuggingFace tokenizer wrapper
    ├── chat_template.rs         # Jinja2 chat template rendering
    └── hasher.rs                # CBOR + SHA256 block hashing (matches vLLM v0.11+)
```

### KV-Cache Scoring

For each incoming request the scheduler:

1. Tokenizes the request using the same model tokenizer as vLLM
2. Chunks the token sequence into blocks of `--kv-cache-block-size` tokens
3. Computes a SHA256 hash chain over the blocks (CBOR encoding, parent chaining — matches vLLM's internal formula)
4. Counts consecutive hash hits in each instance's block map
5. Adjusts the score by active token load: `adjusted = (hits × block_size) - (load_penalty × active_tokens)`, where `active_tokens` counts both input and output tokens in flight
6. Routes to the instance with the highest adjusted score

### Pull Scheduling Flow

Pull scheduling is designed for **serverless deployments** where vLLM instances are not continuously running but are instead activated on demand. In this model, each serverless instance runs **Usagi**, a wrapper that manages the local vLLM process and communicates with the scheduler.

Rather than the scheduler pushing work to always-on workers, Usagi instances **pull** requests when they are ready to serve them.

```text
┌─────────────────────────────────────────────────────────────────────┐
│  Serverless environment                                             │
│                                                                     │
│   ┌──────────────────────┐     ┌──────────────────────┐             │
│   │  Usagi instance 0    │     │  Usagi instance 1    │    ...      │
│   │  ┌────────────────┐  │     │  ┌────────────────┐  │             │
│   │  │   vLLM process │  │     │  │   vLLM process │  │             │
│   │  └────────────────┘  │     │  └────────────────┘  │             │
│   └──────────┬───────────┘     └──────────┬───────────┘             │
│              │  pull / complete           │  pull / complete        │
└──────────────┼────────────────────────────┼─────────────────────────┘
               │                            │
               ▼                            ▼
        ┌──────────────────────────────────────────┐
        │              Scheduler                   │
        │  (KV-cache aware queue per instance)     │
        └──────────────────────┬───────────────────┘
                               │
                           Clients
```

**Step-by-step flow:**

1. A client sends a standard OpenAI request to the scheduler.
2. The scheduler scores all instances by KV-cache prefix match and enqueues the request in the best instance's queue. The client connection is held open.
3. The per-instance **Executor** accumulates requests up to `--push-batch-size` or `--push-batch-timeout-ms`, then **pushes the batch** to Usagi via `POST /push`.
4. Usagi spawns one async task per request in the initial batch, then **continuously pulls** more via `GET /pull/{instance_id}` (up to `--pull-batch-size` items per call), spawning each as it arrives. If `--scheduler-max-in-flight` is set, the pull loop pauses when that many tasks are already in flight, preventing vLLM from being overwhelmed by concurrent prefill.
5. Usagi streams each response back via `POST /complete/{request_id}`; the scheduler forwards bytes to the waiting client.
6. When the queue returns 204 **and** all in-flight tasks have completed, Usagi calls `POST /api/ready/{instance_id}`, waking the Executor for the next batch.

**Signalling invariant:** the Executor is unblocked only when the queue is empty **and** all Usagi in-flight work is done — never while requests are still being processed.

**Push vs pull batch size:** `--push-batch-size` / `--push-batch-timeout-ms` control how the Executor groups requests before sending them to Usagi (affects KV-cache routing locality and scheduling latency). `--pull-batch-size` controls how many items Usagi fetches per `GET /pull` call (affects burst size into vLLM, orthogonal to push batching).

**Rate control:** to prevent burst submission to vLLM, set `--scheduler-max-in-flight` on each Usagi instance. The recommended value follows Little's Law: `arrival_rate_per_instance × avg_service_time`. For example, 75 req/s × 3 s = 225.

### Block Hash Reproducibility

The hashing algorithm matches vLLM's `sha256_cbor` implementation (v0.11+). For scores to align with actual cache contents, `PYTHONHASHSEED` must be set to a fixed value on the vLLM process and passed via `--python-hash-seed`:

```bash
PYTHONHASHSEED=42 python -m vllm.entrypoints.openai.api_server ...
scheduler --policy precise --python-hash-seed 42 ...
```

## Running Tests

```bash
cargo test
```
