# Profiling

Magnet ships four opt-in profiling modes, selected via Cargo features at
build time. They are orthogonal and can be combined, except that the
allocator-based ones are **mutually exclusive** (each installs its own
`#[global_allocator]`; enabling conflicting combinations fails the build with
a `compile_error!`).

| Feature | What it measures | Extra runtime cost |
| --- | --- | --- |
| `hotpath` | CPU/latency: per-function timing, allocation, tokio and thread metrics via [hotpath] | hotpath instrumentation (incl. its counting allocator) |
| `wasm-profiling` | WASM plugin: wasmtime `GuestProfiler` CPU sampling + guest linear-memory usage (`ResourceLimiter`) | 1ms guest sampling + call hooks |
| `memory-profiling` | Memory: jemalloc as global allocator, HostData store counters, timestamped process heap timeline | jemalloc stats read every `MEMORY_PROFILE_SAMPLE_INTERVAL_MS` (default 200ms) by a dedicated task, not on the hot path |
| `dhat-heap` | Heap: full [dhat-rs] allocation profile (`dhat-heap.json`, viewable in the DHAT viewer) | dhat wraps every allocation |

Incompatible combinations: `memory-profiling` + `dhat-heap`, and
`memory-profiling` + `hotpath` (hotpath's allocation tracking installs its own
allocator). `hotpath` + `wasm-profiling` is a valid combination (full CPU
picture, host + guest).

```sh
cargo build --release --features hotpath           # CPU profiling (host)
cargo build --release --features wasm-profiling    # WASM plugin profiling
cargo build --release --features memory-profiling  # memory profiling
cargo build --profile release-dhat --no-default-features --features dhat-heap
```

## Environment variables

| Variable | Feature | Effect |
| --- | --- | --- |
| `HOTPATH_OUTPUT_PATH`, `HOTPATH_OUTPUT_FORMAT`, `HOTPATH_REPORT` | `hotpath` | Control the [hotpath] report (path, `json`/table, sections). |
| `WASM_PROFILE_OUTPUT_DIR` | `wasm-profiling` | Enables the wasmtime `GuestProfiler`; one `wasm-profile-slot-<i>.json` per pool slot is written to this directory at shutdown (view at <https://profiler.firefox.com/>). Unset = no guest sampling. |
| `MEMORY_PROFILE_OUTPUT_DIR` | `memory-profiling` | `hostdata-profiling.json` is written to this directory at shutdown. Unset = no dump. |
| `MEMORY_PROFILE_SAMPLE_INTERVAL_MS` | `memory-profiling` | Sampling period, in milliseconds, of the periodic heap-timeline task. Default 200. |

## Output files

### `hotpath`

- hotpath report (path from `HOTPATH_OUTPUT_PATH`) — per-function timing,
  allocation and tokio metrics, written by `#[hotpath::main]` at exit.

### `wasm-profiling`

- `wasm-profile-slot-<i>.json` — sampled CPU profile of the WASM plugin
  instance in pool slot `i`, written by `finalize_profiles()`/`Drop` of
  `WasmAffinityStrategy`.
- A "WASM pool memory after init" log line reports guest linear-memory usage
  (total and average per instance) after pool initialization.

### `memory-profiling`

- `hostdata-profiling.json` — written at shutdown by the Drop of a dedicated
  guard (`HostDataStatsDump`) owned by `WasmAffinityStrategy`. A background
  task (spawned by `spawn_memory_sampler` in `affinity/wasm/memory_profile.rs`) samples
  jemalloc's `stats.allocated` every `MEMORY_PROFILE_SAMPLE_INTERVAL_MS` and
  appends `(timestamp, bytes)` to an in-memory timeline — this is what lets
  the peak be placed in time (e.g. "the peak happened during pool
  initialization" vs. "at steady state under load"), instead of a single
  unlabelled number as in earlier versions of this feature. Fields:

| Field | Meaning |
| --- | --- |
| `current_bytes` | Live payload size of the shared HostData store: sum of `key.len() + value.len()` over all entries, across all instance ids, at shutdown. |
| `peak_bytes` | Highest value `current_bytes` ever reached. |
| `peak_allocated_bytes` | Peak **whole-process** heap reported by jemalloc (`stats.allocated`), taken from the sampled timeline below. The allocator is process-global: this includes actix/tokio/wasmtime allocations, not just the store. |
| `inserts` | Number of `store()` calls. |
| `deletes` | Number of keys removed — `delete()` counts 1, `clear()` counts one per key contained in the removed instance map. |
| `vm_hwm_bytes` | Best-effort peak resident set size (`VmHWM`) read from `/proc/self/status` at dump time. `null` if unavailable (e.g. non-Linux). Independent of jemalloc — this is the kernel's view of the whole process, useful as a cross-check across builds with different global allocators. |
| `sample_interval_ms` | The sampling period in effect (from `MEMORY_PROFILE_SAMPLE_INTERVAL_MS`). |
| `start_unix_ms` | Unix timestamp (ms) when the sampler started — lets `timeline[i].timestamp_ms` be converted to wall-clock time. |
| `timeline` | Array of `{"timestamp_ms": ..., "allocated_bytes": ...}`, one entry per sample, `timestamp_ms` relative to `start_unix_ms`. |

Use `scripts/plot_memory_profile.py` (in each `artifact-3-profiling/*/` experiment
directory) to print a summary (avg/peak allocated with its timestamp, `vm_hwm_bytes`,
insert/delete counts) and plot the heap timeline from a `hostdata-profiling.json`:

```sh
python3 scripts/plot_memory_profile.py results/magnet_memprof_lp_0.01/job_123/hostdata-profiling.json
```

### `dhat-heap`

- `dhat-heap.json` — written in the process working directory at exit; open
  with the DHAT viewer (`dh_view.html`).

[hotpath]: https://crates.io/crates/hotpath
[dhat-rs]: https://crates.io/crates/dhat
