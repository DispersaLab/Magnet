# Artifact 3 — Evaluation of Magnet and Comparison

This artifact contains the experiments presented in Section V of the paper, evaluating **Magnet** across different workloads, routing policies, and configuration sensitivity analyses.

## Experiments Overview

### 1. [Comparison — ChatAlpaca Trace](comparison-chatalpaca/README.md)

Compares Magnet against the vLLM Router on a multi-turn conversational workload (ChatAlpaca), with arrival rates derived from the Servegen m-mid trace.

- **Workload**: ChatAlpaca multi-turn trace, Servegen m-mid arrival rates
- **Configurations**: Magnet (KV-cache aware), vLLM Router (round-robin, least-load, prefix-hash)
- **Output**: per-window TTFT, TPOT, end-to-end latency, throughput, KV cache hit rate

### 2. [Comparison — Mooncake Tool&Agent Trace](comparison-mooncake/README.md)

Compares Magnet against the vLLM Router on an agentic workload (Mooncake Tool&Agent trace) under a constant request rate.

- **Workload**: Mooncake Tool&Agent trace (`processed_toolagent_trace.csv`), constant 50 req/s
- **Configurations**: Magnet, vLLM Router routing policies
- **Output**: per-turn latency, throughput, KV cache efficiency

### 3. [Ablation Study](ablation/README.md)

Ablates Magnet's routing components to isolate the contribution of each design choice on the Mooncake Tool&Agent workload.

- **Workload**: Mooncake Tool&Agent trace, constant 50 req/s
- **Configurations**: Magnet variants with individual components enabled or disabled
- **Output**: per-turn latency and throughput across ablated configurations

### 4. [Lambda (Load Penalty) Sensitivity](lambda/README.md)

Evaluates Magnet's sensitivity to the load-penalty hyperparameter on a multi-turn ChatAlpaca workload, holding all other parameters fixed.

- **Workload**: ChatAlpaca (20k conversations, 4 shards), constant 300 req/s
- **Configurations**: Magnet with load-penalty in {0.01, 0.10, 0.5, 1.0}
- **Output**: per-turn TTFT, TPOT, end-to-end latency, throughput

### 5. [Scale-up Scenario](scale-up/README.md)

Evaluates Magnet with dynamic scaling (1 to 4 servers) against fixed single-server and fixed four-server deployments under time-varying load.

- **Workload**: ChatAlpaca trace, Servegen m-mid arrival rates
- **Configurations**: Magnet dynamic (1 to 4 servers), Fixed-1, Fixed-4
- **Output**: per-window latency and throughput across scaling events

## Common Dependencies

| Dependency                                                                  | Used by                                   |
|-----------------------------------------------------------------------------|-------------------------------------------|
| [datasets/chatalpaca](../../datasets/chatalpaca/README.md)                  | Comparison (ChatAlpaca), Lambda, Scale-up |
| [datasets/mooncake](../../datasets/mooncake/README.md)                      | Comparison (Mooncake), Ablation           |
| [datasets/servegen](../../datasets/servegen/README.md)                      | Comparison (ChatAlpaca), Scale-up         |
| [code/usagi](../../code/usagi/README.md)                                    | All                                       |
| [code/scheduler](../../code/scheduler/README.md)                            | All                                       |
| [code/load-generator](../../code/load-generator/README.md)                  | Comparison (ChatAlpaca), Scale-up         |
| [code/kv-cache-router](../../code/kv-cache-router/README.md)                | All                                       |
| [dependencies/guidellm-0.3.1](../../dependencies/guidellm-0.3.1/README.md)  | Comparison (Mooncake), Ablation, Lambda   |
