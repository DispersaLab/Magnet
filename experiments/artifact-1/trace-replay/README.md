# Trace Replay

This artifact provides guidelines to reproduce the experiment presented in Section II evaluating continuous and static batching via faithful 1:1 replay of a Servegen trace window (18:00–22:00). The focus is on batch-level dynamics (batch duration, idle time, intra-batch imbalance) in addition to standard latency metrics.

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- Load Generator (see [code/load-generator/README.md](../../../code/load-generator/README.md))

## Hardware Requirements

- 2x Compute nodes (1x Load Generator, 1x Serving Instance)
- At least 1x GPU on the Serving Instance (We used a GH200 for this experiment)

## Dependencies

- Servegen "m-mid" trace (see [datasets/servegen-m-mid](../../../datasets/servegen/README.md))

## Workflow - Trace Generation

First, generate the base Servegen trace. Go to [datasets/servegen-m-mid](../../../datasets/servegen/README.md) and run:

```bash
cd ../../../datasets/servegen
./generate-trace.py --maximum-rate 100 --model m-mid --windows-output windows_summary.csv
```

Among the output files, identify the one named `workload.csv`. Move it to the `trace-replay/` directory:

```bash
mv workload.csv ../../experiments/artifact-1/trace-replay/
```

Then go back to the `trace-replay/` directory and convert it to the replay trace format using [scripts/generate-conv-trace.py](scripts/generate-conv-trace.py):

```bash
cd ../../experiments/artifact-1/trace-replay
python3 scripts/generate-conv-trace.py --dataset workload.csv --time-range 18:00-22:00
```

This produces `trace.json`, which is the trace used in this experiment. Move it to the `data/` directory inside `trace-replay/` before running the SLURM scripts:

```bash
mv trace.json data/
```

Alternatively, edit the `TRACE_PATH` variable at the top of each script to point to the actual location of the file.

## Workflow - Continuous Batching

On the node dedicated for executing the serving instance, define the following parameters:

```bash
ENGINE="vllm-async"
STORAGE_PATH="path/to/save/the/model"
MODEL_NAME="Qwen/Qwen2.5-1.5B"
```

and run the following command:

```bash
usagi \
  --engine vllm-async \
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

On the node dedicated for executing the load generator, set `TRACE_PATH` and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `trace-replay/` directory:

```bash
./scripts/run_experiment.sh
```

## Workflow - Static Batching

On the node dedicated for executing the serving instance, define the following parameters:

```bash
ENGINE="vllm-async-batch"
STORAGE_PATH="path/to/save/the/model"
MODEL_NAME="Qwen/Qwen2.5-1.5B"
TIMEOUT_VAL="0.500" # Change it to try different timeout values
MAX_TOKENS="262144" # Change it to try different batch sizes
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
    --dispatch-delay 0.015 &
```

## Experiment

On the node dedicated for executing the load generator, set `SERVER_IP`, `TRACE_PATH`, and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `trace-replay/` directory:

```bash
./scripts/run_experiment.sh
```

Results will be saved to the directory specified by `RESULTS_DIR` as `summary.csv` (aggregate metrics) and `requests.csv` (per-request metrics). If `--metrics` is enabled on the server, `batch_metrics.csv` also be available in the metrics directory.

## Aggregating Results and Generating Plots

[scripts/comparison.py](scripts/comparison.py) reads results across strategies and runs, then produces publication-ready PDF plots and a summary table.

### Expected Directory Structure

Organize the results from both experiments into the following layout before running the script:

```text
results/
├── continuous_batching/
│   └── run_01/
│       ├── summary.csv         # from load-generator
│       ├── batch_metrics.csv   # optional, from Usagi --metrics
└── static_batching/
    └── run_01/
        ├── summary.csv
        ├── batch_metrics.csv
```

To compare across multiple independent runs, add `run_02/`, `run_03/`, etc. under each strategy folder.

### Running the Script

```bash
python3 scripts/comparison.py <root_dir> --output <output_prefix> --bucket <bucket>
```

| Argument     | Default      | Description                                          |
| ------------ | ------------ | ---------------------------------------------------- |
| `root_dir`   | *(required)* | Root directory containing `strategy/run/` subfolders |
| `--output`   | `comparison` | Prefix for all output files                          |
| `--bucket`   | `10s`        | Time bucket for timeline plots: `1s`, `10s`, `5m`    |

A global summary table (RPS, TTFT, latency, success ratio, GPU utilization, batch stats) is also printed to stdout.
