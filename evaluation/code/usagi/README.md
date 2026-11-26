# Usagi

Usagi (兎 - "rabbit" in Japanese) is an inference server wrapping [vLLM](https://github.com/vllm-project/vllm) that was used in the Magnet evaluation to simulate serverless LLM function instances. It extends vLLM with support for multiple batching strategies (continuous batching via `vllm-async`, synchronous batching via `vllm-sync-batch`) and implements the pull-scheduling protocol required by Magnet's hybrid push-and-pull dispatch mode, exposing endpoints for request pulling and response streaming alongside the standard OpenAI-compatible API.

---

## Repository Structure

```text
usagi/                          # Main application source
├── main.py                     # FastAPI entry point (Uvicorn)
├── api/
│   ├── api_server.py           # OpenAI-compatible endpoints
│   └── scheduler_server.py     # Pull-scheduling endpoints (serverless)
├── engine/vllm/                # vLLM engine implementations
└── utils/                      # Config, logging, argument parsing
```

---

## Installation

Each experiment directory provides a `Dockerfile.cuda12` that builds a ready-to-use image with vLLM v0.12.0 and Usagi pre-installed. Use manual installation only for custom environments.

### Requirements 
- Python 3.12+
- vLLM v0.12.0 (see [dependencies/vllm/README.md](../../dependencies/vllm/README.md))

### Setup

```bash
pip install -e .
```

For CPU-only environments:

```bash
./set_env-cpu.sh
pip install -e .
```

---

## Running the Server

```bash
usagi --engine <ENGINE> --model <MODEL_ID> [vLLM options...]
```

### Engine Modes

| Engine flag | Description |
| --- | --- |
| `vllm-async` | Async vLLM engine with continuous batching |
| `vllm-sync-batch` | Static batching |
| `vllm-sync-batch-scalable` | Multi-process static batching |

### Key Configuration (environment variables or `.env`)

| Variable | Description |
| --- | --- |
| `ENGINE` | Engine mode |
| `MODEL_SOURCE` | `huggingface`, `s3`, or `local` |
| `STORAGE_PATH` | Local model cache path |
| `MAX_SEQS` | Max sequences per batch |
| `MAX_TOKENS` | Max input tokens per batch |
| `MAX_TIMEOUT` | Batch accumulation timeout (seconds) |
| `SCHEDULER_URL` | Scheduler URL (pull mode) |
| `SCHEDULER_PULL` | Enable pull scheduling |
| `LOG_FORMAT` | `plain` or `json` |

### API Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/v1/chat/completions` | OpenAI chat completion |
| `POST` | `/api/v1/completions` | OpenAI text completion |
| `POST` | `/api/v1/completions/render` | Return input token IDs  |
| `POST` | `/api/tokenize` | Tokenize a text prompt |
| `GET` | `/api/v1/models` | List available models |
| `GET` | `/api/v1/health` | Health check |

---

