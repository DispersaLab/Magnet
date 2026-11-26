FROM rust:trixie

RUN apt-get update && apt-get install -y git protobuf-compiler libprotobuf-dev

RUN git clone https://github.com/vllm-project/router/

WORKDIR /router

RUN git checkout v0.1.17

COPY evaluation/dependencies/vllm-router-0.1.17/patches/vllm-0.12-events.patch /tmp/vllm-0.12-events.patch
RUN git apply --check /tmp/vllm-0.12-events.patch && \
    git apply /tmp/vllm-0.12-events.patch

RUN cargo install --locked --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"
