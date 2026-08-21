FROM rust:trixie

RUN apt-get update && apt-get install -y git

# Install nightly toolchain with WASM target.
# magnet/rust-toolchain.toml specifies nightly + wasm32-wasip2.
# We install explicitly so cargo does not need network access at build time.
RUN rustup toolchain install nightly --target wasm32-wasip2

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
RUN cargo +nightly install --path . --bin magnet-bin

# Build the llm-kvcache-affinity WASM plugin
WORKDIR /workspace/evaluation/code/llm-kvcache-affinity
RUN cargo +nightly build --release --target wasm32-wasip2

# Build the least-loaded-tokens WASM plugin (load-aware ablation variant)
WORKDIR /workspace/evaluation/code/least-loaded-tokens
RUN cargo +nightly build --release --target wasm32-wasip2

RUN mkdir -p /opt/magnet && \
    cp /workspace/evaluation/code/llm-kvcache-affinity/target/wasm32-wasip2/release/llm_kvcache_affinity.wasm /opt/magnet/ && \
    cp /workspace/evaluation/code/least-loaded-tokens/target/wasm32-wasip2/release/least_loaded_tokens.wasm /opt/magnet/

ENV PATH="/usr/local/cargo/bin:${PATH}"
