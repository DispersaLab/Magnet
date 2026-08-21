# Artifact 3 (profiling) — Runtime Overhead Study

This artifact measures **Magnet's own** memory and CPU overhead, as reported in Section V of
the paper. It re-runs the two Artifact 3 comparison workloads with a profiling-instrumented
scheduler build, so the cost of scheduling can be separated from the cost of serving.

Server-side and client-side components are identical to the corresponding
[Artifact 3](../artifact-3/README.md) experiments — **only the scheduler build differs**. The
vLLM-Router baselines and the non-instrumented Magnet runs are not duplicated here; to compare
throughput and latency alongside a profiling run, merge the `results/<strategy>/` folders
under a common root before plotting (see each experiment's *Aggregating Results* section).

## Experiments Overview

### 1. [Comparison — Mooncake Tool&Agent Trace](comparison-mooncake/README.md)

Profiles Magnet on the agentic workload, alongside
[`artifact-3/comparison-mooncake`](../artifact-3/comparison-mooncake/README.md).

- **Workload**: Mooncake Tool&Agent trace (`processed_toolagent_trace.csv`), constant 50 req/s
- **Scheduler builds**: hotpath, wasm-profiling, memory-profiling, DHAT, Massif
- **Output**: heap-allocation profiles, CPU/WASM hotpath profiles

### 2. [Comparison — ChatAlpaca Trace](comparison-chatalpaca/README.md)

Profiles Magnet on the multi-turn conversational workload, alongside
[`artifact-3/comparison-chatalpaca`](../artifact-3/comparison-chatalpaca/README.md).

- **Workload**: ChatAlpaca multi-turn trace, Servegen m-mid arrival rates
- **Scheduler builds**: hotpath, wasm-profiling, memory-profiling, DHAT, Massif
- **Output**: heap-allocation profiles, CPU/WASM hotpath profiles

## Profiling Variants

| Variant | Tool | Build |
|---|---|---|
| CPU hotpath | [hotpath](https://github.com/pawurb/hotpath) | `--features hotpath` |
| WASM guest | wasmtime guest profiler | `--features wasm-profiling` |
| Memory (in-process) | Magnet's own counters | `--features memory-profiling` |
| Heap allocation | DHAT | `--no-default-features --features dhat-heap --profile release-dhat` |
| Heap over time | Valgrind Massif | the DHAT image, for its bundled Valgrind and debug symbols |

Each experiment's `SLURM.md` builds these variants automatically.

## Common Dependencies

| Dependency | Used by |
|---|---|
| [datasets/mooncake](../../datasets/mooncake/README.md) | Comparison (Mooncake) |
| [datasets/chatalpaca](../../datasets/chatalpaca/README.md) | Comparison (ChatAlpaca) |
| [datasets/servegen](../../datasets/servegen/README.md) | Comparison (ChatAlpaca) |
| [code/usagi](../../code/usagi/README.md) | All |
| [magnet/](../../../magnet/README.md) | All |
| [code/llm-kvcache-affinity](../../code/llm-kvcache-affinity/README.md) | All |
| [code/load-generator](../../code/load-generator/README.md) | Comparison (ChatAlpaca) |
| [dependencies/guidellm-0.3.1](../../dependencies/guidellm-0.3.1/README.md) | Comparison (Mooncake) |
