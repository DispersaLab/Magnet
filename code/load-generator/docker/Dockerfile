FROM rust:trixie

RUN apt-get update && apt-get install -y git

WORKDIR /workspace

COPY utils/load-generator/ ./load-generator/

WORKDIR /workspace/load-generator

RUN cargo install --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"