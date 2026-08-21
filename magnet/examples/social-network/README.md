# Social Network

Cache-affinity demo on the DeathStarBench social-network workload, driven through magnet in
push-pull mode. The `post-storage-affinity` plugin routes timeline reads to the instance that
already caches the requested post; `round-robin` is the baseline.

The paper artifact version of this experiment lives in
[`evaluation/experiments/artifact-4/social-network/`](../../../evaluation/experiments/artifact-4/social-network/README.md),
which is self-contained and reproduces the published figures.

## Requirements

- Docker and Docker Compose
- `wrk2` (built by `deps/setup.sh`; used for the warm-up and the optional `wrk2` backend)
- Python 3 (`deps/setup.sh` creates a venv and installs `requirements.txt`)
- Rust nightly with the `wasm32-wasip2` target

## Setup

```bash
bash deps/setup.sh
```

This clones DeathStarBench, builds the Docker images, `wrk2`, and the load generator.

## Running

Sweep both variants across the LRU sizes:

```bash
./run_sweep.sh
```

A single variant at one LRU size:

```bash
./run_experiment.sh --cache 512            # cache-affinity
./run_experiment_no_cache.sh --cache 512   # round-robin baseline
```

| Option | Default | Description |
| --- | --- | --- |
| `--rate` | 16 | Target arrival rate (req/s) |
| `--dur` | 600 | Benchmark duration (s) |
| `--threads` | 16 | wrk2 thread count |
| `--users` | 962 | Number of social-graph users |
| `--zipf-s` | 0.9 | Zipf skew parameter |
| `--cache` | 512 | Per-instance LRU capacity |
| `--scheduler` | 127.0.0.1:8085 | Magnet scheduler address |
| `--no-seed` | | Skip social-graph init and post population |
| `--no-docker` | | Skip `docker compose up` (stack already running) |
| `--no-local-scheduler` | | Skip starting the scheduler (use with `--scheduler`) |

The bench backend is selected with `LOAD_GENERATOR_BACKEND` (`load-generator` by default, or
`wrk2`).

## Results and plots

```bash
python3 aggregate_results.py --csv logs/results-lg.csv
```

| Argument | Default | Description |
| --- | --- | --- |
| `--csv` | *(required)* | Path to `results-lg.csv` |
| `--out` | `logs/aggregate_results.csv` | Output CSV for the aggregated results |
| `--filter` | *(none)* | Comma-separated experiment names, e.g. `affinity,round-robin` |

For a `wrk2` run use [plot_results.py](plot_results.py) on the wrk2 CSV instead:

```bash
python3 plot_results.py --csv logs/results.csv --out plots
```

The load generator is documented in [load-generator/README.md](load-generator/README.md).
