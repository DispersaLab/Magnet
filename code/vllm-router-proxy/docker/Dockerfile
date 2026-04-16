FROM rust:trixie

RUN apt-get update && apt-get install -y git

WORKDIR /

COPY . ./vllm-router-proxy

WORKDIR /vllm-router-proxy

RUN cargo install --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"