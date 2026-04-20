# Magnet

[![Rust](https://github.com/DispersaLab/Magnet/actions/workflows/rust.yml/badge.svg)](https://github.com/DispersaLab/Magnet/actions/workflows/rust.yml)
[![codecov](https://codecov.io/gh/DispersaLab/Magnet/branch/main/graph/badge.svg)](https://codecov.io/gh/DispersaLab/Magnet)

Magnet is a scheduling framework for serverless workloads, written in Rust. It provides a **hybrid push-and-pull scheduling model** and a **pluggable routing abstraction** that can be specialised for different workloads and deployment scenarios.

## Repository Structure

| Directory | Contents |
| --------- | -------- |
| [`magnet/`](magnet/) | Magnet scheduler — build this to deploy Magnet |
| [`evaluation/`](evaluation/) | Paper artifacts: experiments, datasets, dependencies, and evaluation code |

## Building

```bash
cd magnet
cargo build --release
```

Requires a Rust nightly toolchain (edition 2024).

## Documentation

See [`magnet/README.md`](magnet/README.md) for the complete reference: CLI flags, dispatch modes, routing policies, API endpoints, and architecture overview.

## Paper Reproduction

See [`evaluation/README.md`](evaluation/README.md) for instructions to reproduce the experiments from the paper.
