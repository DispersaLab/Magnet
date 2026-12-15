# Ablation Study

This artifact provides guidelines to reproduce the ablation study presented in Section V.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- least-loaded-tokens plugin (see [code/least-loaded-tokens/](../../../code/least-loaded-tokens/))
- GuideLLM 0.3.1 (see [dependencies/guidellm/README.md](../../../dependencies/guidellm-0.3.1/README.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Scheduler)
- At least 4x GPUs on each Serving Instance (We used 4x GH200 per node for this experiment)

## Dependencies

- Mooncake ToolAgent trace (see [datasets/mooncake](../../../datasets/mooncake/README.md))

## Workflow - Dataset Generation

Go to [datasets/mooncake](../../../datasets/mooncake/README.md) and run:

```bash
cd ../../../datasets/mooncake
./gen_dataset.sh
```

This downloads the tokenizer for `openai/gpt-oss-20b` and runs `process_dataset.py` to produce `processed_toolagent_trace.csv`, which is the dataset used in this experiment. Move it to the `data/` directory before running the SLURM scripts:

```bash
mkdir -p ../../experiments/artifact-3/ablation/data/
mv processed_toolagent_trace.csv ../../experiments/artifact-3/ablation/data/
```

## Workflow - Common Server Setup

All four ablation experiments use the same Usagi server configuration. On each of the 4 **server nodes**, define the following parameters:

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

> **Only Push variants:** set `SCHEDULER_PULL=false` in the environment before starting Usagi for both Only Push experiments.

### Prerequisites

Build magnet, the llm-kvcache-affinity plugin, and the least-loaded-tokens plugin (from the repo root `Magnet/`):

```bash
cargo build --release \
  --manifest-path magnet/Cargo.toml
cargo build --release --target wasm32-wasip2 \
  --manifest-path evaluation/code/llm-kvcache-affinity/Cargo.toml
cargo build --release --target wasm32-wasip2 \
  --manifest-path evaluation/code/least-loaded-tokens/Cargo.toml
```

Or use the Docker image (see [SLURM.md](SLURM.md)) which builds and packages all three automatically.

## Workflow - Hybrid + Least Loaded

This setup uses Magnet in **push-pull** mode (workers actively pull requests) with the **least-loaded-tokens** plugin, which routes by least active in-flight tokens (load-aware).

On the **scheduler node**, resolve the config:

```bash
MODEL_NAME="openai/gpt-oss-20b"

python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet-load-aware.yaml \
  --out /tmp/magnet-config.yaml \
  --hf-cache-dir "${STORAGE_PATH}"
```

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

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Workflow - Hybrid + Precise

This variant uses Magnet in **push-pull** mode with the **llm-kvcache-affinity** plugin (precise, KV-cache-aware routing). It combines pull-based dispatch with cache-locality-aware server selection.

On the **scheduler node**, resolve the config:

```bash
MODEL_NAME="openai/gpt-oss-20b"
LOAD_PENALTY=0.01

python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet-precise.yaml \
  --out /tmp/magnet-config.yaml \
  --hf-cache-dir "${STORAGE_PATH}" \
  --load-penalty "${LOAD_PENALTY}"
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

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Workflow - Only Push + Least Loaded

This variant isolates the push side of the scheduler: Magnet operates in **push-pull** mode but worker pulling is disabled (`SCHEDULER_PULL=false`), so requests are only dispatched via push. The routing policy is the **least-loaded-tokens** plugin.

On each **server node**, set `SCHEDULER_PULL=false` in the environment before starting Usagi (in addition to the common server flags above).

On the **scheduler node**, resolve the config:

```bash
python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet-only-push.yaml \
  --out /tmp/magnet-config.yaml \
  --hf-cache-dir "${STORAGE_PATH}"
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

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Workflow - Only Push + Precise

Follow the Only Push + Least Loaded workflow with `SCHEDULER_PULL=false`,
a push batch size of 256, and a 100 ms push timeout. On the scheduler node,
prepare the Precise configuration with a load penalty of 0.01.

```bash
python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet-only-push-precise.yaml \
  --out /tmp/magnet-config.yaml \
  --hf-cache-dir "${STORAGE_PATH}" \
  --load-penalty 0.01
```

Start `magnet-bin` with the same backend arguments and run `./scripts/run_experiment.sh` on the client node.

### Metrics

Each Usagi instance is started with `--metrics`, writing a per-request log to `metrics_<N>/metrics.csv` (one directory per server) inside each run folder. [comparison.py](scripts/comparison.py) uses these **only** to compute the **Load Imbalance Ratio (LIR, by requests)** across instances. The per-request TTFT/latency ECDFs and the percentile table instead come from the client-side (end-to-end) per-request data in the GuideLLM JSON reports (`window_0.json`).

Magnet also exposes a `GET /metrics` JSON endpoint with aggregate request/cache/load stats, scraped by the `run_job_magnet_*.sh` scripts into `results/magnet_metrics.csv` after each run.

## Aggregating Results and Generating Plots

[comparison.py](scripts/comparison.py) reads results across ablation variants and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — just copy them as-is under the corresponding variant folder:

```text
results/
├── ablation_hybrid_ll/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/        # per-instance Usagi --metrics logs (N = 1..4)
├── ablation_hybrid_precise_lp_0.01/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/
├── ablation_only_push_ll/
│   └── job_xxxx/
│       ├── window_0.json
│       └── metrics_<N>/
└── ablation_only_push_precise_lp_0.01/
    └── job_xxxx/
        ├── window_0.json
        └── metrics_<N>/
```

To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under each variant folder.

### Running the Script

```bash
python3 scripts/comparison.py <root_dir> --output <output_prefix>
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `variant/run/` subfolders   |
| `--output` | `comparison` | Prefix for all output files                           |
