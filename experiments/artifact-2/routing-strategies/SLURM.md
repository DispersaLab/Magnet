# Routing Strategies - SLURM Workflow

Instructions to reproduce the experiment on CSCS Clariden.Alps.

## Prepare the Experiment

The repository must be cloned under `$SCRATCH`. All images that copy local source code must be built from the **repo root** (`$SCRATCH/Magnet`) so that the `COPY` paths in the Dockerfiles resolve correctly.

```bash
cd $SCRATCH/Magnet
mkdir -p $SCRATCH/ce-images

srun -A <ACCOUNT> --pty bash
```

Build the Usagi image:

```bash
podman build -t usagi-ngc \
  -f experiments/artifact-2/routing-strategies/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the KV-Cache Router image:

```bash
podman build -t kv-cache-router \
  -f code/kv-cache-router/docker/Dockerfile \
  code/kv-cache-router/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/rust.sqsh \
  podman://kv-cache-router
```

Build the Load Generator image:

```bash
podman build -t load-generator \
  -f code/load-generator/docker/Dockerfile \
  code/load-generator/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/load-generator.sqsh \
  podman://load-generator
```

Build the vLLM Router image (clones from GitHub, no local source needed):

```bash
podman build -t vllm-router \
  -f dependencies/vllm-router/docker/Dockerfile .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/vllm-router.sqsh \
  podman://vllm-router
```

Build the vLLM Router Proxy image:

```bash
podman build -t vllm-router-proxy \
  -f code/vllm-router-proxy/docker/Dockerfile \
  code/vllm-router-proxy/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/proxy.sqsh \
  podman://vllm-router-proxy
```

## Prepare the Trace

Generate `trace_conversational.json` following the [Workflow - Trace Generation](README.md#workflow---trace-generation) section in the README, then place it in the `data/` directory:

```bash
mkdir -p experiments/artifact-2/routing-strategies/data
mv trace_conversational.json experiments/artifact-2/routing-strategies/data/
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

For the vLLM Router Consistent Hash routing strategy:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_kvcache_vllm_router_consistent_hash.sh
```

To submit all three strategies at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
