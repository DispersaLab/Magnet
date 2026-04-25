# Routing Strategies - SLURM Workflow

Instructions to reproduce the experiment on CSCS Clariden.Alps.

## Prepare the Experiment

The repository must be cloned under `$SCRATCH`. All images that copy local source code must be built from the **repo root** (`$SCRATCH/Magnet`) so that the `COPY` paths in the Dockerfiles resolve correctly.

> **Note:** As an alternative to the manual steps below, submit [`scripts/build_images.sh`](scripts/build_images.sh) to SLURM to build all required images automatically:
>
> ```bash
> sbatch -A a-g200 -p debug scripts/build_images.sh
> ```

Prepare the environment and allocate one node for the building process:

```bash
cd $SCRATCH/Magnet
mkdir -p $SCRATCH/ce-images

srun -A <ACCOUNT> --pty bash
```

Build the Usagi image:

```bash
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-2/routing-strategies/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the KV-Cache Router image:

```bash
podman build -t kv-cache-router \
  -f evaluation/code/kv-cache-router/docker/Dockerfile \
  evaluation/code/kv-cache-router/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/rust.sqsh \
  podman://kv-cache-router
```

Build the Load Generator image:

```bash
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/load-generator.sqsh \
  podman://load-generator
```

Build the vLLM Router image (clones from GitHub, no local source needed):

```bash
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/vllm-router.sqsh \
  podman://vllm-router
```

## Run

Submit the jobs from the `routing-strategies/` directory.

For the Serverless routing strategy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_serverless_multiturn.sh
```

For the Always Miss (baseline) routing strategy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_always_miss_multiturn.sh
```

For the vLLM Router Cache Aware routing strategy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router.sh
```

To submit all three strategies at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
