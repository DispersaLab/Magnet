# Lambda (Load Penalty) Sensitivity

This artifact provides guidelines to reproduce the load-penalty (λ) sensitivity study presented in Section V. It evaluates Magnet with four different λ values — 0.01, 0.10, 0.5, and 1.0 — on a multi-turn conversational workload, holding all other parameters fixed.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- GuideLLM 0.3.1 (see [dependencies/guidellm-0.3.1/README.md](../../../dependencies/guidellm-0.3.1/README.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Scheduler)
- At least 1x GPU on each Serving Instance (We used a GH200 for this experiment)

## Dependencies

- ChatAlpaca Dataset (see [datasets/chatalpaca](../../../datasets/chatalpaca/README.md))

## Workflow - Dataset Generation

Go to [datasets/chatalpaca](../../../datasets/chatalpaca/README.md) and follow the instructions to download `chatalpaca-20k.json`, then run `generate_conversation.py` from the `datasets/chatalpaca/` directory:

```bash
cd ../../../datasets/chatalpaca
python generate_conversation.py \
  --model openai/gpt-oss-20b \
  --input-file chatalpaca-20k.json \
  --sample-size 20000 \
  --shards 4
```

This produces a `dataset_tmp/` directory with one subdirectory per conversation turn (`1_turn/`, `2_turn/`, …). Move the entire directory in `data/` directory before running the SLURM scripts:

```bash
mkdir -p ../../experiments/artifact-3/lambda/data/
mv dataset_tmp ../../experiments/artifact-3/lambda/data/dataset_tmp
```

The load trace is `data/windows_summary-constant.csv` (constant 235 req/s).

## Workflow - Common Server Setup

All four experiments use the same Usagi server configuration. On each of the 4 **server nodes**, define:

```bash
RESULTS_DIR="path/to/results"
ROUTER_IP="<ip-of-scheduler>"
ROUTER_PORT=8080
N=1  # Change to 2, 3, 4 for each server node
```

and run:

```bash
usagi \
  --scheduler-max-in-flight 0 \
  --scheduler-prefill-concurrency 0 \
  --model "openai/gpt-oss-20b" \
  --scheduler_addr "http://${ROUTER_IP}:${ROUTER_PORT}" \
  --host "0.0.0.0" \
  --port 8000 \
  --tensor-parallel-size 1 \
  --gpu-memory-utilization 0.90 \
  --dtype bfloat16 \
  --kv-cache-dtype fp8 \
  --enable-chunked-prefill \
  --enable-prefix-caching \
  --max-num-seqs 256 \
  --prefix-caching-hash-algo "sha256_cbor" \
  --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
```

## Workflow - λ = 0.01

**Nodes needed:** 4 server nodes + 1 scheduler node + 1 client node

Start Usagi on all 4 **server nodes** as described above.

### Prerequisites

Build magnet and the llm-kvcache-affinity plugin (from the repo root `Magnet/`):

```bash
cargo build --release \
  --manifest-path magnet/Cargo.toml
cargo build --release --target wasm32-wasip2 \
  --manifest-path evaluation/code/llm-kvcache-affinity/Cargo.toml
```

Or use the Docker image (see [SLURM.md](SLURM.md)) which builds and packages both automatically.

### Prepare the config

On the **scheduler node**, resolve the tokenizer path and write the final config:

```bash
MODEL_NAME="openai/gpt-oss-20b"
LOAD_PENALTY=0.01

python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet.yaml \
  --out /tmp/magnet-config.yaml \
  --hf-cache-dir "${STORAGE_PATH}" \
  --load-penalty "${LOAD_PENALTY}"
```

### Start the scheduler

On the **scheduler node**:

```bash
SERVER_IP_1="<ip-of-server-1>"
SERVER_IP_2="<ip-of-server-2>"
SERVER_IP_3="<ip-of-server-3>"
SERVER_IP_4="<ip-of-server-4>"
RESULTS_DIR="path/to/results/lambda_0.01"
```

```bash
magnet-bin \
  --config /tmp/magnet-config.yaml \
  --backend "http://${SERVER_IP_1}:8000" \
  --backend "http://${SERVER_IP_2}:8000" \
  --backend "http://${SERVER_IP_3}:8000" \
  --backend "http://${SERVER_IP_4}:8000" \
  --push-endpoint "/api/push" &
```

On the **client node**, set `ROUTER_IP` and `RESULTS_DIR`, then run from the `lambda/` directory:

```bash
python3 scripts/run_benchmark_multiturn.py \
  --server "http://${ROUTER_IP}:${ROUTER_PORT}/api" \
  --output-dir "${RESULTS_DIR}" \
  --base-dir "datasets/chatalpaca/dataset_tmp/" \
  --trace-csv "data/windows_summary-constant.csv"
```

### Metrics

Magnet exposes a `GET /metrics` JSON endpoint with aggregate request/cache/load stats, scraped by [scripts/run_job_magnet.sh](scripts/run_job_magnet.sh) into `results/magnet_metrics.csv` after each run.

## Workflow - λ = 0.10

Same as above. Set `LOAD_PENALTY=0.10` on the scheduler node and point `RESULTS_DIR` to `lambda_0.10`.

## Workflow - λ = 0.5

Same as above. Set `LOAD_PENALTY=0.5` on the scheduler node and point `RESULTS_DIR` to `lambda_0.5`.

## Workflow - λ = 1.0

Same as above. Set `LOAD_PENALTY=1` on the scheduler node and point `RESULTS_DIR` to `lambda_1`.

## Aggregating Results and Generating Plots

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — just copy them as-is under the corresponding configuration folder:

```text
results/
├── lambda_0.01/
│   └── job_xxxx/
│       ├── window_0.csv
│       ├── window_1.csv
│       └── ...
├── lambda_0.10/
│   └── job_xxxx/
│       ├── window_0.csv
│       └── ...
├── lambda_0.5/
│   └── job_xxxx/
│       ├── window_0.csv
│       └── ...
└── lambda_1/
    └── job_xxxx/
        ├── window_0.csv
        └── ...
```

The replay writes one `window_N.json` report per turn by default. The plot script below accepts JSON and CSV reports. For CSV output, pass `--output-format csv` to `run_benchmark_multiturn.py` or `csv` to a single-value Slurm launcher. To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under each configuration folder.

### Generating Plots

Run `comparison.py` from the `lambda/` directory, pointing it at the results root:

```bash
python3 scripts/comparison.py <results-dir> [--output <prefix>]
```

| Argument      | Required | Default      | Description                                            |
|---------------|----------|--------------|--------------------------------------------------------|
| `results-dir` | yes      | none         | Directory containing the `lambda_*/` strategy folders  |
| `--output`    | no       | `comparison` | Prefix for the output PDF filenames                    |

**Example:**

```bash
python3 scripts/comparison.py results/ --output lambda_comparison
```

Aggregated metrics (mean ± std across runs) are also printed to stdout, both per turn and globally.

