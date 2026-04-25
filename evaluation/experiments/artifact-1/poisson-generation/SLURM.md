# Poisson Generation - SLURM Workflow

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
  -f evaluation/experiments/artifact-1/poisson-generation/docker/Dockerfile.cuda12 .
```

Then export the image to an Enroot squash file:

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Then do the same for the Guidellm image:

```bash
podman build -t guidellm -f evaluation/dependencies/guidellm/docker/Dockerfile.guidellm .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/guidellm.sqsh \
  podman://guidellm
```

## Run

Submit the two batch jobs from the `poisson-generation/` directory:

```bash
# Continuous batching
sbatch --parsable -A a-g200 -p normal scripts/run_job_realistic_cb.sh

# Static batching across different batch sizes
sbatch --parsable -A a-g200 -p normal scripts/run_job_realistic_sb.sh
```

To submit all jobs at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
