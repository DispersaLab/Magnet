#!/usr/bin/env python3
"""One folder per (rate, sessions) cell: push-only across timeouts vs HP&P over time."""

import argparse
import os
import statistics
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from plot_results import ARM_LABEL, COLORBLIND_COLORS, apply_publication_style  # noqa: E402
from plot_timeseries import load_run, series  # noqa: E402


def timeout_of(run_dir: str):
    for name in os.listdir(run_dir):
        if name.startswith("magnet-") and name.endswith(".yaml"):
            with open(os.path.join(run_dir, name)) as f:
                for line in f:
                    if line.startswith("push_batch_timeout_ms:"):
                        return int(line.split(":", 1)[1])
    return None


def stats(run: dict) -> dict:
    waits, svcs, lats = [], [], []
    for r in run["rows"]:
        if not r.get("exec_ts"):
            continue
        w = float(r["exec_ts"]) - float(r["submit_ts"])
        waits.append(w * 1000.0)
        if r.get("complete_ts"):
            svcs.append((float(r["complete_ts"]) - float(r["exec_ts"])) * 1000.0)
            lats.append((float(r["complete_ts"]) - float(r["submit_ts"])) * 1000.0)
    mean = statistics.mean
    return {"wait": mean(waits), "service": mean(svcs), "latency": mean(lats)}


def write_summary(runs: dict, out_path: str) -> None:
    header = (f"{'rate':>4} {'sessions':>8} {'strategy':<9} {'pt':>5} {'n':>4} "
              f"{'thr':>8} {'avg lat':>9} {'avg wait':>9} {'avg service':>12}")
    lines = [header, "-" * len(header)]
    for (rate, sessions, arm, timeout) in sorted(runs):
        run = runs[(rate, sessions, arm, timeout)]
        s = stats(run)
        lines.append(
            f"{rate:>4.0f} {sessions:>8} {ARM_LABEL.get(arm, arm):<9} {timeout:>5} "
            f"{len(run['rows']):>4} {run['summary'].get('throughput_rps', 0):>8.1f} "
            f"{s['latency']:>9.0f} {s['wait']:>9.0f} {s['service']:>12.1f}")
    lines.append("")
    lines.append("thr in req/s, latencies in ms; means over the requests of each run")
    with open(out_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"wrote {out_path}")


def style(arm: str, timeout, timeouts: list):
    if arm == "pullpush":
        return COLORBLIND_COLORS[3], ARM_LABEL["pullpush"]
    i = timeouts.index(timeout) if timeout in timeouts else 0
    return COLORBLIND_COLORS[i], f"{ARM_LABEL['pushonly']} (pt = {timeout} ms)"


def figure(entries: list, computed: list, out_path: str) -> None:
    timeouts = sorted({t for a, t, _ in entries if a == "pushonly"})

    fig, axes = plt.subplots(4, 1, figsize=(3.5, 5.4), sharex=True)
    axes[0].plot(computed[0]["t"], computed[0]["arrival"], color="#000000",
                 linestyle="--", linewidth=0.6, label="Arrival rate")
    for (arm, timeout, _), s in zip(entries, computed):
        color, label = style(arm, timeout, timeouts)
        axes[0].plot(s["t"], s["delivered"], color=color, label=label)
        axes[1].plot(s["t"], s["backlog"], color=color)
        axes[2].plot(s["t"], s["latency"], color=color)
        axes[3].plot(s["t"], s["wait"], color=color)

    axes[0].set_ylabel("Throughput (Req/s)")
    axes[1].set_ylabel("Backlog (req)")
    axes[2].set_ylabel("Mean Latency (ms)")
    axes[3].set_ylabel("Mean Wait (ms)")
    axes[3].set_xlabel("Time (s)")
    for ax in axes:
        ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.7)
        ax.set_ylim(bottom=0)

    handles, labels = axes[0].get_legend_handles_labels()
    ncol = 3 if len(handles) > 4 else len(handles)
    fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(0.5, 0.0),
               ncol=ncol, fontsize=7, frameon=False)
    fig.tight_layout(rect=[0, 0.07 if ncol == len(handles) else 0.11, 1, 1])
    fig.savefig(out_path, format="pdf", bbox_inches="tight", dpi=300)
    plt.close(fig)
    print(f"wrote {out_path}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Per-cell NHPP figures")
    parser.add_argument("--logs-dir", default="logs_sweep_nhpp")
    args = parser.parse_args(argv)

    apply_publication_style()

    runs = {}
    for entry in sorted(os.listdir(args.logs_dir)):
        run_dir = os.path.join(args.logs_dir, entry)
        if not os.path.isdir(run_dir) or not os.path.exists(os.path.join(run_dir, "summary.json")):
            continue
        run = load_run(run_dir)
        key = (run["summary"].get("rate_offered"), run["summary"].get("sessions"),
               run["arm"], timeout_of(run_dir))
        if key in runs:
            print(f"note: {entry} supersedes an earlier run of the same cell", file=sys.stderr)
        runs[key] = run

    cells = sorted({(r, s) for r, s, _, _ in runs})
    if not cells:
        print(f"no runs with a summary.json under {args.logs_dir}", file=sys.stderr)
        return 1

    for rate, sessions in cells:
        entries = [(arm, timeout, run) for (r, s, arm, timeout), run in runs.items()
                   if r == rate and s == sessions]
        entries.sort(key=lambda e: (e[0] != "pushonly", e[1] if e[1] is not None else 0))
        computed = [series(run) for _, _, run in entries]

        out_dir = os.path.join(args.logs_dir, f"r{rate:g}-s{sessions:g}")
        os.makedirs(out_dir, exist_ok=True)
        figure(entries, computed, os.path.join(out_dir, "timeseries.pdf"))

    write_summary(runs, os.path.join(args.logs_dir, "summary.txt"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
