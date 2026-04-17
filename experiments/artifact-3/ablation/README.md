# Ablation Study

This artifact provides guidelines to reproduce the ablation study presented in Section V.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Scheduler (see [code/scheduler/README.md](../../../code/scheduler/README.md))
- GuideLLM 0.3.1 (see [dependencies/guidellm/README.md](../../../dependencies/guidellm-0.3.1/README.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Scheduler)
- At least 4x GPUs on each Serving Instance (We used 4x GH200 per node for this experiment)

## Dependencies

- Mooncake ToolAgent trace (see [datasets/mooncake](../../../datasets/mooncake/README.md))

## Workflow - Dataset Generation

Go to [datasets/mooncake](../../../datasets/mooncake/README.md) and follow the instructions to produce `processed_toolagent_trace.csv`.

Alternatively, run directly from the `benchmark/multiturn-mooncake/` directory of the Usagi repository:

```bash
./gen_dataset.sh
```

This downloads the tokenizer for `openai/gpt-oss-20b` and runs `process_dataset.py` to produce `processed_toolagent_trace.csv`, which is the dataset used in this experiment.  Move it to the `data/` directory before running the SLURM scripts:

```bash
mv processed_toolagent_trace.csv $SCRATCH/Magnet/experiments/artifact-3/ablation/data/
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
  --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
```

> **Only Push variant:** for the [Only Push + Least Loaded](#workflow---only-push--least-loaded) experiment, disable worker pulling by setting `SCHEDULER_PULL=false` in the environment before starting Usagi.

## Workflow - Direct + Precise

This variant uses the scheduler in **direct** mode (no queue, requests are forwarded immediately) with a **precise** KV-cache-aware routing policy.

On the **scheduler node**:

```bash
SERVER_IP_1="<ip-of-server-1>"
SERVER_IP_2="<ip-of-server-2>"
SERVER_IP_3="<ip-of-server-3>"
SERVER_IP_4="<ip-of-server-4>"
LOAD_PENALTY=0.01
```

```bash
scheduler \
  --server-addrs "${SERVER_IP_1}" \
  --server-addrs "${SERVER_IP_2}" \
  --server-addrs "${SERVER_IP_3}" \
  --server-addrs "${SERVER_IP_4}" \
  --mode direct \
  --policy precise \
  --model "openai/gpt-oss-20b" \
  --load-penalty ${LOAD_PENALTY} \
  --python-hash-seed "42" \
  --metrics \
  --metrics-dir "${RESULTS_DIR}" &
```

On the **client node**, set `SERVER_IP` and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `ablation/` directory:

```bash
./scripts/run_experiment.sh
```

Results will be saved to `${RESULTS_DIR}/window_0.csv`.

## Workflow - Hybrid + Least Loaded

This variant uses the scheduler in **push-pull** mode (workers actively pull requests) with a **load-aware** (least-loaded) routing policy.

On the **scheduler node**:

```bash
scheduler \
  --server-addrs "${SERVER_IP_1}" \
  --server-addrs "${SERVER_IP_2}" \
  --server-addrs "${SERVER_IP_3}" \
  --server-addrs "${SERVER_IP_4}" \
  --mode push-pull \
  --policy load-aware \
  --push-batch-size 256 \
  --pull-batch-size 32 \
  --push-batch-timeout-ms 10 \
  --model "openai/gpt-oss-20b" \
  --load-penalty ${LOAD_PENALTY} \
  --metrics \
  --metrics-dir "${RESULTS_DIR}" &
```

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Workflow - Hybrid + Precise

This variant uses the scheduler in **push-pull** mode with a **precise** KV-cache-aware routing policy. It combines pull-based dispatch with cache-locality-aware server selection.

On the **scheduler node**:

```bash
scheduler \
  --server-addrs "${SERVER_IP_1}" \
  --server-addrs "${SERVER_IP_2}" \
  --server-addrs "${SERVER_IP_3}" \
  --server-addrs "${SERVER_IP_4}" \
  --mode push-pull \
  --policy precise \
  --push-batch-size 256 \
  --pull-batch-size 32 \
  --push-batch-timeout-ms 10 \
  --model "openai/gpt-oss-20b" \
  --load-penalty ${LOAD_PENALTY} \
  --python-hash-seed "42" \
  --metrics \
  --metrics-dir "${RESULTS_DIR}" &
```

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Workflow - Only Push + Least Loaded

This variant isolates the push side of the scheduler: the router operates in **push-pull** mode but worker pulling is disabled (`SCHEDULER_PULL=false`), so requests are only dispatched via push. The routing policy is **load-aware**.

On each **server node**, set `SCHEDULER_PULL=false` in the environment before starting Usagi (in addition to the common server flags above).

On the **scheduler node**:

```bash
scheduler \
  --server-addrs "${SERVER_IP_1}" \
  --server-addrs "${SERVER_IP_2}" \
  --server-addrs "${SERVER_IP_3}" \
  --server-addrs "${SERVER_IP_4}" \
  --mode push-pull \
  --policy load-aware \
  --push-batch-size 256 \
  --push-batch-timeout-ms 100 \
  --model "openai/gpt-oss-20b" \
  --load-penalty ${LOAD_PENALTY} \
  --metrics \
  --metrics-dir "${RESULTS_DIR}" &
```

On the **client node**, run `./scripts/run_experiment.sh` as above.

## Aggregating Results and Generating Plots

[comparison.py](comparison.py) reads results across ablation variants and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

Organize the results from all experiments into the following layout before running the script:

```text
results/
├── direct_precise/
│   └── run_01/
│       └── window_0.csv
├── hybrid_ll/
│   └── run_01/
│       └── window_0.csv
├── hybrid_precise/
│   └── run_01/
│       └── window_0.csv
└── only_push_ll/
    └── run_01/
        └── window_0.csv
```

To compare across multiple independent runs, add `run_02/`, `run_03/`, etc. under each variant folder.

### Running the Script

```bash
python3 comparison.py <root_dir> --output <output_prefix>
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `variant/run/` subfolders   |
| `--output` | `comparison` | Prefix for all output files                           |
