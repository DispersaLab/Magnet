# GuideLLM

GuideLLM v0.3.1 is used as the benchmarking tool across the experiments in this paper that require measuring LLM serving performance.

## Installation

**System dependencies** (Ubuntu/Debian):

```bash
apt-get update && apt-get install -y python3 python3-pip python3.12-venv python3-dev python3.12-dev

```

**Python environment**:

```bash
python3 -m venv /opt/venv
source /opt/venv/bin/activate
pip install --upgrade pip
```

**GuideLLM**:

```bash
pip install guidellm==0.3.1
pip install pandas
```

## Docker

A standalone reference Dockerfile for GuideLLM is provided in [docker/Dockerfile.guidellm](docker/Dockerfile.guidellm).
