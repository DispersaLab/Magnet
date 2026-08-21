# Comparison (Mooncake Tool&Agent) with magnet — SLURM Workflow

Instructions to reproduce the experiment on CSCS Clariden.Alps.

## Prepare the Experiment

The repository must be cloned under `$SCRATCH`. All images that copy local source code must be built from the **repo root** (`$SCRATCH/Magnet`) so that the `COPY` paths in the Dockerfiles resolve correctly.

Prepare the environment and allocate one node for the building process:

```bash
cd $SCRATCH/Magnet
mkdir -p $SCRATCH/ce-images

srun -A <ACCOUNT> --pty bash
```

Build the Usagi image (same as artifact-3):

```bash
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-3/comparison-mooncake/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the magnet image. The image contains `magnet-bin` and the `llm_kvcache_affinity.wasm` plugin at `/opt/magnet/`. The build context must be the **repo root** so the Dockerfile can access both `magnet/` and `evaluation/code/llm-kvcache-affinity/`:

```bash
podman build -t magnet \
  -f magnet/docker/Dockerfile \
  .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/magnet.sqsh \
  podman://magnet
```

This plain image is used by the baseline `scripts/run_job_magnet.sh`. The profiling variants below need four additional images (see [magnet/docs/profiling.md](../../../../magnet/docs/profiling.md) for the profiling features).

Build the magnet image with **hotpath CPU profiling** enabled, used by `scripts/run_job_magnet_hotpath.sh`:

```bash
podman build -t magnet-hotpath \
  -f magnet/docker/Dockerfile.hotpath \
  .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/magnet-hotpath.sqsh \
  podman://magnet-hotpath
```

Build the magnet image with **wasmtime GuestProfiler + WASM memory profiling** enabled, used by `scripts/run_job_magnet_wasm_profiling.sh`:

```bash
podman build -t magnet-wasm \
  -f magnet/docker/Dockerfile.wasm \
  .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/magnet-wasm.sqsh \
  podman://magnet-wasm
```

Build the magnet image with **jemalloc memory profiling** enabled (HostData store stats + peak process heap), used by `scripts/run_job_magnet_memory_profiling.sh`:

```bash
podman build -t magnet-memory \
  -f magnet/docker/Dockerfile.memory \
  .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/magnet-memory.sqsh \
  podman://magnet-memory
```

Build the magnet image with **DHAT heap profiling** enabled, used by `scripts/job_magnet_dhat.sh`. It also bundles Valgrind and debug symbols, so it is reused by `scripts/job_magnet_massif.sh` for the Massif heap-over-time profile (both are manual-only jobs):

```bash
podman build -t magnet-dhat \
  -f magnet/docker/Dockerfile.dhat \
  .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/magnet-dhat.sqsh \
  podman://magnet-dhat
```

Build the GuideLLM 0.3.1 image (same as artifact-3):

```bash
podman build -t guidellm-0.3.1 \
  -f evaluation/dependencies/guidellm-0.3.1/docker/Dockerfile.guidellm .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/guidellm-v0.3.1.sqsh \
  podman://guidellm-0.3.1
```

> The vLLM-Router and non-instrumented Magnet images are **not** needed here — those baselines
> are reproduced in [`artifact-3/comparison-mooncake`](../../artifact-3/comparison-mooncake).

## Prepare the Trace

If the trace was already generated for artifact-3, copy it:

```bash
mkdir -p evaluation/experiments/artifact-3-profiling/comparison-mooncake/data
cp evaluation/datasets/mooncake/processed_toolagent_trace.csv \
   evaluation/experiments/artifact-3-profiling/comparison-mooncake/data/
```

Otherwise, generate it following the instructions in [README.md](README.md#workflow---dataset-generation).

## Run

Submit the jobs from the `comparison-mooncake/` directory.

For the main magnet run (Hybrid Push-Pull + KV-cache-affinity routing):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet.sh
```

For the profiling variants (optional, require the `magnet-hotpath` / `magnet-wasm` / `magnet-memory` images built above):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_hotpath.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_wasm_profiling.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_memory_profiling.sh
```

The DHAT and Massif heap profiles are manual-only jobs (intentionally not picked up by `launch_experiments.sh`, which submits every `run_job*.sh`) and require the `magnet-dhat` image:

```bash
sbatch --parsable -A a-g200 -p normal scripts/job_magnet_dhat.sh
sbatch --parsable -A a-g200 -p normal scripts/job_magnet_massif.sh
```

To submit all magnet `run_job*.sh` jobs at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md#aggregating-results-and-generating-plots).
Remember to merge the baseline `results/` folders from `artifact-3/comparison-mooncake`
before invoking `comparison.py`.
