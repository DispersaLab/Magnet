# Lambda Sensitivity - SLURM Workflow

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
  -f evaluation/experiments/artifact-3/lambda/docker/Dockerfile.cuda12 .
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

## Run

Prepare the dataset following the [README.md](README.md) instructions before submitting.

Submit a separate 6-node job for each λ value from the `lambda/` directory:

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_lambda_0.01.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_lambda_0.10.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_lambda_0.5.sh
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_lambda_1.sh
```

To submit all four jobs:

```bash
bash scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
