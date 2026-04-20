# Code

This directory contains the source code for all components used in the experimental evaluation.

## Components

### `scheduler/` — Magnet

The core contribution of the paper. Magnet is a scheduling framework for serverless LLM inference built on two independent primitives: a **hybrid push-and-pull scheduling model** that maximises continuous resource utilisation, and a **pluggable cache-affinity routing abstraction** that enables fine-grained, state-aware request placement to maximise KV-cache reuse across multi-turn workloads.

### `usagi/`

An inference server wrapping [vLLM](https://github.com/vllm-project/vllm). Usagi extends vLLM with support for multiple batching strategies (continuous batching via `vllm-async`, synchronous batching via `vllm-sync-batch`) and exposes KV-cache events over a ZeroMQ endpoint so that Magnet can perform cache-affinity routing. It was used to simulate serverless function instances in our experimental setup.

### `load-generator/`

A trace-replay load generator written in Rust. It replays pre-recorded request traces against an inference endpoint, honouring the original inter-arrival times, and records per-request latency metrics (TTFT, TPOT, end-to-end latency).

### `kv-cache-router/`

A router used as a baseline in the routing-strategy comparison (Artifact 2). It simulates several KV-cache-aware routing strategies (e.g., cache-affinity, round-robin, random) to evaluate the impact of different routing policies in isolation.

### `vllm-router-proxy/`

A lightweight session-stickiness proxy used alongside the vLLM Router baseline. It maps each conversation session to a fixed backend instance so that consistent-hash routing experiments remain comparable to Magnet's multi-turn setup.

### `gpu-monitor/`

A small utility that samples GPU utilisation and memory usage at regular intervals and writes the results to a CSV file. Used to collect GPU metrics during experiments.
