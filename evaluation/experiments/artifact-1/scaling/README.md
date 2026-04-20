# Scaling

This artifact provides guidelines to reproduce the experiment presented in Section II evaluating how continuous and static batching scale with the number of GPUs. Continuous batching uses multiple independent serving instances behind a load balancer; static batching uses a single multi-GPU instance via the `--parallelism` flag.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Guidellm v0.5.2 (see [dependencies/guidellm/README.md](../../../dependencies/guidellm/README.md))
- KV-Cache Router (see [code/kv-cache-router/README.md](../../../code/kv-cache-router/README.md)). In this experiment, it acts as load balancer.

## Hardware Requirements

It depends on the configuration and on how many serving instances are used.

For Continuous Batching:
- (2 + N)x Compute nodes (1x Load Generator, 1x KV-Cache Router, Nx Serving Instances)
- At least 1x GPU per Serving Instance (We used a GH200 for this experiment)

For Static Batching:
- 2x Compute nodes (1x Load Generator, 1x Serving Instance)
- At least Nx GPUs on the Serving Instance (We used a GH200 for this experiment)

## Dependencies

- Servegen "m-mid" trace (see [datasets/servegen](../../../datasets/servegen/README.md))

## Workflow - Trace Generation

To generate the trace used in this experiment, go to [datasets/servegen](../../../datasets/servegen/README.md) and run the following command:

```bash
cd ../../../datasets/servegen
./generate-trace.py --maximum-rate 100 --model m-mid --windows-output windows_summary.csv
```

## Workflow - Continuous Batching

On each node dedicated to a serving instance, define the following parameters:

```bash
ENGINE="vllm-async"
STORAGE_PATH="path/to/save/the/model"
MODEL_NAME="Qwen/Qwen2.5-1.5B"
```

and run the following command:

```bash
usagi \
  --model "Qwen/Qwen2.5-1.5B" \
  --host "0.0.0.0" \
  --tensor-parallel-size 1 \
  --gpu-memory-utilization 0.90 \
  --dtype bfloat16 \
  --kv-cache-dtype fp8 \
  --enable-chunked-prefill \
  --enable-prefix-caching \
  --max-num-batched-tokens 262144 \
  --metrics \
  --metrics-dir "path/to/save/additional/metrics" \
  --max-num-seqs 512 &
```

On the node dedicated to the KV-Cache Router, run (adapting `--server-addrs` and `--num-servers` to the number of instances):

```bash
kv-cache-router \
  --server-addrs "http://${SERVER_IP_1}:${SERVER_PORT}/api" \
  --server-addrs "http://${SERVER_IP_2}:${SERVER_PORT}/api" \
  --num-servers 2 \
  --routing-policy Serverless &
```

On the node dedicated for executing the load generator, modify [scripts/run_benchmark.py](scripts/run_benchmark.py) with the relevant parameters (IP of the router, dataset path, etc.) and run from the `scaling/` directory:

```bash
./scripts/run_experiment.sh
```

## Workflow - Static Batching

On the node dedicated for executing the serving instance, define the following parameters:

```bash
ENGINE="vllm-sync-batch-scalable"
STORAGE_PATH="path/to/save/the/model"
MODEL_NAME="Qwen/Qwen2.5-1.5B"
TIMEOUT_VAL="0.500" # Change it to try different timeout values
MAX_TOKENS="262144" # Change it to try different batch sizes
PARALLELISM="1"     # Number of serving instances (up to the number of GPUs in the node)
```

and run the following command:

```bash
usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --max-num-batched-tokens ${MAX_TOKENS} \
    --metrics \
    --metrics-dir "${RES_DIR}/" \
    --enable-prefix-caching \
    --max-num-seqs 512 \
    --max-seqs 512 \
    --max-timeout ${TIMEOUT_VAL} \
    --max-tokens ${MAX_TOKENS} \
    --parallelism ${PARALLELISM} &
```

On the node dedicated for executing the load generator, modify [scripts/run_benchmark.py](scripts/run_benchmark.py) with the relevant parameters (IP address of the server, dataset path, etc.) and run from the `scaling/` directory:

```bash
./scripts/run_experiment.sh
```

Results will be saved to `results/scaling/job/` as `window_<N>.csv` files (one per benchmark window), plus optional `window_<N>_vllm_metrics.csv` files if `--metrics` is enabled on the server.

## Aggregating Results and Generating Plots

[scripts/aggregate.py](scripts/aggregate.py) reads results across strategies and runs, aggregates them, and produces publication-ready PDF plots and LaTeX tables.

### Expected Directory Structure

Each experiment run goes in a separate `run_XX/` folder, nested under a strategy name that identifies the configuration. Use descriptive names to make plots readable:

```text
results/
└── run_01/
    ├── CB (1 GPU)/
    │   ├── window_0.csv
    │   ├── window_1.csv
    │   ├── ...
    │   └── window_<N>.csv  
    ├── CB (2 GPUs)/
    │   ├── window_0.csv
    │   └── ...
    ├── CB (4 GPUs)/
    │   └── ...
    ├── SB (1 GPU)/
    │   └── ...
    ├── SB (2 GPUs)/
    │   └── ...
    └── SB (4 GPUs)/
        └── ...
```

To compare across multiple independent runs, add `run_02/`, `run_03/`, etc. with the same structure. Metrics will be averaged across runs with weighted aggregation.

### Running the Script

```bash
python3 scripts/aggregate.py <root_dir> --output <output_prefix>
```

| Argument   | Default      | Description                                              |
| ---------- | ------------ | -------------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `run_id/strategy/window_*.csv` |
| `--output` | `comparison` | Prefix for all output files                              |
             
A per-window and global summary (mean ± std, weighted by successful requests) is also printed to stdout.
