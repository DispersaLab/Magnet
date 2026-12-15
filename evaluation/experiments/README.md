# Experiments

This directory contains all experiments referenced in the paper, grouped by artifact.

## Artifacts

### Artifact 1 — [Batching Strategies for LLM Serving](artifact-1/README.md)

Evaluates continuous batching vs. static batching under synthetic and trace-driven workloads (Section 2.2).


### Artifact 2 — [Routing Strategies](artifact-2/routing-strategies/README.md)

Compares different routing strategies on a multi-turn conversational workload (Section 2.3).

### Artifact 3 — [Evaluation of Magnet](artifact-3/README.md)

End-to-end evaluation of Magnet across workloads, routing policies, and configuration sensitivity analyses (Section 5).

### Artifact 3 (profiling) — [Runtime Overhead Study](artifact-3-profiling/README.md)

Profiles magnet's own memory and CPU overhead (DHAT heap profiling, Valgrind Massif, hotpath/wasmtime CPU profiling) on the same workloads as Artifact 3 (Section 5.4): [Mooncake Tool&Agent](artifact-3-profiling/comparison-mooncake/README.md), [ChatAlpaca](artifact-3-profiling/comparison-chatalpaca/README.md).

### Artifact 4A — [Social Network Cache-Affinity](artifact-4/social-network/README.md)

Cache-affinity routing on a DeathStarBench social-network microservice workload (Section 6.1).

### Artifact 4B — [FaaSKeeper Write Path](artifact-4/faaskeeper/README.md)

Push-only vs. push & pull scheduling on FaaSKeeper's writer and distributor, deployed as AWS Lambda functions behind Magnet (Section 6.2).

## Reproducing Experiments

### Custom Setups

Each experiment directory contains a `README.md` with software and hardware requirements, dataset preparation steps, and step-by-step instructions to reproduce the experiment. The `scripts/` directory provides script templates that can be adapted to run the experiment on any compatible environment.

### CSCS Clariden.Alps

Each experiment directory contains a `SLURM.md` with the exact workflow used to run that experiment on CSCS Clariden.Alps. Start from the `README.md` of the experiment you want to reproduce, then follow the corresponding `SLURM.md`.

> **Note:** the job scripts and [`launch.sh`](launch.sh) submit with the account used for the paper runs (`-A a-g200`). Replace it with your own allocation.

#### Configure Podman Storage

Before building any container image, create the Podman storage configuration file required by Alps:

```bash
mkdir -p ~/.config/containers
cat > ~/.config/containers/storage.conf << 'EOF'
[storage]
driver = "overlay"
runroot = "/dev/shm/$USER/runroot"
graphroot = "/dev/shm/$USER/root"

[storage.options.overlay]
mount_program = "/usr/bin/fuse-overlayfs-1.13"
EOF
```

> **Note:** If `$XDG_CONFIG_HOME` is set, place the file at `$XDG_CONFIG_HOME/containers/storage.conf` instead.  
> You can verify that Podman picks up the correct file with `podman info | grep -A 2 "store:"`.

#### Configure the Container Image Directory on Lustre

Container images are stored as SquashFS files (typically 1–20 GB each). To ensure good I/O performance across multi-node jobs, create a dedicated directory on `$SCRATCH` with the recommended Lustre stripe settings:

```bash
mkdir -p $SCRATCH/ce-images
lfs setstripe -E 4M -c 1 -E 64M -c 4 -E -1 -c -1 -S 4M $SCRATCH/ce-images
```

Container images built with Podman should be imported into this directory before the job allocation ends (see each `SLURM.md` for the exact `enroot import` command).

> **Note:** This only applies for Lustre filesystems. Is not required on VAST.

#### Prepare and Run Automatically the Experiments

[`launch.sh`](launch.sh) provides a TUI (requires `dialog`) to prepare and submit any subset of experiments to SLURM in one shot:

```bash
./launch.sh
```

> **Note:** To use a Slurm account other than the default, change `SBATCH_ACCOUNT` in [`slurm_account.env`](slurm_account.env).

**Prerequisites before launching:**

- Required container images **MUST** be generated for each experiment (see `SLURM.md`  of each experiment). The [`launch.sh`](launch.sh) script provides an option to build automatically all the required images.

- Required datasets **MUST** be manually generated for each experiment (see `README.md` of each experiment for the exact paths expected).
