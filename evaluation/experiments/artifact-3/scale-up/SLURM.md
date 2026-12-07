# Scale-Up - SLURM Workflow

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
  -f evaluation/experiments/artifact-3/scale-up/docker/Dockerfile.cuda12 .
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

Submit the jobs from the `scale-up/` directory.

For the single-server baseline (1 server + scheduler + client, 3 nodes):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_single.sh
```

For the fixed 4-server configuration (4 servers + scheduler + client, 6 nodes):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet.sh
```

For the auto-scaling configuration (4 servers with scaling enabled + scheduler + client, 6 nodes):

```bash
sbatch --parsable -A a-g200 -p normal scripts/run_job_magnet_scaling_u200.sh
```

To submit all configurations at once:

```bash
scripts/launch_experiments.sh
```

## Analyse and Plot the Data

Please refer to the instructions provided in [README.md](README.md).
