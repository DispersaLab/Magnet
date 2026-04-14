# vLLM

vLLM v0.12.0 is used as the inference engine across all experiments in this paper.

## Installation

**System dependencies** (Ubuntu/Debian):

```bash
apt-get update && apt-get install -y --no-install-recommends \
  ccache git curl wget ca-certificates \
  gcc-12 g++-12 \
  libtcmalloc-minimal4 libnuma-dev \
  ffmpeg libsm6 libxext6 libgl1 \
  jq lsof \
  python3 python3-pip python3.12-venv python3-dev python3.12-dev

update-alternatives --install /usr/bin/gcc gcc /usr/bin/gcc-12 10 \
  --slave /usr/bin/g++ g++ /usr/bin/g++-12
```

**Python environment**:

```bash
python3 -m venv /opt/venv
source /opt/venv/bin/activate
pip install --upgrade pip
```

**vLLM and FlashInfer** (CUDA 12.8):

```bash
pip install vllm==0.12.0 --extra-index-url https://download.pytorch.org/whl/cu128
pip install flashinfer-jit-cache==0.5.3 --index-url https://flashinfer.ai/whl/cu128
```

## Docker

A reference example for building a container with vLLM for CUDA 12.8 is provided in [docker/Dockerfile.vllm](docker/Dockerfile.vllm).

Each experiment directory also includes a `Dockerfile.cuda12` that produces the exact image used during testing, which bundles both vLLM and Usagi together.
