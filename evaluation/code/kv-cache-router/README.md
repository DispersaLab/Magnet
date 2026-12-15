# kv-cache-router

A lightweight KV-cache-aware reverse proxy for OpenAI-compatible LLM endpoints, written in Rust. Routes requests to the worker most likely to have the prompt already cached, based on prompt-prefix hashing.

Unlike the full `scheduler`, this component uses a simple in-memory hashmap (no ZMQ event subscription) and is designed as a **standalone stateless proxy** or as a baseline comparator.

## Routing Policies

| Policy | Flag | Description |
|--------|------|-------------|
| `KvCacheAware` | `KvCacheAware` | Routes based on the first 100 chars of the user prompt. On hit: sends to the same worker that previously saw this prefix. On miss: random. |
| `Serverless` | `Serverless` | Uniform random selection (stateless baseline). |
| `AlwaysCacheMiss` | `AlwaysCacheMiss` | Deliberately routes to a *different* worker than the one that saw the prefix (anti-affinity, worst-case baseline). |

## Requirements

- Rust toolchain (nightly, edition 2024)

## Building

```bash
cargo build --release
```

## Usage

```text
kv-cache-router --num-servers <N> --server-addrs <ADDR>... --routing-policy <POLICY> [OPTIONS]
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--num-servers` | *(required)* | Number of backend workers |
| `--server-addrs` | *(required)* | Worker URLs in `http://IP:PORT` format (one per worker) |
| `--routing-policy` | *(required)* | `KvCacheAware`, `Serverless`, or `AlwaysCacheMiss` |
| `--rng-seed` | `42` | RNG seed for random selection |
| `--chat-template` | — | Regex with one capture group to extract the user prompt from a chat-templated completion string |

### Examples

**KV-cache aware routing:**

```bash
kv-cache-router \
  --num-servers 4 \
  --server-addrs http://10.0.0.1:8000 http://10.0.0.2:8000 http://10.0.0.3:8000 http://10.0.0.4:8000 \
  --routing-policy KvCacheAware \
  --chat-template "<\|im_start\|>user\n(.*?)<\|im_end\|>"
```

**Random baseline:**

```bash
kv-cache-router \
  --num-servers 4 \
  --server-addrs http://10.0.0.1:8000 http://10.0.0.2:8000 http://10.0.0.3:8000 http://10.0.0.4:8000 \
  --routing-policy Serverless
```

### Logging

```bash
RUST_LOG=info kv-cache-router ...
RUST_LOG=debug kv-cache-router ...
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/v1/chat/completions` | OpenAI chat completion (routed) |
| `POST` | `/api/v1/completions` | OpenAI text completion (routed) |
| `GET` | `/api/v1/models` | List models from a randomly selected worker |
| `GET` | `/api/health` | Checks all workers. Returns `503` if any worker is unhealthy. |
| `POST` | `/api/{n}/v1/chat/completions` | Direct proxy to worker `n` (1-indexed) |
| `POST` | `/api/{n}/v1/completions` | Direct proxy to worker `n` |

The router listens on port `8080`.
