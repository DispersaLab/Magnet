FROM rust:trixie

RUN apt-get update && apt-get install -y git protobuf-compiler libprotobuf-dev

RUN git clone https://github.com/vllm-project/router/ 

WORKDIR /router

RUN git checkout v0.1.12

RUN cargo install --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"