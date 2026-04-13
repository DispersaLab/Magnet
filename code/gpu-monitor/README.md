# gpu-monitor

A minimal C++ tool that polls GPU utilization and memory usage via NVML and streams the results as CSV to stdout. Supports both standard and MIG-partitioned GPUs.

## Requirements

- NVIDIA GPU with NVML support
- CUDA toolkit (for `libnvidia-ml`)
- C++17 compiler

## Building

```bash
g++ -O2 -std=c++17 -o gpu-monitor gpu_monitor.cpp -lnvidia-ml
```

## Usage

```text
gpu-monitor <GPU_ID>
```

- `GPU_ID`: 0-indexed GPU device ID (e.g. `0` for the first GPU)

### Example

```bash
gpu-monitor 0 > gpu_log.csv
```

## Output Format

CSV written to stdout with one row per sample:

```
time,GPU,mem,memTotal,memFree,memUsed,memReserved
1711234567000000000,42,18,95830,77123,17890,817
```

| Column | Unit | Description |
|--------|------|-------------|
| `time` | nanoseconds | Wall-clock timestamp (Unix epoch) |
| `GPU` | % | GPU compute utilization |
| `mem` | % | GPU memory bus utilization |
| `memTotal` | MiB | Total memory |
| `memFree` | MiB | Free memory |
| `memUsed` | MiB | Used memory |
| `memReserved` | MiB | Reserved memory (NVML v2; 0 on older drivers) |

**Sampling rate**: 1 Hz on standard GPUs (NVML fast path). On MIG devices, falls back to `nvidia-smi` at 1 ms polling.
