# Experiments

This directory contains all experiments referenced in the paper, grouped by artifact.

## Artifacts

### Artifact 1 — [Batching Strategies for LLM Serving](artifact-1/README.md)

Evaluates continuous batching vs. static batching under synthetic and trace-driven workloads (Section II).


### Artifact 2 — [Routing Strategies](artifact-2/routing-strategies/README.md)

Compares different routing strategies on a multi-turn conversational workload (Section II).

### Artifact 3 — [Evaluation of Magnet](artifact-3/README.md)

End-to-end evaluation of Magnet across workloads, routing policies, and configuration sensitivity analyses (Section V).

## Reproducing Experiments

### Custom Setups

Each experiment directory contains a `README.md` with software and hardware requirements, dataset preparation steps, and step-by-step instructions to reproduce the experiment. The `scripts/` directory provides script templates that can be adapted to run the experiment on any compatible environment.

### CSCS Clariden.Alps

Each experiment directory contains a `SLURM.md` with the exact workflow used to run that experiment on CSCS Clariden.Alps. Start from the `README.md` of the experiment you want to reproduce, then follow the corresponding `SLURM.md`.

[`launch.sh`](launch.sh) provides a TUI (requires `dialog`) to submit any subset of experiments to SLURM in one shot:

```bash
./launch.sh
```

**Prerequisites before launching:**

- Docker images for each selected experiment must have been built (see `SLURM.md` of each experiment).
- Required datasets must be generated for each experiment (see `README.md` of each experiment for the exact paths expected).
