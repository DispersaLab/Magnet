# Comparison — ChatAlpaca Trace (magnet profiling)

This artifact provides guidelines to reproduce the runtime overhead study presented in
Section V. It runs **magnet** on a conversational (ChatAlpaca) workload with heap-allocation
profiling (DHAT, Valgrind Massif) and CPU/WASM hotpath profiling (hotpath, wasmtime guest
profiler) enabled, to characterize the scheduler's own memory and CPU overhead. All
server-side and client-side components are identical to `artifact-3/comparison-chatalpaca`;
only the scheduler build differs (a profiling-instrumented `magnet-bin`).

> **CSCS Clariden.Alps (SLURM):** To reproduce this experiment on the CSCS Clariden.Alps cluster, prepare the trace and then follow the instructions in [SLURM.md](SLURM.md).

## Software Requirements

- Usagi (see [docker/Dockerfile.cuda12](../../artifact-3/comparison-chatalpaca/docker/Dockerfile.cuda12) or [code/usagi/README.md](../../../code/usagi/README.md))
- magnet (see [magnet/README.md](../../../../magnet/README.md))
- llm-kvcache-affinity plugin (see [code/llm-kvcache-affinity/README.md](../../../code/llm-kvcache-affinity/README.md))
- Load Generator (see [code/load-generator/README.md](../../../code/load-generator/README.md))
- Valgrind (for the Massif heap-profiling variant; bundled in the `magnet-dhat` Docker image, see [SLURM.md](SLURM.md))

## Hardware Requirements

- 6x Compute nodes (1x Load Generator, 4x Serving Instance, 1x Router)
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

Then go back to the `comparison-chatalpaca/` directory and convert the trace to the replay format using the same script from artifact-3:

```bash
cd ../../experiments/artifact-3/comparison-chatalpaca
python3 scripts/generate-conv-trace.py --csv-dataset ../../../datasets/servegen/workload.csv --chat-dataset ../../../datasets/chatalpaca/chatalpaca-20k.json --time-range 10:03-10:09
```

This produces `trace_conversational.json`. Move it to the `data/` directory of this experiment before running:

```bash
mkdir -p ../../artifact-3-profiling/comparison-chatalpaca/data/
mv trace_conversational.json ../../artifact-3-profiling/comparison-chatalpaca/data/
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

On the **client node**, set `SERVER_IP`, `TRACE_PATH`, and `RESULTS_DIR` in [scripts/run_experiment.sh](scripts/run_experiment.sh), then run from the `comparison-chatalpaca/` directory:

```bash
./scripts/run_experiment.sh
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
  --backend "http://${SERVER_IP_4}:8000" &
```

On the **client node**, run `./scripts/run_experiment.sh` as described above.

## Aggregating Results and Generating Plots

[comparison.py](scripts/comparison.py) reads results across strategies and produces publication-ready PDF plots.

### Expected Directory Structure

```text
results/
└── magnet_lp_0.01/
    └── job_xxxx/
        ├── summary.csv          # from load-generator
        ├── requests.csv         # per-request metrics
        └── metrics_<N>/         # from Usagi --metrics
```

### Running the Script

```bash
python3 scripts/comparison.py \
  results/ --output comparison --bucket 10s
```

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
