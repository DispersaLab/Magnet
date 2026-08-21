# load-generator

Open-loop load generator for the social-network benchmark.
Measures per-phase and total flow latency with coordinated-omission correction.

## Build

    cargo build --release -p load-generator

## Quick start

    ./target/release/load-generator \
      --scheduler-url http://127.0.0.1:8085 \
      --rate 500 \
      --duration 600 \
      --connections 250 \
      --warmup 60

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `--scheduler-url` | `http://127.0.0.1:8085` | Magnet scheduler endpoint |
| `--rate` | `100` | Target flows per second (open-loop) |
| `--duration` | `60` | Benchmark duration in seconds |
| `--connections` | `50` | Max concurrent flows (connection pool size) |
| `--users` | `962` | Zipf population size |
| `--zipf-s` | `0.9` | Zipf skew parameter |
| `--warmup` | `0` | Warmup seconds (requests sent but not measured) |
| `--timeline-size` | `10` | Posts fetched per timeline request |
| `--output` | — | Append CSV results to this file |
| `--experiment` | `unnamed` | Experiment label for CSV |

## Latency model

A **flow** = one timeline request + N get_post requests + M get_media requests.
Flow latency is measured as `completion_time − intended_start_time` (coordinated-omission
corrected): if the server falls behind, queued flows correctly report the accumulated wait.

Per-phase histograms (timeline / get_post / get_media) report actual per-request
processing time within a flow, independent of CO correction.
