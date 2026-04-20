<p align="center">
  <img width="325" height="104" src=".github/banner.png">
</p>

<p align="center">
  <a href="https://github.com/DispersaLab/Magnet/actions/workflows/rust.yml">
    <img alt="Build" src="https://img.shields.io/github/actions/workflow/status/DispersaLab/Magnet/rust.yml?style=for-the-badge">
  </a>

  <a href="https://codecov.io/gh/DispersaLab/Magnet">
    <img alt="Codecov" src="https://img.shields.io/codecov/c/github/DispersaLab/Magnet?style=for-the-badge">
  </a>
</p>

# Magnet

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
