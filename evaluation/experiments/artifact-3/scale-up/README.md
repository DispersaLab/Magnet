# Scale-up Scenario

This artifact provides guidelines to reproduce the scaling experiment presented in Section V, comparing Magnet with dynamic scaling against a fixed single-server and a fixed four-server deployment.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

| Configuration | Initially active | Scale-up cost | Scale-down ratio | Scale-down cost |
| --- | ---: | ---: | ---: | ---: |
| Serverful | 4 | N/A | N/A | N/A |
| U100 | 1 | 100,000 | 0.4 | 40,000 |
| U200 | 1 | 200,000 | 0.2 | 40,000 |
| U400 | 1 | 400,000 | 0.1 | 40,000 |
| D20 | 1 | 200,000 | 0.1 | 20,000 |
| D80 | 1 | 200,000 | 0.4 | 80,000 |

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- Load Generator (see [code/load-generator/README.md](../../../code/load-generator/README.md))

## Hardware Requirements

- Up to 6x Compute nodes (1x Load Generator, up to 4x Serving Instance, 1x Scheduler)
- At least 1x GPU on each Serving Instance (We used a GH200 for this experiment)

## Dependencies

- Servegen "m-mid" trace (see [datasets/servegen](../../../datasets/servegen/README.md))
- ChatAlpaca Dataset (see [datasets/chatalpaca](../../../datasets/chatalpaca/README.md))

## Workflow - Trace Generation

First, download the ChatAlpaca dataset as described in [datasets/chatalpaca/README.md](../../../datasets/chatalpaca/README.md):

```bash
cd ../../../datasets/chatalpaca
wget https://raw.githubusercontent.com/icip-cas/ChatAlpaca/refs/heads/main/data/chatalpaca-20k.json
```

Then, generate the base Servegen trace. Go to [datasets/servegen](../../../datasets/servegen/README.md) and run:

```bash
cd ../servegen
./generate-trace.py --maximum-rate 300 --model m-mid --windows-output windows_summary.csv
```

Then go back to the `scale-up/` directory and convert the trace to the replay format using [scripts/generate-conv-trace.py](scripts/generate-conv-trace.py):

```bash
cd ../../experiments/artifact-3/scale-up
python3 scripts/generate-conv-trace.py --csv-dataset ../../../datasets/servegen/workload.csv --chat-dataset ../../../datasets/chatalpaca/chatalpaca-20k.json --time-range 10:03-10:09
```

This produces `trace_conversational.json`, which is the trace used in this experiment. Move it to the `data/` directory before running the SLURM scripts:

```bash
mkdir -p data/
mv trace_conversational.json data/
```


## Workflow - Common Server Setup

All three experiments use the same Usagi server configuration. On each **server node**, define the following parameters:

```bash
RESULTS_DIR="path/to/results"
ROUTER_IP="<ip-of-router>"
ROUTER_PORT=8080
N=1  # Change to 2, 3, 4 for multi-server experiments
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
  --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' \
  --metrics \
  --metrics-dir "${RESULTS_DIR}/metrics_${N}/" &
```

On the **client node**, set `SERVER_IP`, `TRACE_PATH`, and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `scale-up/` directory:

```bash
./scripts/run_experiment.sh
```

### Prerequisites

Build magnet and the llm-kvcache-affinity plugin (from the repo root `Magnet/`):

```bash
cargo build --release \
  --manifest-path magnet/Cargo.toml
cargo build --release --target wasm32-wasip2 \
  --manifest-path evaluation/code/llm-kvcache-affinity/Cargo.toml
```

Or use the Docker image (see [SLURM.md](SLURM.md)) which builds and packages both automatically.

## Workflow - Single Server

**Nodes needed:** 1 server node + 1 scheduler node + 1 client node

Start Usagi on **1 server node** as described above.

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

```bash
SERVER_IP_1="<ip-of-server-1>"
```

```bash
magnet-bin \
  --config /tmp/magnet-config.yaml \
  --backend "http://${SERVER_IP_1}:8000" \
  --push-endpoint "/api/push" &
```

On the **client node**, run `./scripts/run_experiment.sh` as described above.

## Workflow - Fixed Pool (4 Servers)

**Nodes needed:** 4 server nodes + 1 scheduler node + 1 client node

Start Usagi on all **4 server nodes** as described above.

On the **scheduler node**, resolve the config as above (`config/magnet.yaml`, no scaling block), then:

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

## Workflow - Magnet with Scaling

**Nodes needed:** 4 server nodes + 1 scheduler node + 1 client node

All 4 server nodes must be started upfront (same configuration as Fixed Pool), but only one is initially active. The scheduler scales the pool dynamically based on active in-flight tokens.

On the **scheduler node**, resolve `config/magnet-scaling.yaml` instead of the base config — it carries the `scaling` block (`enabled: true`, `initial_active: 1`, `scale_up_threshold: 200000`, `scale_down_threshold: 0.2`):

```bash
python3 scripts/prepare_config.py \
  --model "${MODEL_NAME}" \
  --config config/magnet-scaling.yaml \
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

On the **client node**, run `./scripts/run_experiment.sh` as described above.

### Metrics

Magnet exposes a `GET /metrics` JSON endpoint with aggregate request/cache/load stats, scraped by the `run_job_magnet*.sh` scripts into `results/magnet_metrics.csv` after each run.

## Aggregating Results and Generating Plots

[scripts/comparison.py](scripts/comparison.py) reads results across configurations and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — just copy them as-is under the corresponding configuration folder:

```text
results/
├── single/
│   └── job_xxxx/
│       ├── summary.csv          # from load-generator
│       ├── requests.csv         # per-request metrics
│       └── metrics_1/           # from Usagi --metrics
├── fixed_pool/
│   └── job_xxxx/
│       ├── summary.csv
│       ├── requests.csv
│       └── metrics_<N>/
└── scaling/
    └── job_xxxx/
        ├── summary.csv
        ├── requests.csv
        └── metrics_<N>/
```

To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under each configuration folder.

### Running the Script

```bash
python3 scripts/comparison.py <root_dir> --output <output_prefix> --bucket <bucket>
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `config/run/` subfolders    |
| `--output` | `comparison` | Prefix for all output files                           |
| `--bucket` | `10s`        | Time bucket for timeline plots: `1s`, `10s`, `5m`    |
