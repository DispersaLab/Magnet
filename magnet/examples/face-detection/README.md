# Face Detection

Minimal push-pull demo: two face-detection backends behind magnet, driven by a Python load
generator. The backends pull work from the scheduler and return the detected faces.

## Requirements

- Rust nightly (see [`../../rust-toolchain.toml`](../../rust-toolchain.toml))
- Python 3 with `aiohttp` (`pip install -r requirements.txt`)
- `jq` and `base64`

## Running

```bash
./run_experiment.sh <input.png> <arrival_rate> <duration_sec>
```

For example, with the bundled image:

```bash
./run_experiment.sh input.png 5 30
```

The script builds `magnet-bin` and `face-detection-backend`, starts the scheduler on
`127.0.0.1:8080` and the two backends on `127.0.0.1:9000` and `127.0.0.1:9001`, waits for
them to become healthy, then runs the load generator against `/request`. Everything is
stopped and cleaned up on exit.

## Output

Annotated images are written to `experiment_outputs/`, and the scheduler log is printed at
the end of the run.
