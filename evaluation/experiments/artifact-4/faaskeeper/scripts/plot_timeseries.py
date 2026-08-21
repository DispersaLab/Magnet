#!/usr/bin/env python3
"""Plot one run's arrival rate, delivered throughput, backlog and wait over time."""

import argparse
import csv
import json
import os
import statistics
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from plot_results import ARM_LABEL, COLORBLIND_COLORS, apply_publication_style  # noqa: E402

# Same colours the two batch-64 series get in the constant-sweep figures.
ARM_STYLE = {"pushonly": {"color": COLORBLIND_COLORS[2], "label": ARM_LABEL["pushonly"]},
             "pullpush": {"color": COLORBLIND_COLORS[3], "label": ARM_LABEL["pullpush"]}}

BIN_S = 1.0


def load_run(run_dir: str) -> dict:
    csv_path = os.path.join(run_dir, "requests.csv")
    with open(csv_path) as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise ValueError(f"{csv_path} has no rows")

    summary = {}
    try:
        with open(os.path.join(run_dir, "summary.json")) as f:
            summary = json.load(f)
    except (OSError, ValueError):
        pass

    return {
        "name": os.path.basename(run_dir.rstrip("/")),
        "arm": rows[0]["pull_mode"],
        "rows": rows,
        "t0": min(float(r["due_ts"]) for r in rows),
        "summary": summary,
    }


def series(run: dict) -> dict:
    rows, t0 = run["rows"], run["t0"]

    def stamps(field):
        return sorted(float(r[field]) - t0 for r in rows if r.get(field) not in (None, ""))

    arrival = stamps("due_ts")
    submit = stamps("submit_ts")
    execd = stamps("exec_ts")
    done = stamps("complete_ts")

    span = max(arrival + done) if (arrival or done) else 0.0
    nbins = int(span / BIN_S) + 1

    def rate(values):
        counts = [0] * nbins
        for v in values:
            j = int(v / BIN_S)
            if 0 <= j < nbins:
                counts[j] += 1
        return [c / BIN_S for c in counts]

    # Requests without an exec_ts have no event to cancel their submit.
    served = [r for r in rows if r.get("exec_ts")]
    events = sorted([(float(r["submit_ts"]) - t0, 1) for r in served]
                    + [(float(r["exec_ts"]) - t0, -1) for r in served])
    backlog = [0] * nbins
    depth = 0
    k = 0
    for j in range(nbins):
        edge = (j + 1) * BIN_S
        while k < len(events) and events[k][0] < edge:
            depth += events[k][1]
            k += 1
        backlog[j] = depth

    # All binned by submit_ts, so wait + service = latency within a bin.
    waits = [[] for _ in range(nbins)]
    services = [[] for _ in range(nbins)]
    latencies = [[] for _ in range(nbins)]
    for r in served:
        j = int((float(r["submit_ts"]) - t0) / BIN_S)
        if not 0 <= j < nbins:
            continue
        waits[j].append((float(r["exec_ts"]) - float(r["submit_ts"])) * 1000.0)
        if r.get("complete_ts"):
            services[j].append((float(r["complete_ts"]) - float(r["exec_ts"])) * 1000.0)
            latencies[j].append((float(r["complete_ts"]) - float(r["submit_ts"])) * 1000.0)

    def means(bins):
        return [statistics.mean(b) if b else float("nan") for b in bins]

    return {
        "t": [(j + 0.5) * BIN_S for j in range(nbins)],
        "arrival": rate(arrival),
        "delivered": rate(done),
        "backlog": backlog,
        "latency": means(latencies),
        "service": means(services),
        "wait": means(waits),
        "dispatch_span": max(arrival) - min(arrival) if len(arrival) > 1 else 0.0,
        "arrivals": len(arrival),
        "window": span,
        "completions": len(done),
    }


def figure(runs: list, computed: list, out_path: str) -> None:
    fig, axes = plt.subplots(4, 1, figsize=(3.5, 5.4), sharex=True)

    axes[0].plot(computed[0]["t"], computed[0]["arrival"], color="#000000",
                 linestyle="--", linewidth=0.6, label="Arrival rate")
    for run, s in zip(runs, computed):
        style = ARM_STYLE.get(run["arm"], {"color": "#444444", "label": run["arm"]})
        axes[0].plot(s["t"], s["delivered"], color=style["color"], label=style["label"])
        axes[1].plot(s["t"], s["latency"], color=style["color"], label=style["label"])
        axes[2].plot(s["t"], s["wait"], color=style["color"], label=style["label"])
        axes[3].plot(s["t"], s["service"], color=style["color"], label=style["label"])

    axes[0].set_ylabel("Throughput (Req/s)")
    axes[1].set_ylabel("Mean Latency (ms)")
    axes[2].set_ylabel("Mean Wait (ms)")
    axes[3].set_ylabel("Mean Service Time (ms)")
    axes[3].set_xlabel("Time (s)")
    for ax in axes:
        ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.7)
        ax.set_ylim(bottom=0)

    handles, labels = axes[0].get_legend_handles_labels()
    seen, uniq = set(), []
    for h, l in zip(handles, labels):
        if l not in seen:
            seen.add(l)
            uniq.append((h, l))
    fig.legend([h for h, _ in uniq], [l for _, l in uniq], loc="lower center",
               bbox_to_anchor=(0.5, 0.0), ncol=len(uniq), fontsize=7, frameon=False)
    fig.tight_layout(rect=[0, 0.07, 1, 1])
    fig.savefig(out_path, format="pdf", bbox_inches="tight", dpi=300)
    plt.close(fig)
    print(f"wrote {out_path}")


def report(runs: list, computed: list) -> None:
    header = (f"{'run':<44} {'arm':<9} {'profile':<9} {'arrival':>9} {'delivered':>10} "
              f"{'backlog end':>12} {'backlog max':>12}")
    print(header)
    print("-" * len(header))
    for run, s in zip(runs, computed):
        arrival = s["arrivals"] / s["dispatch_span"] if s["dispatch_span"] > 0 else 0.0
        delivered = s["completions"] / s["window"] if s["window"] > 0 else 0.0
        profile = run["summary"].get("profile", "constant")
        print(f"{run['name'][:43]:<44} {run['arm']:<9} {profile:<9} "
              f"{arrival:>9.1f} {delivered:>10.1f} "
              f"{s['backlog'][-1]:>12d} {max(s['backlog']):>12d}")
    print()
    print("arrival is averaged over the dispatch window, delivered over the whole run including "
          "the drain tail; backlog is requests accepted by Magnet but not yet executing")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Plot a run's behaviour over time")
    parser.add_argument("run_dirs", nargs="+")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)

    apply_publication_style()
    runs = [load_run(d) for d in args.run_dirs]
    computed = [series(r) for r in runs]
    report(runs, computed)

    out = args.out or os.path.join(args.run_dirs[0].rstrip("/"), "timeseries.pdf")
    figure(runs, computed, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
