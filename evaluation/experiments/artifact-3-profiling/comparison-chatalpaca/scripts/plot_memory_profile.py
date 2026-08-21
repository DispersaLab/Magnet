#!/usr/bin/env python3
"""Summarize and plot the timeline(s) in hostdata-profiling.json file(s)
produced by magnet's memory-profiling feature (see magnet/docs/profiling.md).

Usage:
    # Single run: prints a summary and writes one timeline plot.
    python3 plot_memory_profile.py results/magnet_memprof_lp_0.01/job_123/hostdata-profiling.json
    python3 plot_memory_profile.py path/to/hostdata-profiling.json --output timeline.pdf

    # Aggregate mode: root_dir/job_xxxx/hostdata-profiling.json
    # Writes one timeline plot per run and prints a mean±std(ddof=1)
    # summary table across all runs found under root_dir.
    python3 plot_memory_profile.py results/magnet_memprof_lp_0.01/
"""
import argparse
import json
import os

import matplotlib.pyplot as plt
import pandas as pd

COLORBLIND_COLORS = [
    '#0072b2', '#d55e00', '#009e73', '#e69f00',
    '#cc79a7', '#56b4e9', '#f0e442', '#000000'
]


def apply_publication_style():
    plt.rcParams.update({
        'figure.figsize': (5.0, 2.9),
        'figure.dpi': 300,
        'font.size': 7,
        'axes.labelsize': 7,
        'axes.titlesize': 7,
        'axes.titlepad': 3,
        'axes.labelpad': 2,
        'xtick.labelsize': 6,
        'ytick.labelsize': 6,
        'lines.linewidth': 0.9,
        'axes.linewidth': 0.5,
        'xtick.direction': 'in',
        'ytick.direction': 'in',
        'legend.frameon': False,
    })


def mib(n_bytes):
    return n_bytes / 1_048_576.0


def compute_metrics(data):
    """Compute the scalar metrics summarized/aggregated for a single run."""
    timeline = data.get("timeline", [])
    init_offset_ms = data.get("pool_init_completed_offset_ms")
    metrics = {"samples": len(timeline)}

    if timeline:
        avg_allocated = sum(p["allocated_bytes"] for p in timeline) / len(timeline)
        peak_point = max(timeline, key=lambda p: p["allocated_bytes"])
        metrics["avg_allocated_mib"] = mib(avg_allocated)
        metrics["peak_allocated_mib"] = mib(peak_point["allocated_bytes"])
        metrics["peak_allocated_at_s"] = peak_point["timestamp_ms"] / 1000.0

        if init_offset_ms is not None:
            pre_init = [p for p in timeline if p["timestamp_ms"] < init_offset_ms]
            post_init = [p for p in timeline if p["timestamp_ms"] >= init_offset_ms]
            metrics["pool_init_offset_s"] = init_offset_ms / 1000.0
            metrics["pre_init_samples"] = len(pre_init)
            if post_init:
                avg_post = sum(p["allocated_bytes"] for p in post_init) / len(post_init)
                peak_post = max(post_init, key=lambda p: p["allocated_bytes"])
                metrics["avg_allocated_post_init_mib"] = mib(avg_post)
                metrics["peak_allocated_post_init_mib"] = mib(peak_post["allocated_bytes"])
                metrics["peak_allocated_post_init_at_s"] = peak_post["timestamp_ms"] / 1000.0

    metrics["peak_allocated_bytes_mib"] = mib(data.get("peak_allocated_bytes", 0))
    metrics["peak_bytes_mib"] = mib(data.get("peak_bytes", 0))
    metrics["current_bytes_mib"] = mib(data.get("current_bytes", 0))
    vm_hwm = data.get("vm_hwm_bytes")
    if vm_hwm is not None:
        metrics["vm_hwm_mib"] = mib(vm_hwm)
    metrics["inserts"] = data.get("inserts", 0)
    metrics["deletes"] = data.get("deletes", 0)
    metrics["sample_interval_ms"] = data.get("sample_interval_ms")
    return metrics


def print_summary(metrics, path):
    print(f"[{path}]")
    print(f"  samples:               {metrics['samples']}")
    if "avg_allocated_mib" in metrics:
        print(f"  avg allocated (total): {metrics['avg_allocated_mib']:.2f} MiB")
        print(
            f"  peak allocated (total):{metrics['peak_allocated_mib']:.2f} MiB "
            f"at t={metrics['peak_allocated_at_s']:.1f}s"
        )
        if "pool_init_offset_s" in metrics:
            print(
                f"  pool init completed:   t={metrics['pool_init_offset_s']:.1f}s "
                f"({metrics['pre_init_samples']} samples during init)"
            )
            if "avg_allocated_post_init_mib" in metrics:
                print(f"  avg allocated (post-init):  {metrics['avg_allocated_post_init_mib']:.2f} MiB")
                print(
                    f"  peak allocated (post-init): {metrics['peak_allocated_post_init_mib']:.2f} MiB "
                    f"at t={metrics['peak_allocated_post_init_at_s']:.1f}s"
                )
            else:
                print("  (no samples after pool init marker)")
    print(f"  peak_allocated_bytes:  {metrics['peak_allocated_bytes_mib']:.2f} MiB")
    print(f"  peak_bytes (store):   {metrics['peak_bytes_mib']:.2f} MiB")
    print(f"  current_bytes (store): {metrics['current_bytes_mib']:.2f} MiB")
    if "vm_hwm_mib" in metrics:
        print(f"  vm_hwm_bytes (kernel): {metrics['vm_hwm_mib']:.2f} MiB")
    print(f"  inserts / deletes:     {metrics['inserts']} / {metrics['deletes']}")
    print(f"  sample_interval_ms:    {metrics.get('sample_interval_ms', 'n/a')}")


def plot_timeline(data, out_path):
    timeline = data.get("timeline", [])
    if not timeline:
        print("  (no timeline samples, skipping plot)")
        return

    apply_publication_style()
    xs = [p["timestamp_ms"] / 1000.0 for p in timeline]
    ys = [mib(p["allocated_bytes"]) for p in timeline]

    fig, ax = plt.subplots()
    ax.plot(xs, ys, color=COLORBLIND_COLORS[0])
    init_offset_ms = data.get("pool_init_completed_offset_ms")
    if init_offset_ms is not None:
        ax.axvline(
            init_offset_ms / 1000.0,
            color=COLORBLIND_COLORS[1],
            linestyle="--",
            linewidth=0.8,
            label="pool init complete",
        )
        ax.legend()
    ax.set_xlabel("Time since start (s)")
    ax.set_ylabel("Allocated heap (MiB)")
    ax.set_title("magnet process heap over time (jemalloc)")
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)
    print(f"  timeline plot:         {out_path}")


def discover_runs(root_dir):
    """Yield (strategy, run_job, json_path) for each hostdata-profiling.json
    found in root_dir/job_xxxx/ (flat layout, single strategy named after
    root_dir's basename)."""
    strategy = os.path.basename(os.path.normpath(root_dir)) or root_dir
    for run_job in sorted(os.listdir(root_dir)):
        run_path = os.path.join(root_dir, run_job)
        if not os.path.isdir(run_path):
            continue
        json_path = os.path.join(run_path, "hostdata-profiling.json")
        if os.path.isfile(json_path):
            yield strategy, run_job, json_path


def print_aggregate_table(records):
    """Print mean±std(ddof=1) per strategy across the collected per-run metrics."""
    df = pd.DataFrame(records)
    numeric_cols = [
        c for c in df.columns
        if c not in ("Strategy", "Run", "sample_interval_ms")
        and pd.api.types.is_numeric_dtype(df[c])
    ]

    print(f"\n{'#'*80}\nMEMORY PROFILE SUMMARY (mean±std, ddof=1)\n{'#'*80}")
    n_runs = df.groupby("Strategy").size()
    for strategy, group in df.groupby("Strategy"):
        print(f"\n{strategy}  [n={n_runs[strategy]} run(s)]")
        for col in numeric_cols:
            vals = group[col].dropna()
            if vals.empty:
                continue
            mean = vals.mean()
            std = vals.std(ddof=1) if len(vals) > 1 else 0.0
            print(f"  {col:<32} {mean:.2f}±{std:.2f}")


def run_single(json_path, output=None):
    with open(json_path) as f:
        data = json.load(f)
    metrics = compute_metrics(data)
    print_summary(metrics, json_path)
    out_path = output or (os.path.splitext(json_path)[0] + "_timeline.pdf")
    plot_timeline(data, out_path)


def run_aggregate(root_dir):
    records = []
    for strategy, run_job, json_path in discover_runs(root_dir):
        with open(json_path) as f:
            data = json.load(f)
        metrics = compute_metrics(data)
        print_summary(metrics, json_path)
        out_path = os.path.splitext(json_path)[0] + "_timeline.pdf"
        plot_timeline(data, out_path)
        records.append({"Strategy": strategy, "Run": run_job, **metrics})

    if not records:
        print(
            f"No hostdata-profiling.json found under {root_dir} "
            "(expected job_xxxx/hostdata-profiling.json)."
        )
        return
    print_aggregate_table(records)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "path",
        help="Path to a single hostdata-profiling.json, or a root directory "
             "containing job_xxxx/hostdata-profiling.json (aggregate mode)",
    )
    parser.add_argument(
        "--output",
        help="Output path for the timeline plot (single-file mode only; "
             "default: <json_path>_timeline.pdf). Ignored in aggregate mode.",
    )
    args = parser.parse_args()

    if os.path.isdir(args.path):
        if args.output:
            print("Warning: --output is ignored in aggregate (directory) mode.")
        run_aggregate(args.path)
    else:
        run_single(args.path, args.output)


if __name__ == "__main__":
    main()
