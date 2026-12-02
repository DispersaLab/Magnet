# Ablation - SLURM Workflow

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
  -f evaluation/experiments/artifact-3/ablation/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the Magnet scheduler image. The image contains `magnet-bin`, the `llm_kvcache_affinity.wasm` plugin, and the `least_loaded_tokens.wasm` plugin at `/opt/magnet/`. The build context must be the **repo root** so the Dockerfile can access `magnet/`, `evaluation/code/llm-kvcache-affinity/`, and `evaluation/code/least-loaded-tokens/`:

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

## Run

Submit the jobs from the `ablation/` directory.

For the Hybrid Push-Pull + Least Loaded routing:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_hybrid_ll.sh
```

For the Hybrid Push-Pull + Precise routing:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_hybrid_precise.sh
```

For the Only Push + Least Loaded routing:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_only_push_ll.sh
```

For the Only Push + Precise routing:

```bash
source ../../slurm_account.env
sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal scripts/run_job_magnet_only_push_precise.sh
```

To submit all variants at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
