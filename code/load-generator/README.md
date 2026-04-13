# load-generator

A trace-based load generator for OpenAI-compatible LLM endpoints, written in Rust. Replays a recorded request trace with the original inter-arrival timing and measures TTFT, ITL, TPOT, and end-to-end latency.

## Requirements

- Rust toolchain (nightly, edition 2024)
- A trace file in `trace_conv.json` format (see format below)

## Building

```bash
cargo build --release
```

## Usage

```text
load-generator --trace <FILE> --url <URL> --model <MODEL> [OPTIONS]
```

### Options

| Flag | Default | Description |
|------|---------|-------------|
| `--trace` | *(required)* | Path to the JSON trace file |
| `--url` | *(required)* | Base URL of the target server (e.g. `http://host:8000`) |
| `--model` | *(required)* | Model name as registered in vLLM |
| `--max-concurrency` | `64` | Max in-flight requests (0 = unlimited) |
| `--limit` | — | Replay only the first N requests |
| `--output` | `results` | Output directory for CSV files |

### Example

```bash
load-generator \
  --trace mooncake_toolagent.json \
  --url http://10.0.0.10:8080 \
  --model meta-llama/Llama-3-8B-Instruct \
  --max-concurrency 256 \
  --output results/run_01
```

## Trace Format

The trace file is a JSON array. The first element is a header object (`{"Content-Type": "application/json"}`); subsequent elements are request entries:

```json
[
  {"Content-Type": "application/json"},
  {"timestamp": "00:00:00.000000", "data": {"prompt": "...", "generated_tokens": 128}},
  {"timestamp": "00:00:00.020000", "data": {"prompt": "...", "generated_tokens": 64}},
  ...
]
```

- `timestamp`: `HH:MM:SS.ffffff` offset from the start of the trace
- `generated_tokens`: `max_tokens` passed to the completion endpoint

## Output

Two CSV files are written to `--output`:

| File | Contents |
|------|----------|
| `requests.csv` | Per-request: `request_id`, `scheduled_offset_s`, `send_delay_ms`, `ttft_ms`, `latency_ms`, `avg_itl_ms`, `tpot_ms`, `output_tokens`, `error` |
| `summary.csv` | Aggregate: throughput (req/s, tok/s), TTFT/latency/TPOT mean + p50/p90/p99 |

A human-readable summary is also printed to stdout at the end of the run.
