<p align="center">
  <img alt="Magnet" src=".github/banner.png">
</p>

<p align="center">
  <a href="https://github.com/DispersaLab/Magnet/actions/workflows/rust.yml">
    <img alt="Build" src="https://github.com/DispersaLab/Magnet/actions/workflows/rust.yml/badge.svg">
  </a>

  <a href="https://codecov.io/gh/DispersaLab/Magnet">
    <img alt="Codecov" src="https://codecov.io/gh/DispersaLab/Magnet/graph/badge.svg?token=BWCL3NTTBW"/>
  </a>
</p>

# Magnet

Magnet is a serverless scheduling framework written in Rust. It provides a **hybrid push-and-pull scheduling model** in which function instances pull work on demand. Moreover, it provides a **pluggable routing abstraction** that can be specialised for different workloads and deployment scenarios.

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

> **Note:** For paper reproduction, use the frozen branch [`paper-release`](https://github.com/DispersaLab/Magnet/tree/paper-release) and Rust `nightly-2026-07-23`.

## Citation

```bibtex
@unpublished{magnet,
  title  = {{Magnet}: Cache-Aware {Push\&Pull} Scheduling for Serverless Inference Services},
  author = {Besozzi, Valerio and Copik, Marcin and Chen, Tiancheng and Dazzi, Patrizio and Danelutto, Marco and Hoefler, Torsten},
  note   = {Manuscript}
}
```

## License

MIT — see [LICENSE](LICENSE).
