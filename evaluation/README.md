# Magnet Artifact

This directory contains the evaluation artifacts accompanying the paper. The core Magnet system is in [`magnet/`](../magnet/) at the repository root.

| Directory | Contents |
| --------- | -------- |
| [`experiments/`](experiments/) | One subdirectory per artifact, each with scripts and instructions to reproduce the experiments |
| [`code/`](code/) | Source code for evaluation components (Usagi, load generator, KV-cache router, vLLM Router proxy, GPU monitor) |
| [`datasets/`](datasets/) | Datasets and trace-generation utilities |
| [`dependencies/`](dependencies/) | Pinned third-party dependencies (Guidellm, vLLM Router) |

## Artifacts

### [Artifact 1 — Batching Strategies for LLM Serving](experiments/artifact-1/README.md)

Evaluates continuous batching vs. static batching under synthetic and trace-driven workloads (Section II). Contains three experiments:

- [Poisson Generation](experiments/artifact-1/poisson-generation/README.md) — Synthetic workload with time-varying arrival rates from a production trace
- [Trace Replay](experiments/artifact-1/trace-replay/README.md) — Faithful 1:1 replay of a portion of the Servegen trace
- [Scaling](experiments/artifact-1/scaling/README.md) — Batching strategy comparison across GPU counts

### [Artifact 2 — Routing Strategies](experiments/artifact-2/routing-strategies/README.md)

Compares different routing strategies on a multi-turn conversational workload (Section II).

### [Artifact 3 — Magnet Evaluation](experiments/artifact-3/README.md)

End-to-end evaluation of Magnet across workloads, routing policies, and configuration sensitivity analyses (Section V). Contains five experiments:

- [Comparison — ChatAlpaca](experiments/artifact-3/comparison-chatalpaca/README.md)
- [Comparison — Mooncake Tool&Agent](experiments/artifact-3/comparison-mooncake/README.md)
- [Ablation Study](experiments/artifact-3/ablation/README.md)
- [Lambda Sensitivity](experiments/artifact-3/lambda/README.md)
- [Scale-up Scenario](experiments/artifact-3/scale-up/README.md)

## Reproducing on CSCS Clariden.Alps

Each experiment directory contains a `SLURM.md` file with the exact workflow used to run that experiment on CSCS Clariden.Alps. Start from the `README.md` of the experiment you want to reproduce and then follow the workflow presented in the relative `SLURM.md` file.
