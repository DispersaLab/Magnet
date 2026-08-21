# Social Network Cache-Affinity

This artifact reproduces the social-network cache-affinity experiment: a
DeathStarBench microservice workload driven through the Magnet scheduler, where
the `post-storage-affinity` plugin routes timeline reads to the instance that
already caches the requested post. It is compared against a `round-robin`
baseline across a sweep of per-instance LRU cache sizes.

> **Docker (local), not SLURM:** unlike Artifacts 1 to 3, this experiment runs
> locally with Docker Compose, so there is no `SLURM.md`. The social-network
> `backend`, the `affinity` WASM plugin, and the `load-generator` live in this
> directory; the Magnet scheduler (`magnet-bin`) and the `round-robin` plugin are
> built from the canonical [magnet/](../../../../magnet/README.md) source.

## Software Requirements

- Docker and Docker Compose
- Magnet and the affinity / round-robin plugins (see [magnet/README.md](../../../../magnet/README.md); built automatically by the run scripts)
- `wrk2` (built from DeathStarBench by `deps/setup.sh`; used for the warm-up and the optional `wrk2` bench backend)
- Python 3 (`deps/setup.sh` creates a venv and installs `requirements.txt` into it: `aiohttp` for the seeding, `hdrhistogram` for the aggregation)
- `cargo` / `rustup` with the `wasm32-wasip2` target (a `rust-toolchain.toml` pins `nightly` + `wasm32-wasip2` in this directory)

## Hardware Requirements

- 1x machine (multi-core CPU, no GPU required) able to run the DeathStarBench social-network Docker stack alongside 4 backend instances and the Magnet scheduler
- Enough free disk for the social-network images and the MongoDB / Redis / Memcached volumes (the sweep removes them with `docker-compose down -v` once it finishes)

## Dependencies

- DeathStarBench (`socialNetwork`), cloned and built by `deps/setup.sh`
- The `socfb-Reed98` social graph (962 users), bundled with DeathStarBench under `datasets/social-graph/`

## Workflow - Setup

From this directory, clone DeathStarBench and build the Docker images, `wrk2`,
the `load-generator`, and the Python venv:

```bash
bash deps/setup.sh
```

## Workflow - Run

The benchmark first loads the `socfb-Reed98` social graph (962 users) and
populates each user with 20 posts. Every post carries 64 to 1024 chars of text,
up to 3 @mentions, up to 2 URLs, and 1 to 5 image attachments whose sizes are
sampled from `N(mu=1 MB, sigma=2 MB)` clamped to [1 KB, 8 MB]. Seeding runs at
1000 social-graph ops/s and 100 image uploads/s (seed `42`). The
`load-generator` then issues Zipfian (`s=0.9`) timeline reads at 16 req/s for
600 s.

The canonical reproduction is the sweep, which runs **both** the cache-affinity
and round-robin variants across all LRU sizes at the paper's settings (rate 16,
600 s, `load-generator` backend, which are the defaults):

```bash
./run_sweep.sh
```

The sweep starts the Docker stack and seeds the graph once, then restarts the stack
before each run so processes come back fresh while the seeded data stays, and tears
it down at the end. Results are appended to `logs/results-lg.csv`, each row tagged
with a `run_id`, and the latency histograms to `logs/hist/`. Pass `--repeats <n>` to
repeat the full sweep `n` times (default `1`):

```bash
./run_sweep.sh --repeats 5
```

To run a single variant at one LRU size instead of the full sweep:

```bash
# Cache-affinity (post-storage-affinity plugin)
./run_experiment.sh --cache 512

# Round-robin baseline
./run_experiment_no_cache.sh --cache 512
```

### Common options (`run_experiment.sh` / `run_experiment_no_cache.sh`)

| Option                 | Default        | Description                                          |
| ---------------------- | -------------- | ---------------------------------------------------- |
| `--rate`               | 16             | Target arrival rate (req/s)                          |
| `--dur`                | 600            | Benchmark duration (s)                               |
| `--threads`            | 16             | wrk2 thread count                                    |
| `--users`              | 962            | Number of social-graph users                         |
| `--zipf-s`             | 0.9            | Zipf skew parameter                                  |
| `--cache`              | 512            | Per-instance LRU capacity                            |
| `--scheduler`          | 127.0.0.1:8085 | Magnet scheduler address                             |
| `--no-seed`            |                | Skip social-graph init and post population           |
| `--no-docker`          |                | Skip `docker compose up` (stack already running)     |
| `--no-local-scheduler` |                | Skip starting the scheduler (use with `--scheduler`) |

The bench backend is selected with the `LOAD_GENERATOR_BACKEND` environment
variable (`load-generator` by default, or `wrk2`).

## Aggregating Results and Generating Plots

To generate the plots and view the data, run:

```bash
python3 aggregate_results.py logs
```

The argument is the results directory — the one holding `results-lg.csv` and `hist/` — and
defaults to `logs`. The summary CSV and the PDF figures are written alongside them.

Means are flow-weighted across runs with their sample standard deviation (ddof=1).
Percentiles are pooled: the `.hlog` histograms of a configuration are merged and the
quantiles read off the sum, since averaging per-run percentiles is not valid.

If you instead ran with `LOAD_GENERATOR_BACKEND=wrk2`, use
[plot_results.py](plot_results.py) on the wrk2 CSV:

```bash
python3 plot_results.py --csv logs/results.csv --out plots
```

### Running the Script

| Argument    | Default                            | Description                                                   |
| ----------- | ---------------------------------- | ------------------------------------------------------------- |
| `logs_dir`  | `logs`                             | Directory holding `results-lg.csv` and `hist/`                |
| `--out`     | `<logs_dir>/aggregate_results.csv` | Output summary CSV (PDF figures are written alongside)        |
| `--filter`  | *(none)*                           | Comma-separated experiment names, e.g. `affinity,round-robin` |

## Source

The backend, affinity plugin, load-generator, and orchestration scripts here are
copies of the canonical example at
[magnet/examples/social-network/](../../../../magnet/examples/social-network/),
which makes the experiment reproducible independently of the rest of the
evaluation tree.
