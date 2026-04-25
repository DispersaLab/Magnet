# Scaling - SLURM Workflow

Instructions to reproduce the experiment on CSCS Clariden.Alps.

## Prepare the Experiment

The repository must be cloned under `$SCRATCH`. All images must be built from the **repo root** (`$SCRATCH/Magnet`) so that the `COPY` paths in the Dockerfiles resolve correctly.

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
  -f evaluation/experiments/artifact-1/scaling/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the Guidellm image:

```bash
podman build -t guidellm -f evaluation/dependencies/guidellm/docker/Dockerfile.guidellm .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/guidellm.sqsh \
  podman://guidellm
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

## Run

Submit the jobs from the `scaling/` directory:

```bash
# Continuous batching — 1, 2, and 4 instances
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_cb_1.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_cb_2.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_cb_4.sh

# Static batching — 1, 2, and 4 GPUs
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_sb_1.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_sb_2.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_data_parallel_sb_4.sh
```

To submit all jobs at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
