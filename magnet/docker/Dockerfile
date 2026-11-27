FROM rust:trixie

RUN apt-get update && apt-get install -y git

# Pin the toolchain used to build Magnet and its WASM plugins.
ARG MAGNET_RUST_TOOLCHAIN=nightly-2026-07-23
RUN rustup toolchain install "${MAGNET_RUST_TOOLCHAIN}" --target wasm32-wasip2

WORKDIR /workspace

# Build context is the repo root (Magnet/).
# Preserve the directory structure so the WIT path in the plugin resolves correctly:
#   evaluation/code/llm-kvcache-affinity/src/lib.rs uses
#   ../../../magnet/src/wit/affinity-strategy.wit
# which is 3 levels up from the plugin crate root → /workspace/magnet/src/wit/

COPY magnet/ ./magnet/
COPY evaluation/code/llm-kvcache-affinity/ ./evaluation/code/llm-kvcache-affinity/
COPY evaluation/code/least-loaded-tokens/ ./evaluation/code/least-loaded-tokens/

# Build the magnet-bin scheduler binary
WORKDIR /workspace/magnet
RUN cargo +"${MAGNET_RUST_TOOLCHAIN}" install --locked --no-default-features --path . --bin magnet-bin

# Build the llm-kvcache-affinity WASM plugin
WORKDIR /workspace/evaluation/code/llm-kvcache-affinity
RUN cargo +"${MAGNET_RUST_TOOLCHAIN}" build --locked --release --target wasm32-wasip2

# Build the least-loaded-tokens WASM plugin (load-aware ablation variant)
WORKDIR /workspace/evaluation/code/least-loaded-tokens
RUN cargo +"${MAGNET_RUST_TOOLCHAIN}" build --locked --release --target wasm32-wasip2

RUN mkdir -p /opt/magnet && \
    cp /workspace/evaluation/code/llm-kvcache-affinity/target/wasm32-wasip2/release/llm_kvcache_affinity.wasm /opt/magnet/ && \
    cp /workspace/evaluation/code/least-loaded-tokens/target/wasm32-wasip2/release/least_loaded_tokens.wasm /opt/magnet/

ENV PATH="/usr/local/cargo/bin:${PATH}"
