# Experiments

This directory contains all experiments referenced in the paper, grouped by artifact.

## Artifacts

### Artifact 1 — [Batching Strategies for LLM Serving](artifact-1/README.md)

Evaluates continuous batching vs. static batching under synthetic and trace-driven workloads (Section II).

#### 1. [Poisson Generation](artifact-1/poisson-generation/README.md)

Evaluates continuous and static batching under synthetic Poisson-distributed workloads derived from a real-world trace (Servegen m-mid). The load generator replays 300-second windows with varying arrival rates, modelling a 24-hour demand cycle.

#### 2. [Trace Replay](artifact-1/trace-replay/README.md)

Evaluates batching strategies by replaying 1:1 a portion of the Servegen trace, preserving the original inter-arrival timing and request sizes. Focuses on batch-level dynamics (batch duration, idle time, intra-batch imbalance) in addition to standard latency metrics.

#### 3. [Scaling](artifact-1/scaling/README.md)

Evaluates how continuous and static batching scale with the number of serving instances.

### Artifact 2 — Routing Strategies

#### 1. [Routing Strategies](artifact-2/routing-strategies/README.md)

Compares different routing strategies on a multi-turn conversational workload (Section II).

### Artifact 3 — [Evaluation of Magnet](artifact-3/README.md)

End-to-end evaluation of Magnet across workloads, routing policies, and configuration sensitivity analyses (Section V).

#### 1. [Comparison — ChatAlpaca Trace](artifact-3/comparison-chatalpaca/README.md)

Compares Magnet against vLLM Router routing policies on a multi-turn conversational workload (ChatAlpaca), with arrival rates derived from the Servegen m-mid trace.

#### 2. [Comparison — Mooncake Tool&Agent Trace](artifact-3/comparison-mooncake/README.md)

Compares Magnet against vLLM Router routing policies on an agentic workload (Mooncake Tool&Agent trace) under a constant request rate.

#### 3. [Ablation Study](artifact-3/ablation/README.md)

Ablates Magnet's components to isolate the contribution of each design choice on the Mooncake Tool&Agent workload.

#### 4. [Lambda (Load Penalty) Sensitivity](artifact-3/lambda/README.md)

Evaluates Magnet's sensitivity to the load-penalty hyperparameter (λ) on a multi-turn ChatAlpaca workload, holding all other parameters fixed.

#### 5. [Scale-up Scenario](artifact-3/scale-up/README.md)

Evaluates Magnet with dynamic scaling (1 to 4 serving instances) against fixed single-server and fixed four-server deployments under time-varying load.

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
