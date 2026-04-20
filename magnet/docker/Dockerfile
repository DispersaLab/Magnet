FROM rust:trixie

RUN apt-get update && apt-get install -y git

WORKDIR /workspace

COPY . ./scheduler/

WORKDIR /workspace/scheduler

RUN cargo install --path .

ENV PATH="/usr/local/cargo/bin:${PATH}"