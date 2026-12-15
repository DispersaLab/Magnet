# FaaSKeeper × Magnet — push-only vs push & pull

Measures FaaSKeeper's write path under the Magnet scheduler, comparing **push-only** against
**push & pull** for the `writer` and the `distributor` independently. Both arms of a function
use the same deployed Lambda, the same Magnet build and the same scheduler config; the only
difference is `MAGNET_PULL_ENABLED` on the target function.

## Layout

```text
scripts/         setup, deployment reset, run + sweep drivers, EC2 provisioning, plotting
config/          FK input config + Magnet config templates (one per function)
load-generator/  the load generator (Rust): seeding, injection, per-run analysis
affinity/        the session-FIFO WASM affinity plugin
deps/            faaskeeper, edited in place; faaskeeper-python vendored inside it
```

Runs land in `logs_<name>/` directories (one per run, plus `aggregate.csv`, `summary.txt`
and the PDFs), selected with `--logs-dir`.

Every script is run from this directory, not from `scripts/` — they resolve their own paths,
but the examples below assume that cwd.

## Prerequisites

`scripts/setup.sh` builds the rest. You provide:

- **AWS CLI v2**, configured (`aws configure`); everything targets **us-east-1**
- **Docker**, running — the Lambda deps are built in a container (a mac builds arm64 wheels, Lambda is x86_64)
- **Python 3.10+**
- **rustup** — nightly + `wasm32-wasip2`, for the affinity plugin and the load generator
- **ssh / scp / rsync** — Magnet is built and run on EC2

Node and Serverless are installed by `deps/faaskeeper/install.py` into the FaaSKeeper venv;
the scripts put it on `PATH` themselves, so it never needs activating.

## Always drive the load from inside the region

`run_experiment.sh` runs the load generator locally unless it is given `--loadgen-host`.
Locally is only good for a smoke test: a 64 KiB payload becomes ~85.6 KiB on the wire, so
120 req/s is already ~10 MB/s of upload, and the client-to-scheduler WAN hop lands inside
every latency sample. **For anything that produces a number, go through
`scripts/run_remote_loadgen.sh`**, which creates a generator instance in-region, hands it to
the driver and terminates it afterwards (`--keep` leaves it up).

## Running

```bash
# 0. once: venvs, serverless, wasm plugin, and the EC2 host that runs Magnet
bash scripts/setup.sh --with-ec2
# (setup.sh alone does everything except EC2; scripts/provision_ec2.sh --sync-only
#  re-syncs and rebuilds Magnet on an existing host)

# 1. once per session: clean + redeploy FaaSKeeper, purge queues, verify root
bash scripts/reset_deployment.sh

# 2. one arm, generator in-region
bash scripts/run_remote_loadgen.sh --function writer --pull false \
    --rate 1 --duration 30 --skip-reset \
    --ec2-host <ip> --ec2-key scripts/<key>.pem

# 3. reproduce the Writer sweep presented in the manuscript, generator in-region
bash scripts/run_remote_loadgen.sh --sweep-script run_sweep_constant.sh --repeats 10 --skip-reset \
    --ec2-host <ip> --ec2-key scripts/<key>.pem
```

`--sweep-script <name>` runs `scripts/<name>` as the driver. Plain `--sweep` is the older
spelling and always means `run_sweep.sh`.

### Experiment 1 — constant-rate saturation across batch sizes

`scripts/run_sweep_constant.sh`. A rate ladder at constant rate produces, per batch size, one
push-only saturation curve, against a single push & pull curve. Defaults: rates 70--140,
push-only at batch 16/32/64, push & pull fixed at 64, 64 sessions, 60 s per run, and
7 repeats. Results are saved in `logs_sweep_constant/`. The Writer sweep presented in the manuscript uses
10 runs per configuration. Use `--repeats 10` to reproduce that run count.

It resets the deployment once up front (`--skip-reset` skips even that) and then purges the
SQS queues after every run instead of redeploying. Each run addresses freshly named nodes and
updates the Lambda configuration, which retires its execution environments, so no run inherits
a warm container.

The script refuses a batch size the payload cannot carry: a batch travels as one HTTP body,
base64-encoded, and a Lambda Function URL caps the request payload at 6 MB, so
`N * (payload * 4/3 + 260) < 6 MB` — 68 at 64 KiB.

### Experiment 2 — sinusoidal load across sessions and push timeouts

`scripts/run_sweep_nhpp.sh`. Sinusoidal offered load with Poisson arrivals. Defaults: mean
rates 65/70/75, amplitude 0.8, period 60 s, 3 cycles; sessions 32/64/128 (also used as
`MAGNET_MAX_IN_FLIGHT`); push-only at batch 64 sweeping `push_batch_timeout` 10/100/1000 ms;
push & pull once per (rate, sessions) at batch 64; output in `logs_sweep_nhpp/`.

## Reading the results

```bash
source .venv/bin/activate
python3 scripts/aggregate_results.py --logs-dir logs_sweep_constant   # aggregate.csv
python3 scripts/plot_results.py --logx --logs-dir logs_sweep_constant # summary.txt + PDFs
python3 scripts/plot_timeseries.py <run-dir> [<run-dir> ...]          # timeseries.pdf
python3 scripts/plot_nhpp_cells.py --logs-dir logs_sweep_nhpp         # per-cell figures + summary.txt
```

`plot_results.py` writes, per function: `_throughput.pdf`, `_latency.pdf`, `_ecdf.pdf` and one
`_breakdown_r<rate>.pdf` per offered rate. Series are keyed by `(strategy, batch size)` and
drawn from the colour-blind palette. `--logx` applies to the ECDF, whose x-axis spans three
decades.

`plot_nhpp_cells.py` writes one folder per (rate, sessions) with a `timeseries.pdf`
overlaying the push timeouts against push & pull, plus a `summary.txt` of per-configuration
means (throughput, latency, wait, service).

A run directory is named:

```text
writer-pushonly-r75-b64-t10-s128-p65536-20260817-185647
        │        │    │   │    │    └── payload bytes
        │        │    │   │    └─────── sessions
        │        │    │   └──────────── push_batch_timeout_ms
        │        │    └──────────────── push_batch_size
        │        └───────────────────── rate (mean rate for the sine profile)
        └────────────────────────────── variant
```

`push_batch_size` and `push_batch_timeout_ms` are not in `summary.json`; the Python scripts
recover them from the rendered `magnet-*.yaml` inside the run directory.
