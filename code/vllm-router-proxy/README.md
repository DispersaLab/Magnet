# vllm-router-proxy

A minimal HTTP proxy written in Rust that injects an `X-Session-ID` header into requests before forwarding them to vLLM Router. The session ID is derived from the first user prompt, enabling vLLM Router's session-based KV-cache affinity routing without modifying the client.

## Overview

```text
Client  →  vllm-router-proxy (this)  →  vLLM Router  →  vLLM workers
                  ↑
         injects X-Session-ID (MD5 of prompt prefix)
```

For `/v1/chat/completions`, the key is extracted from `messages[0].content`.  
For `/v1/completions`, the key is extracted via `--regex` (or falls back to the raw prompt prefix).  
All other paths are forwarded transparently.

## Requirements

- Rust toolchain (nightly, edition 2024)

## Building

```bash
cargo build --release
```

## Usage

```text
vllm-router-proxy --upstream <URL> [OPTIONS]
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--upstream` | *(required)* | Upstream URL (e.g. `http://10.0.0.1:8080`) |
| `--listen` | `0.0.0.0:8081` | Address to listen on |
| `--header` | `x-session-id` | Header name to inject |
| `--regex` | — | Regex with one capture group to extract the user prompt from a chat-templated completion string |
| `--prefix-len` | `100` | Number of characters from the extracted prompt used as session key |

### Examples

**With chat-template regex (Llama 3 / ChatML):**

```bash
vllm-router-proxy \
  --upstream http://10.0.0.10:8080 \
  --regex "<\|im_start\|>user\n(.*?)<\|im_end\|>"
```

**Minimal (no regex, raw prompt prefix):**

```bash
vllm-router-proxy --upstream http://10.0.0.10:8080
```

### Logging

```bash
RUST_LOG=info vllm-router-proxy ...
RUST_LOG=debug vllm-router-proxy ...
```
