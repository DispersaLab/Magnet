FROM rust:trixie

RUN apt-get update && apt-get install -y git

WORKDIR /workspace

COPY . ./kv-cache-router

WORKDIR /workspace/kv-cache-router

RUN cargo install --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"