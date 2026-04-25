# Lambda Sensitivity - SLURM Workflow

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
  -f evaluation/experiments/artifact-3/lambda/docker/Dockerfile.cuda12 .
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/usagi-ngc.sqsh \
  podman://usagi-ngc
```

Build the Magnet Scheduler image:

```bash
podman build -t scheduler \
  -f magnet/docker/Dockerfile \
  magnet/
```

```bash
enroot import -x mount \
  -o $SCRATCH/ce-images/listener.sqsh \
  podman://scheduler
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

Prepare the dataset following the [README.md](README.md) instructions before submitting.

Submit the job from the `lambda/` directory. All four λ configurations run in parallel within a single SLURM job (24 nodes total):

```bash
sbatch --parsable -A a-g200 -p normal script/run_job_kvcache_listener.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
