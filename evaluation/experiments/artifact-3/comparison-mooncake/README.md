# Comparison — Mooncake Tool&Agent Trace

This artifact provides guidelines to reproduce the comparison presented in Section V between Magnet and vLLM Router routing policies on an agentic workload.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- GuideLLM 0.3.1 (see [dependencies/guidellm/README.md](../../../dependencies/guidellm-0.3.1/README.md))
- vLLM Router 0.1.12 for Round Robin and Cache Aware (see [dependencies/vllm-router/README.md](../../../dependencies/vllm-router/README.md))
- vLLM Router 0.1.17 for KV Aware (see [dependencies/vllm-router-0.1.17/README.md](../../../dependencies/vllm-router-0.1.17/README.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Scheduler)
- At least 4x GPUs on each Serving Instance (We used 4x GH200 per node for this experiment)

## Dependencies

- Mooncake Tool&Agent trace (see [datasets/mooncake](../../../datasets/mooncake/README.md))

## Workflow - Dataset Generation

Go to [datasets/mooncake](../../../datasets/mooncake/README.md) and run:

```bash
cd ../../../datasets/mooncake
bash gen_dataset.sh
```

This downloads the tokenizer for `openai/gpt-oss-20b` and runs `process_dataset.py` to produce `processed_toolagent_trace.csv`, which is the dataset used in this experiment. Move it to the `data/` directory before running the SLURM scripts:

```bash
mkdir -p ../../experiments/artifact-3/comparison-mooncake/data/
mv processed_toolagent_trace.csv ../../experiments/artifact-3/comparison-mooncake/data/
```


## Workflow - Common Server Setup

All strategies use the same Usagi server configuration. On each of the 4 **server nodes**, define the following parameters.

```bash
ENGINE="vllm-async"
STORAGE_PATH="path/to/save/the/model"
RESULTS_DIR="path/to/results"
ROUTER_IP="<ip-of-router>"
MODEL_NAME="openai/gpt-oss-20b"
ROUTER_PORT=8080
PYTHONHASHSEED="42"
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
  --tensor-parallel-size 4 \
  --gpu-memory-utilization 0.90 \
  --dtype bfloat16 \
  --kv-cache-dtype fp8 \
  --enable-chunked-prefill \
  --enable-prefix-caching \
  --max-num-seqs 512 \
  --max-num-batched-tokens 8192 \
  --prefix-caching-hash-algo "sha256_cbor" \
  --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' \
  --metrics \
  --metrics-dir "${RESULTS_DIR}/metrics_${N}/" &
```

On the **client node**, set `SERVER_IP`, `DATASET_PATH` (`data/processed_toolagent_trace.csv`), and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh). Set `ROUTER_URL` to `http://${SERVER_IP}:${ROUTER_PORT}/api` for Magnet or `http://${SERVER_IP}:${ROUTER_PORT}` for vLLM Router. Run from the `comparison-mooncake/` directory:

```bash
./scripts/run_experiment.sh
```

## Workflow - Magnet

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

On the **client node**, run `./scripts/run_experiment.sh` as described above.

### Metrics

Each Usagi instance is started with `--metrics`, writing a per-request log to `metrics_<N>/metrics.csv` (one directory per server) inside each run folder, for every strategy. [comparison.py](scripts/comparison.py) uses these to compute the **Load Imbalance Ratio (LIR, by total tokens)** and **KV-cache hit ratio**.

Magnet also exposes a `GET /metrics` JSON endpoint with aggregate request/cache/load stats, scraped by [scripts/run_job_magnet.sh](scripts/run_job_magnet.sh) into `results/magnet_metrics.csv` after each run.

## Workflow - vLLM Router Round Robin

On the **router node**:

```bash
vllm-router \
  --host "0.0.0.0" \
  --port ${ROUTER_PORT} \
  --worker-urls \
    "http://${SERVER_IP_1}:8000/api" \
    "http://${SERVER_IP_2}:8000/api" \
    "http://${SERVER_IP_3}:8000/api" \
    "http://${SERVER_IP_4}:8000/api" \
  --policy round_robin &
```

On the **client node**, run `./scripts/run_experiment.sh` as described above.

## Workflow - vLLM Router Cache Aware

On the **router node**:

```bash
vllm-router \
  --host "0.0.0.0" \
  --port ${ROUTER_PORT} \
  --worker-urls \
    "http://${SERVER_IP_1}:8000/api" \
    "http://${SERVER_IP_2}:8000/api" \
    "http://${SERVER_IP_3}:8000/api" \
    "http://${SERVER_IP_4}:8000/api" \
  --policy cache_aware \
  --cache-threshold 0.5 \
  --balance-abs-threshold 32 \
  --balance-rel-threshold 1.1 &
```

On the **client node**, run `./scripts/run_experiment.sh` as described above.

## Workflow - vLLM Router KV Aware

On the **router node**, use vLLM Router 0.1.17.

```bash
vllm-router \
  --host "0.0.0.0" \
  --port ${ROUTER_PORT} \
  --worker-urls \
    "http://${SERVER_IP_1}:8000/api" \
    "http://${SERVER_IP_2}:8000/api" \
    "http://${SERVER_IP_3}:8000/api" \
    "http://${SERVER_IP_4}:8000/api" \
  --policy kv_aware \
  --kv-event-model "openai/gpt-oss-20b" \
  --kv-event-block-size 16 \
  --kv-event-source "http://${SERVER_IP_1}:8000/api=tcp://${SERVER_IP_1}:5557" \
  --kv-event-source "http://${SERVER_IP_2}:8000/api=tcp://${SERVER_IP_2}:5557" \
  --kv-event-source "http://${SERVER_IP_3}:8000/api=tcp://${SERVER_IP_3}:5557" \
  --kv-event-source "http://${SERVER_IP_4}:8000/api=tcp://${SERVER_IP_4}:5557" \
  --kv-event-replay-source "http://${SERVER_IP_1}:8000/api=tcp://${SERVER_IP_1}:5558" \
  --kv-event-replay-source "http://${SERVER_IP_2}:8000/api=tcp://${SERVER_IP_2}:5558" \
  --kv-event-replay-source "http://${SERVER_IP_3}:8000/api=tcp://${SERVER_IP_3}:5558" \
  --kv-event-replay-source "http://${SERVER_IP_4}:8000/api=tcp://${SERVER_IP_4}:5558" &
```

On the **client node**, run `./scripts/run_experiment.sh` as described above.

## Aggregating Results and Generating Plots

[comparison.py](scripts/comparison.py) reads results across strategies and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — just copy them as-is under the corresponding strategy folder:

```text
results/
├── magnet_lp_0.01/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/        # per-instance Usagi --metrics logs (N = 1..4)
├── vllm_router_rr/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/
├── vllm_router_cache_aware/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/
└── vllm_router_precise/
    └── job_xxxx/
        ├── window_0.json
        └── metrics_<N>/
```

To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under each strategy folder.

### Running the Script

```bash
python3 scripts/comparison.py <root_dir> --output <output_prefix>
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `strategy/run/` subfolders  |
| `--output` | `comparison` | Prefix for all output files                           |

With SciPy 1.15 or later, run `python3 scripts/statistical_significance.py <root_dir> --magnet magnet_lp_0.01` on the same results directory to compare Magnet against each baseline using two-sided Welch tests with Holm-adjusted p-values and 95% bootstrap confidence intervals for relative changes.

### SLO Attainment

[scripts/slo_attainment.py](scripts/slo_attainment.py) compares joint TTFT and TPOT attainment on both workloads. Use the ChatAlpaca results root with `requests.csv` and the Mooncake results root with `window_0.json` in each `job_*/` directory.

```bash
python3 scripts/slo_attainment.py /path/to/chatalpaca/results /path/to/mooncake/results \
  --ttft-ms 250 --tpot-ms 100 --alpha 8 4 2 1 0.5 0.25 0.125
```

The example shows the default thresholds and scales.
