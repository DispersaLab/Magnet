# Artifact 1 — Batching Strategies for LLM Serving

This artifact contains the experiments presented in Section II of the paper, evaluating **continuous batching** vs **static batching** strategies for LLM serving under different workloads and deployment scales.

## Experiments Overview

### 1. [Poisson Generation](poisson-generation/README.md)

Evaluates continuous and static batching under synthetic Poisson-distributed workloads derived from a real-world trace (Servegen m-mid). The load generator (Guidellm) replays 60-second windows with varying arrival rates, modeling a 24-hour demand cycle.

- **Load generator**: Guidellm v0.5.2
- **Workload**: Poisson arrivals, window-based trace replay
- **Configurations**: Continuous Batching (`vllm-async`), Static Batching (`vllm-sync-batch`)
- **Output**: per-window latency (TTFT, ITL, TPOT), throughput, queue/inference breakdown

### 2. [Trace Replay](trace-replay/README.md)

Evaluates batching strategies by replaying a real Azure LLM Inference trace, preserving the original inter-arrival timing and request sizes. Focuses on batch-level dynamics (batch duration, idle time, intra-batch imbalance) in addition to standard latency metrics.

- **Load generator**: `load-generator` (Rust, trace-faithful replay)
- **Workload**: Azure LLM Inference Trace (18:00–22:00 window)
- **Configurations**: Continuous Batching (`vllm-async`), Static Batching (`vllm-sync-batch`)
- **Output**: throughput, latency/TTFT/TPOT, batch metrics timeline, GPU utilization

### 3. [Scaling](scaling/README.md)

Evaluates how continuous and static batching scale with the number of GPUs. Continuous batching uses multiple independent serving instances behind a load balancer; static batching uses multiple single multi-GPU instance via the `--parallelism` flag.

- **Load generator**: Guidellm v0.5.2
- **Workload**: Poisson arrivals (Servegen m-mid trace)
- **Configurations**: CB (1–N GPUs), SB (1–N GPUs)
- **Output**: per-window latency and throughput across GPU counts, scaling efficiency

## Common Dependencies

| Dependency | Used by |
| ---------- | ------- |
| [datasets/servegen-m-mid](../../datasets/servegen-m-mid/README.md) | Poisson Generation |
| [datasets/servegen](../../datasets/servegen/README.md) | Scaling |
| Azure LLM Inference Trace CSV | Trace Replay |
| [code/usagi](../../code/usagi/README.md) | All |
| [code/kv-cache-router](../../code/kv-cache-router/README.md) | Scaling |
| [code/load-generator](../../code/load-generator/README.md) | Trace Replay |
