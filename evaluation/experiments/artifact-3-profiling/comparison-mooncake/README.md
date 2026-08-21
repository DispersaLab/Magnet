# Comparison — Mooncake Tool&Agent Trace (magnet profiling)

This artifact provides guidelines to reproduce the runtime overhead study presented in
Section V. It runs **magnet** on the agentic (Mooncake Tool&Agent) workload with
heap-allocation profiling (DHAT, Valgrind Massif) and CPU/WASM hotpath profiling
(hotpath, wasmtime guest profiler) enabled, to characterize the scheduler's own memory
and CPU overhead. All server-side and client-side components are identical to
`artifact-3/comparison-mooncake`; only the scheduler build differs (a profiling-instrumented
`magnet-bin` + the `llm-kvcache-affinity` WASM plugin).

The vLLM-Router baselines (cache-aware, round-robin) and the non-instrumented Magnet run are
**not** duplicated here — they remain in [`artifact-3/comparison-mooncake`](../../artifact-3/comparison-mooncake).
To compare throughput/latency alongside the profiling run, merge the `results/<strategy>/`
folders under a common root before plotting (see [Aggregating Results](#aggregating-results-and-generating-plots)).

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [artifact-3/comparison-mooncake/docker/Dockerfile.cuda12](../../artifact-3/comparison-mooncake/docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- GuideLLM 0.3.1 (see [dependencies/guidellm-0.3.1/README.md](../../../dependencies/guidellm-0.3.1/README.md))
- Valgrind (for the Massif heap-profiling variant; bundled in the `magnet-dhat` Docker image, see [SLURM.md](SLURM.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Router)
- At least 4x GPUs on each Serving Instance (We used 4x GH200 per node for this experiment)

## Dependencies

- Mooncake Tool&Agent trace (see [datasets/mooncake](../../../datasets/mooncake/README.md))

## Workflow - Dataset Generation

Go to [datasets/mooncake](../../../datasets/mooncake/README.md) and run:

```bash
cd ../../../datasets/mooncake
bash gen_dataset.sh
```

This downloads the tokenizer for `openai/gpt-oss-20b` and runs `process_dataset.py` to
produce `processed_toolagent_trace.csv`, which is the dataset used in this experiment.
Move it to the `data/` directory of this experiment before running:

```bash
mkdir -p ../../experiments/artifact-3-profiling/comparison-mooncake/data/
mv processed_toolagent_trace.csv ../../experiments/artifact-3-profiling/comparison-mooncake/data/
```

## Workflow - Common Server Setup

All experiments use the same Usagi server configuration. On each of the 4 **server nodes**, define the following parameters:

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

## Workflow - magnet

### Prerequisites

Build magnet and the llm-kvcache-affinity plugin (from the repo root `Magnet/`):

```bash
cargo build --release \
  --manifest-path magnet/Cargo.toml
cargo build --release --target wasm32-wasip2 \
  --manifest-path evaluation/code/llm-kvcache-affinity/Cargo.toml
```

To reproduce the profiling variants below, build `magnet-bin` with the corresponding Cargo
feature instead of the plain build above (see
[magnet/docs/profiling.md](../../../../magnet/docs/profiling.md) for the full description of
the profiling features, environment variables, and output files):

```bash
# hotpath CPU profiling (used by run_job_magnet_hotpath.sh)
cargo install --path magnet --bin magnet-bin --features hotpath

# wasmtime GuestProfiler + WASM memory profiling (used by run_job_magnet_wasm_profiling.sh)
cargo install --path magnet --bin magnet-bin --features wasm-profiling

# jemalloc memory profiling: HostData store stats + peak process heap
# (used by run_job_magnet_memory_profiling.sh)
cargo install --path magnet --bin magnet-bin --features memory-profiling

# DHAT heap allocation profiling (used by job_magnet_dhat.sh, and — for its bundled
# Valgrind + debug symbols — by job_magnet_massif.sh; manual runs only)
cargo install --path magnet --bin magnet-bin \
  --no-default-features --features dhat-heap --profile release-dhat
```

Or use the Docker images (see [SLURM.md](SLURM.md)) which build and package the plain,
hotpath, wasm-profiling, memory-profiling, and DHAT variants automatically.

### Prepare the config

On the **router node**, resolve the tokenizer path and write the final config:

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

`prepare_config.py` uses `huggingface_hub` to locate `tokenizer.json` and `tokenizer_config.json`
in the HuggingFace cache (shared on NFS — the files are downloaded by usagi when loading the model).

### Start the scheduler

On the **router node**:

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

## Aggregating Results and Generating Plots

[comparison.py](scripts/comparison.py) reads results across strategies and runs, then produces
publication-ready PDF plots and a summary table.

### Expected Directory Structure

The `job_xxxx/` folders are generated directly by the benchmark — copy them as-is under the
corresponding strategy folder. Merge the magnet results (from this experiment) with the
baselines (from `artifact-3/comparison-mooncake`) under a common root:

```text
results/
├── magnet_lp_0.01/        # this experiment
│   └── job_xxxx/
│       └── window_0.csv
├── magnet_cache_aware_lp_0.01/     # from artifact-3 (optional)
│   └── job_xxxx/
│       └── window_0.csv
├── vllm_router_cache_aware/        # from artifact-3
│   └── job_xxxx/
│       └── window_0.csv
└── vllm_router_rr/                 # from artifact-3
    └── job_xxxx/
        └── window_0.csv
```

To compare across multiple independent runs, add more `job_xxxx/` folders (one per run) under
each strategy folder.

### Running the Script

```bash
python3 scripts/comparison.py results/ --output comparison
```

| Argument   | Default      | Description                                           |
| ---------- | ------------ | ----------------------------------------------------- |
| `root_dir` | *(required)* | Root directory containing `strategy/run/` subfolders  |
| `--output` | `comparison` | Prefix for all output files                           |

### Memory Profiling Timeline

`run_job_magnet_memory_profiling.sh` no longer generates the heap timeline plot
automatically — run [scripts/plot_memory_profile.py](scripts/plot_memory_profile.py) manually
on the resulting `hostdata-profiling.json`:

```bash
# Single run: prints a text summary and writes hostdata-profiling_timeline.pdf next to it
python3 scripts/plot_memory_profile.py results/magnet_memprof_lp_0.01/job_xxxx/hostdata-profiling.json
```

Every submission of `run_job_magnet_memory_profiling.sh` uses the same `EXP_ID`
(`magnet_memprof_lp_0.01`), so repeated submissions accumulate multiple `job_xxxx/` folders
directly under `results/magnet_memprof_lp_0.01/`. Point the script at that directory to process
all of them at once: it writes a timeline plot per run and prints a mean±std (ddof=1) summary
table across all runs found.

```bash
python3 scripts/plot_memory_profile.py results/magnet_memprof_lp_0.01/
```
