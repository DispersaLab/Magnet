# vllm-router

vLLM Router v0.1.12 is used for the Cache Aware, Round Robin, and Session Aware baselines.

Official repository: [https://github.com/vllm-project/router](https://github.com/vllm-project/router)

---

## Prerequisites

- [Rust](https://www.rust-lang.org/tools/install) (latest stable)
- `protobuf-compiler` and `libprotobuf-dev`
- `git`

---

## Installation

### Option 1 — Build from source

Install system dependencies:

```bash
apt-get update && apt-get install -y git protobuf-compiler libprotobuf-dev
```

Clone the repository and checkout the pinned version:

```bash
git clone https://github.com/vllm-project/router/
cd router
git checkout v0.1.12
```

Build and install:

```bash
cargo install --path .
```

The binary will be available at `~/.cargo/bin/vllm-router`. Make sure `~/.cargo/bin` is in your `PATH`:

```bash
export PATH="$HOME/.cargo/bin:$PATH"
```

---

### Option 2 — Docker

From this directory, build the image from the provided Dockerfile:

```bash
docker build -t vllm-router -f docker/Dockerfile .
```

---

## Further information

Refer to the [official repository](https://github.com/vllm-project/router) for configuration options, usage examples, and release notes.
