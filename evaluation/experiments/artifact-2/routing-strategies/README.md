# Routing Strategies

This artifact provides guidelines to reproduce the experiment presented in Section II on routing strategies.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Load Generator (see [code/load-generator/README.md](../../../code/load-generator/README.md))
- KV-Cache Router (see [code/kv-cache-router/README.md](../../../code/kv-cache-router/README.md))
- vLLM Router (see [dependencies/vllm-router/README.md](../../../dependencies/vllm-router/README.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Router)
- At least 1x GPU on the Serving Instance (We used a GH200 for this experiment)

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

Then go back to the `routing-strategies/` directory and convert the trace to the replay format using [scripts/generate-conv-trace.py](scripts/generate-conv-trace.py):

```bash
cd ../../experiments/artifact-2/routing-strategies
python3 scripts/generate-conv-trace.py --csv-dataset ../../../datasets/servegen/workload.csv --chat-dataset ../../../datasets/chatalpaca/chatalpaca-20k.json --time-range 10:03-10:09
```

This produces `trace_conversational.json`, which is the trace used in this experiment. Move it to the `data/` directory before running the SLURM scripts:

```bash
mkdir -p data/
mv trace_conversational.json data/
```

## Workflow - Serverless

On each of the 4 **server nodes**, define the following parameters:

```bash
ENGINE="vllm-async"
STORAGE_PATH="path/to/save/the/model"
RESULTS_DIR="path/to/results"
N=1  # Change to 2, 3, 4 for each server node
```

and run:

```bash
usagi \
  --model "openai/gpt-oss-20b" \
  --host "0.0.0.0" \
  --port 8000 \
  --tensor-parallel-size 1 \
  --gpu-memory-utilization 0.90 \
  --dtype bfloat16 \
  --kv-cache-dtype fp8 \
  --enable-chunked-prefill \
  --enable-prefix-caching \
  --max-num-seqs 256 \
  --metrics \
  --metrics-dir "${RESULTS_DIR}/metrics_${N}/" &
```

On the **router node**, define the server addresses and run:

```bash
SERVER_IP_1="<ip-of-server-1>"
SERVER_IP_2="<ip-of-server-2>"
SERVER_IP_3="<ip-of-server-3>"
SERVER_IP_4="<ip-of-server-4>"
SERVER_PORT=8000
```

```bash
kv-cache-router \
  --server-addrs "http://${SERVER_IP_1}:${SERVER_PORT}/api" \
  --server-addrs "http://${SERVER_IP_2}:${SERVER_PORT}/api" \
  --server-addrs "http://${SERVER_IP_3}:${SERVER_PORT}/api" \
  --server-addrs "http://${SERVER_IP_4}:${SERVER_PORT}/api" \
  --num-servers 4 \
  --chat-template "<\|start\|>user<\|message\|>(?s)(.*?)<\|end\|>" \
  --routing-policy Serverless &
```

On the **client node**, set `SERVER_IP`, `TRACE_PATH`, and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `routing-strategies/` directory:

```bash
./scripts/run_experiment.sh
```

## Workflow - Always Miss

The setup is identical to Serverless. The only difference is the routing policy on the router node: `--routing-policy AlwaysCacheMiss`.

This is the baseline strategy — every request is treated as a cache cold start with no session affinity, so no KV-cache reuse occurs across turns or across requests from the same conversation.

## Workflow - vLLM Router Cache Aware

On each of the 4 **server nodes**, use the same `usagi` setup as in the Serverless workflow.

On the **router node**:

```bash
ROUTER_PORT=8080
```

```bash
vllm-router \
  --host "0.0.0.0" \
  --port ${ROUTER_PORT} \
  --worker-urls \
    "http://${SERVER_IP_1}:${SERVER_PORT}/api" \
    "http://${SERVER_IP_2}:${SERVER_PORT}/api" \
    "http://${SERVER_IP_3}:${SERVER_PORT}/api" \
    "http://${SERVER_IP_4}:${SERVER_PORT}/api" \
  --policy cache_aware \
  --cache-threshold 0.5 \
  --balance-abs-threshold 32 \
  --balance-rel-threshold 1.1 &
```

On the **client node**, set `SERVER_IP`, `TRACE_PATH`, and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `routing-strategies/` directory:

```bash
./scripts/run_experiment.sh
```

## Aggregating Results and Generating Plots

The script [scripts/comparison.py](scripts/comparison.py) reads results across strategies and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — just copy them as-is under the corresponding strategy folder:

```text
results/
├── serverless/
│   └── job_xxxx/
│       ├── summary.csv          # from load-generator
│       ├── requests.csv         # per-request metrics
│       └── metrics_<N>/         # from Usagi --metrics (optional)
├── always_miss/
│   └── job_xxxx/
│       ├── summary.csv
│       └── requests.csv
└── vllm_router_cache_aware/
    └── job_xxxx/
        ├── summary.csv
        └── requests.csv
```

To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under each strategy folder.

### Running the Script

```bash
python3 scripts/comparison.py <root_dir> --output <output_prefix> --bucket <bucket>
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `strategy/run/` subfolders  |
| `--output` | `comparison` | Prefix for all output files                           |
| `--bucket` | `10s`        | Time bucket for timeline plots: `1s`, `10s`, `5m`     |
