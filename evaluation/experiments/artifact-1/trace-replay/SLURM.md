# Trace Replay - SLURM Workflow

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
  -f evaluation/experiments/artifact-1/trace-replay/docker/Dockerfile.cuda12 .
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

## Run

Submit the jobs from the `trace-replay/` directory.

For continuous batching:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job.sh
```

For static batching under a specific configuration (e.g., timeout=125ms, max-tokens=131072):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_batch_t125_bs131072.sh
```

Available scripts follow the pattern `run_job_batch_t<timeout_ms>_bs<max_tokens>.sh`, with timeouts in {50, 125, 250, 500} ms and batch sizes in {65536, 131072, 262144}.

> **Note:** In the paper, we report results for the configuration with batch size **262144** and timeouts **125, 250, 500** ms.

To submit all batching configurations at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
