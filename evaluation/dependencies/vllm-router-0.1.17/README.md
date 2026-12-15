# vLLM Router 0.1.17

Separate KV-aware baseline for vLLM 0.12.0.

Official repository: [https://github.com/vllm-project/router](https://github.com/vllm-project/router)

> **Note:** The [compatibility patch](patches/vllm-0.12-events.patch) adapts `src/kv_index/decode.rs` to deserialize vLLM 0.12.0's positional MessagePack KV events.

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

From the Magnet repository root, clone the router, checkout the pinned version, and apply the compatibility patch:

```bash
MAGNET_ROOT="$PWD"
git clone https://github.com/vllm-project/router/
cd router
git checkout v0.1.17
git apply --check "$MAGNET_ROOT/evaluation/dependencies/vllm-router-0.1.17/patches/vllm-0.12-events.patch"
git apply "$MAGNET_ROOT/evaluation/dependencies/vllm-router-0.1.17/patches/vllm-0.12-events.patch"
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

From the Magnet repository root, build the image using the provided Dockerfile, which applies the compatibility patch automatically:

```bash
docker build -t vllm-router-0.1.17 \
  -f evaluation/dependencies/vllm-router-0.1.17/docker/Dockerfile .
```

On Daint, use `podman` instead of `docker`.

---

## Further information

Refer to the [official repository](https://github.com/vllm-project/router) for configuration options, usage examples, and release notes.
