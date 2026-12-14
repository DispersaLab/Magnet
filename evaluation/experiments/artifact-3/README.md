# Artifact 3 — Evaluation of Magnet and Comparison

This artifact contains the experiments presented in Section V of the paper, evaluating **Magnet** across different workloads, routing policies, and configuration sensitivity analyses.

## Experiments Overview

> **Runtime overhead profiling:** for a companion study measuring magnet's own memory/CPU
> overhead (DHAT heap profiling, Valgrind Massif, hotpath/wasmtime CPU profiling) on the
> Mooncake and ChatAlpaca workloads below, see
> [Artifact 3 — Runtime Overhead Profiling](../artifact-3-profiling/README.md).

### 1. [Comparison — ChatAlpaca Trace](comparison-chatalpaca/README.md)

Compares Magnet against vLLM Router on a multi-turn conversational workload (ChatAlpaca), with arrival rates derived from the Servegen m-mid trace.

- **Workload**: ChatAlpaca multi-turn trace, Servegen m-mid arrival rates
- **Configurations**: Magnet, vLLM Router routing policies
- **Output**: per-run TTFT, TPOT, end-to-end latency, throughput, KV cache hit rate

### 2. [Comparison — Mooncake Tool&Agent Trace](comparison-mooncake/README.md)

Compares Magnet against vLLM Router on an agentic workload (Mooncake Tool&Agent trace) under a constant request rate.

- **Workload**: Mooncake Tool&Agent trace (`processed_toolagent_trace.csv`), constant 50 req/s
- **Configurations**: Magnet, vLLM Router routing policies
- **Output**: per-run latency, throughput, KV cache efficiency

### 3. [Ablation Study](ablation/README.md)

Ablates Magnet's routing components to isolate the contribution of each design choice on the Mooncake Tool&Agent workload.

- **Workload**: Mooncake Tool&Agent trace, constant 50 req/s
- **Configurations**: Magnet variants with individual components enabled or disabled
- **Output**: per-run latency and throughput across ablated configurations

### 4. [Lambda (Load Penalty) Sensitivity](lambda/README.md)

Evaluates Magnet's sensitivity to the load-penalty hyperparameter on a multi-turn ChatAlpaca workload, holding all other parameters fixed.

- **Workload**: ChatAlpaca (20k conversations, 4 shards), constant 235 req/s
- **Configurations**: Magnet with load-penalty in {0.01, 0.10, 0.5, 1.0} (Table 5)
- **Optional**: λ = 0 via [a standalone Slurm launcher](lambda/scripts/run_job_magnet_lambda0.sh)
- **Output**: per-turn TTFT, TPOT, end-to-end latency, throughput

### 5. [Scale-up Scenario](scale-up/README.md)

Evaluates how scale-up and scale-down thresholds affect performance and the number of active servers under time-varying load.

- **Workload**: ChatAlpaca trace, Servegen m-mid arrival rates
- **Configurations**: Serverful (4 active servers), plus U100, U200, U400, D20, and D80 (1 to 4 active servers)
- **Output**: TTFT, end-to-end latency, throughput, cache-hit ratio, GPU utilization, and active-instance timelines

## Submitting the Magnet Runs

Each experiment is reproduced from its own README. To submit the Magnet jobs of all five
experiments at once on SLURM, without the vLLM-Router baselines:

```bash
./launch_magnet.sh
```

The baselines are submitted from each experiment's own `scripts/` directory, as described in
the corresponding `SLURM.md`.

## Common Dependencies

| Dependency                                                                  | Used by                                   |
|-----------------------------------------------------------------------------|-------------------------------------------|
| [datasets/chatalpaca](../../datasets/chatalpaca/README.md)                  | Comparison (ChatAlpaca), Lambda, Scale-up |
| [datasets/mooncake](../../datasets/mooncake/README.md)                      | Comparison (Mooncake), Ablation           |
| [datasets/servegen](../../datasets/servegen/README.md)                      | Comparison (ChatAlpaca), Scale-up         |
| [code/usagi](../../code/usagi/README.md)                                    | All                                       |
| [magnet/](../../../magnet/README.md)                      | All                                       |
| [code/llm-kvcache-affinity](../../code/llm-kvcache-affinity/README.md)      | All                                       |
| [code/least-loaded-tokens](../../code/least-loaded-tokens/)                 | Ablation                                  |
| [code/load-generator](../../code/load-generator/README.md)                  | Comparison (ChatAlpaca), Scale-up         |
| [code/kv-cache-router](../../code/kv-cache-router/README.md)                | All                                       |
| [dependencies/guidellm-0.3.1](../../dependencies/guidellm-0.3.1/README.md)  | Comparison (Mooncake), Ablation, Lambda   |
