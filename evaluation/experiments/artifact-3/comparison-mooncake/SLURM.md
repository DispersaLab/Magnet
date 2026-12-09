# Comparison (Mooncake Tool&Agent) - SLURM Workflow

Instructions to reproduce the experiment on CSCS Clariden.Alps.

## Prepare the Experiment

The repository must be cloned under `$SCRATCH`. All images that copy local source code must be built from the **repo root** (`$SCRATCH/Magnet`) so that the `COPY` paths in the Dockerfiles resolve correctly.

Prepare the environment and allocate one node for the building process:

```bash
cd $SCRATCH/Magnet
mkdir -p $SCRATCH/ce-images

srun -A <ACCOUNT> --pty bash
```

Build the Usagi image:

```bash
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-3/comparison-mooncake/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the Magnet Scheduler image. The image contains `magnet-bin` and the `llm_kvcache_affinity.wasm` plugin at `/opt/magnet/`. The build context must be the **repo root** so the Dockerfile can access both `magnet/` and `evaluation/code/llm-kvcache-affinity/`:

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

Build the Guidellm 0.3.1 image:

```bash
podman build -t guidellm-0.3.1 \
  -f evaluation/dependencies/guidellm-0.3.1/docker/Dockerfile.guidellm .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/guidellm-v0.3.1.sqsh \
  podman://guidellm-0.3.1
```

Build the vLLM Router 0.1.12 image for round-robin and cache-aware routing.

```bash
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/vllm-router.sqsh \
  podman://vllm-router
```

Build the vLLM Router 0.1.17 image for KV-aware routing.

```bash
podman build -t vllm-router-0.1.17 \
  -f evaluation/dependencies/vllm-router-0.1.17/docker/Dockerfile .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/vllm-router-0.1.17.sqsh \
  podman://vllm-router-0.1.17
```

## Run

Submit the jobs from the `comparison-mooncake/` directory.

For the Magnet Scheduler with Hybrid Push-Pull + Precise routing:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet.sh
```

For vLLM Router with cache-aware policy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router.sh
```

For the cache-aware threshold variants (0.25 and 0.75):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router_0.25.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router_0.75.sh
```

For vLLM Router with round-robin policy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router-rr.sh
```

Submit the vLLM Router 0.1.17 job with the KV-aware policy.

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router_precise.sh
```

To submit all strategies at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
