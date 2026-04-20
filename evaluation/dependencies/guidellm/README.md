# GuideLLM

GuideLLM v0.5.2 is used as the benchmarking tool for experiments with synthetic Poisson workloads (Artifact 1 — Poisson Generation, Scaling).

> **Note:** Two versions of GuideLLM are included in this artifact. v0.5.2 introduced breaking changes to the conversational CSV dataset format and is not compatible with experiments that use it. Use [GuideLLM v0.3.1](../guidellm-0.3.1/README.md) for experiments that rely on conversational CSV datasets (Artifact 3 — Mooncake, Ablation, Lambda).

## Installation

**System dependencies** (Ubuntu/Debian):

```bash
apt-get update && apt-get install -y python3 python3-pip python3.12-venv python3-dev python3.12-dev

```

**Python environment**:

```bash
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
```

**GuideLLM**:

```bash
pip install guidellm==0.5.2
```

## Docker

A standalone reference Dockerfile for GuideLLM is provided in [docker/Dockerfile.guidellm](docker/Dockerfile.guidellm).
