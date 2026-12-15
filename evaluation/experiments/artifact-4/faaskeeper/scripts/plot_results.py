#!/usr/bin/env python3
"""Plot the experiment results."""

import argparse
import csv
import glob
import json
import os
import statistics
import sys
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

COLORBLIND_COLORS = [
    '#0072b2',  # blue
    '#d55e00',  # vermillion
    '#009e73',  # bluish green
    '#e69f00',  # orange
    '#cc79a7',  # reddish purple
    '#56b4e9',  # sky blue
    '#f0e442',  # yellow
    '#000000',  # black
]

ARM_LABEL = {"pushonly": "Only Push", "pullpush": "HP&P"}
ARM_ORDER = ["pushonly", "pullpush"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
LINESTYLES = ["-", "--", "-.", ":"]


def apply_publication_style():
    """Configure matplotlib for academic papers (double column, single-column figures)"""
    plt.rcParams.update({
        'figure.figsize': (3.5, 2.9),
        'figure.dpi': 300,
        'font.size': 6,
        'axes.labelsize': 6,
        'axes.titlesize': 6,
        'axes.titlepad': 3,
        'axes.labelpad': 2,
        'xtick.labelsize': 5,
        'ytick.labelsize': 5,
        'xtick.major.pad': 2,
        'ytick.major.pad': 2,
        'legend.fontsize': 7,
        'legend.title_fontsize': 6,
        'lines.linewidth': 0.8,
        'lines.markersize': 2.5,
        'axes.linewidth': 0.5,
        'xtick.direction': 'in',
        'ytick.direction': 'in',
        'legend.frameon': False,
    })


def _load_json(path: str):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _push_batch_size(run_dir: str):
    """push_batch_size, read from the rendered Magnet config; summary.json does not carry it."""
    for name in sorted(glob.glob(os.path.join(run_dir, "magnet-*.yaml"))):
        try:
            with open(name) as f:
                for line in f:
                    if line.startswith("push_batch_size:"):
                        return int(line.split(":", 1)[1])
        except (OSError, ValueError):
            return None
    return None


def series_of(run: dict) -> tuple:
    return (run["arm"], run["batch"])


def series_order(runs: list, function: str) -> list:
    keys = {series_of(r) for r in runs if r["function"] == function}
    return sorted(keys, key=lambda k: (ARM_ORDER.index(k[0]) if k[0] in ARM_ORDER else 9,
                                       k[1] if k[1] is not None else 0))


def series_style(key: tuple, order: list) -> dict:
    """Colour by the series' position in the palette, as the other artifacts do."""
    arm, batch = key
    i = order.index(key) if key in order else 0
    label = ARM_LABEL.get(arm, arm)
    if batch is not None and sum(1 for a, _ in order if a == arm) > 1:
        label = f"{label} (bs = {batch})"
    return {
        "color": COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)],
        "marker": MARKERS[i % len(MARKERS)],
        "linestyle": LINESTYLES[i % len(LINESTYLES)],
        "label": label,
    }


def load_runs(logs_dir: str, include_failed: bool) -> list:
    runs = []
    for entry in sorted(os.listdir(logs_dir)):
        run_dir = os.path.join(logs_dir, entry)
        summary = _load_json(os.path.join(run_dir, "summary.json"))
        if summary is None:
            continue

        analysis = _load_json(os.path.join(run_dir, "analysis.json")) or {}
        concurrency = _load_json(os.path.join(run_dir, "concurrency.json")) or {}
        if not include_failed:
            verdicts = (analysis.get("fifo_verdict"), concurrency.get("concurrency_verdict"))
            if any(v not in (None, "PASS") for v in verdicts):
                continue

        csv_path = os.path.join(run_dir, "requests.csv")
        if not os.path.isfile(csv_path):
            continue
        # exec_ts is stamped on entry to the Lambda: wait is Magnet's queue plus the network,
        # service is the whole time in the backend plus the response's way back.
        latencies, waits, works = [], [], []
        with open(csv_path, newline="") as f:
            for r in csv.DictReader(f):
                if r["status"] != "success":
                    continue
                latencies.append((float(r["complete_ts"]) - float(r["submit_ts"])) * 1000.0)
                if r.get("exec_ts"):
                    waits.append((float(r["exec_ts"]) - float(r["submit_ts"])) * 1000.0)
                    works.append((float(r["complete_ts"]) - float(r["exec_ts"])) * 1000.0)
        if not latencies:
            continue

        runs.append({
            "run_dir": entry,
            "function": summary.get("function"),
            "arm": summary.get("pull_mode"),
            "batch": _push_batch_size(run_dir),
            "profile": summary.get("profile", "constant"),
            "rate": float(summary.get("rate_offered")),
            "throughput": float(summary.get("throughput_rps")),
            "success": int(summary.get("requests_success") or 0),
            "completed": int(summary.get("requests_completed") or 0),
            "violations": len(analysis.get("violations", [])),
            "latencies": latencies,
            "waits": waits,
            "works": works,
        })
    return runs


def warn_mixed_profiles(runs: list) -> None:
    counts = defaultdict(int)
    for r in runs:
        counts[r.get("profile", "constant")] += 1
    if len(counts) > 1:
        detail = ", ".join(f"{n} {p}" for p, n in sorted(counts.items()))
        print(f"WARNING: mixing runs with different load profiles ({detail}). Aggregate "
              f"statistics pool experiments that are not comparable.", file=sys.stderr)


def cells(runs: list, function: str) -> dict:
    grouped = defaultdict(list)
    for r in runs:
        if r["function"] == function:
            grouped[(r["rate"], series_of(r))].append(r)
    return grouped


def pooled(cell: list, q: float) -> float:
    """Quantile over the concatenated samples of every repeat."""
    return float(np.percentile([x for r in cell for x in r["latencies"]], q))


def mean_of(cell: list, key: str) -> tuple:
    """Mean across repeats and the spread between them."""
    per_run = [statistics.mean(r[key]) for r in cell if r[key]]
    if not per_run:
        return float("nan"), 0.0
    spread = statistics.stdev(per_run) if len(per_run) > 1 else 0.0
    return statistics.mean(per_run), spread


def mean_latency(cell: list) -> tuple:
    return mean_of(cell, "latencies")


def fmt(m: float, sd, dec: int) -> str:
    return f"{m:.{dec}f}±{sd:.{dec}f}" if sd is not None else f"{m:.{dec}f}"


def summary_table(runs: list, out_path: str = None) -> None:
    lines = [
        "",
        f"{'function':<12} {'rate':>5} {'strategy':<10} {'batch':>6} {'n':>2} {'thr':>11} "
        f"{'avg':>15} {'p50':>7} {'p95':>7} {'p99':>7} {'wait':>14} {'service':>12} "
        f"{'fifo violations':>16} {'success/tot':>13}",
        "─" * 156,
    ]
    grouped = defaultdict(list)
    for r in runs:
        grouped[(r["function"], r["rate"], r["arm"], r["batch"] or 0)].append(r)
    for key in sorted(grouped):
        fn, rate, arm, batch = key
        cell = grouped[key]
        thr = [r["throughput"] for r in cell]
        avg, sd = mean_latency(cell)
        wait, wait_sd = mean_of(cell, "waits")
        work, work_sd = mean_of(cell, "works")
        ok = sum(r["success"] for r in cell)
        tot = sum(r["completed"] for r in cell)
        thr_s = fmt(statistics.mean(thr),
                    statistics.stdev(thr) if len(thr) > 1 else None, 1)
        avg_s = fmt(avg, sd if len(cell) > 1 else None, 1)
        wait_s = fmt(wait, wait_sd if len(cell) > 1 else None, 1)
        work_s = fmt(work, work_sd if len(cell) > 1 else None, 1)
        lines.append(
            f"{fn:<12} {rate:>5g} {arm:<10} {batch:>6} {len(cell):>2} {thr_s:>11} {avg_s:>15} "
            f"{pooled(cell, 50):>7.0f} {pooled(cell, 95):>7.0f} {pooled(cell, 99):>7.0f} "
            f"{wait_s:>14} {work_s:>12} "
            f"{sum(r['violations'] for r in cell):>16} {f'{ok}/{tot}':>13}")
    lines += [
        "",
        "thr in req/s, latencies in ms; ± is the sample standard deviation across "
        "repeats (ddof=1)",
        "percentiles are pooled over the repeats of each configuration, not averaged",
        "wait = exec_ts - submit_ts (queued before the backend took it); "
        "service = complete_ts - exec_ts",
        "service also carries the response's way back, so it is not pure execution time",
    ]

    text = "\n".join(lines)
    print(text)
    if out_path:
        with open(out_path, "w") as f:
            f.write(text + "\n")
        print(f"wrote {out_path}")


def _bar_figure(runs, function, out_path, title, ylabel, value, err=None, floor=False,
                height=None):
    """One single-column bar chart per rate, one bar group per series."""
    grouped = cells(runs, function)
    rates = sorted({rate for rate, _ in grouped})
    order = series_order(runs, function)
    if not rates or not order:
        return

    fig, ax = plt.subplots(figsize=(plt.rcParams['figure.figsize'][0], height)
                           if height else None)
    width = 0.8 / len(order)
    xs = np.arange(len(rates))

    for i, key in enumerate(order):
        style = series_style(key, order)
        pos = xs - 0.4 + width * (i + 0.5)
        ys = [value(grouped.get((rate, key))) for rate in rates]
        es = [err(grouped.get((rate, key))) for rate in rates] if err else None
        ax.bar(pos, ys, width, yerr=es, capsize=1.5, color=style["color"],
               error_kw={"lw": 0.8})

    ax.set_xticks(xs)
    ax.set_xticklabels([f"{r:g}" for r in rates])
    ax.set_title(title)
    ax.set_xlabel("Arrival Rate (Req/s)")
    ax.set_ylabel(ylabel)
    ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.7, axis="y")
    if floor:
        ax.set_ylim(bottom=0)

    styles = [series_style(k, order) for k in order]
    handles = [plt.Rectangle((0, 0), 1, 1, color=s["color"]) for s in styles]
    fig.legend(handles, [s["label"] for s in styles], loc="lower center",
               bbox_to_anchor=(0.5, 0.1), ncol=2, frameon=False)
    # Reserve the legend strip in inches: as a fraction it shrinks with the figure height.
    fig.tight_layout(rect=[0, 0.55 / fig.get_figheight(), 1, 1])
    fig.savefig(out_path, format="pdf", bbox_inches="tight", dpi=300)
    plt.close(fig)
    print(f"wrote {out_path}")


def figure_throughput(runs: list, function: str, out_path: str) -> None:
    _bar_figure(runs, function, out_path, "Throughput", "Req/s",
                lambda c: statistics.mean(r["throughput"] for r in c) if c else 0.0,
                height=2.0)


def figure_latency(runs: list, function: str, out_path: str) -> None:
    _bar_figure(runs, function, out_path, "Mean End-to-end Latency", "Time (ms)",
                lambda c: mean_latency(c)[0] if c else 0.0,
                err=lambda c: mean_latency(c)[1] if c else 0.0, floor=True)


def figure_breakdown(runs: list, function: str, out_dir: str) -> None:
    """Per offered rate, the mean latency of each series split into the wait before the backend
    took the request and the time it then spent there."""
    grouped = cells(runs, function)
    rates = sorted({rate for rate, _ in grouped})
    order = series_order(runs, function)
    if not rates or not order:
        return

    col_wait, col_svc = COLORBLIND_COLORS[3], COLORBLIND_COLORS[2]
    labels = [series_style(k, order)["label"].replace(" (bs", "\n(bs") for k in order]
    xs = np.arange(len(order))

    for rate in rates:
        waits = [mean_of(grouped.get((rate, k)) or [], "waits")[0] for k in order]
        works = [mean_of(grouped.get((rate, k)) or [], "works")[0] for k in order]
        waits = [0.0 if w != w else w for w in waits]
        works = [0.0 if w != w else w for w in works]

        fig, ax = plt.subplots(figsize=(3.5, 1.6))
        ax.barh(xs, waits, height=0.6, color=col_wait, alpha=0.9)
        # wait + service telescopes to the end-to-end latency, so the bar's end is the total
        # and the spread belongs there rather than on either segment.
        sds = [mean_latency(grouped.get((rate, k)) or [])[1] for k in order]
        sds = [0.0 if e != e else e for e in sds]
        bars = ax.barh(xs, works, height=0.6, left=waits, color=col_svc, alpha=0.9,
                       xerr=sds, capsize=1.5, error_kw={"lw": 0.8})
        totals = [w + v for w, v in zip(waits, works)]
        ax.bar_label(bars, labels=[f"{t:.0f}" if t >= 100 else f"{t:.1f}" if t >= 10
                                   else f"{t:.2f}" for t in totals],
                     padding=3.5, fontsize=5.5)
        # The labels sit past the error bars and their width is fixed in points, so the right
        # limit has to be solved for: measure what was drawn, shrink, repeat until it settles.
        rightmost = max(t + e for t, e in zip(totals, sds))
        ax.set_xlim(right=rightmost * 1.25)
        for _ in range(3):
            fig.canvas.draw()
            edge = max(t.get_window_extent().x1 for t in ax.texts)
            ax.set_xlim(right=ax.transData.inverted().transform((edge, 0))[0] * 1.01)
        ax.set_xticks([t for t in ax.get_xticks() if 0 <= t <= rightmost])
        ax.set_title(f"Latency Breakdown — {rate:g} Req/s")
        ax.set_xlabel("Time (ms)")
        ax.set_yticks(xs)
        ax.set_yticklabels(labels)
        ax.invert_yaxis()
        ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.5, axis="x")

        handles = [plt.Rectangle((0, 0), 1, 1, color=c, alpha=0.9) for c in (col_wait, col_svc)]
        fig.legend(handles, ["Wait Time", "Service Time"], loc="lower center",
                   bbox_to_anchor=(0.5, 0.085), ncol=2, frameon=False)
        fig.tight_layout(rect=[0, 0.28 / fig.get_figheight(), 1, 1])
        out_path = os.path.join(out_dir, f"{function}_breakdown_r{rate:g}.pdf")
        fig.savefig(out_path, format="pdf", bbox_inches="tight", dpi=300)
        plt.close(fig)
        print(f"wrote {out_path}")


def figure_ecdf(runs: list, function: str, out_path: str, logx: bool = False) -> None:
    """One panel per offered rate; per series, the ECDF of the latencies pooled over repeats."""
    grouped = cells(runs, function)
    order = series_order(runs, function)
    rates = sorted({rate for rate, _ in grouped})
    if not rates or not order:
        return

    ncol = 4
    nrow = -(-len(rates) // ncol)
    panel_width, panel_height = 1.37, 0.7032  # Ablation ECDF dimensions in inches
    left, right, bottom, top = 0.35, 0.11, 0.58, 0.20
    hgap, vgap = 0.075, 0.25
    width = left + ncol * panel_width + (ncol - 1) * hgap + right
    height = bottom + nrow * panel_height + (nrow - 1) * vgap + top
    fig, axes = plt.subplots(nrow, ncol, figsize=(width, height), sharey=True)
    fig.subplots_adjust(left=left / width, right=1 - right / width,
                        bottom=bottom / height, top=1 - top / height,
                        wspace=hgap / panel_width, hspace=vgap / panel_height)
    axes = np.atleast_1d(axes).ravel()

    for ax, rate in zip(axes, rates):
        for key in order:
            cell = grouped.get((rate, key))
            if not cell:
                continue
            style = series_style(key, order)
            data = np.sort([x / 1000.0 for r in cell for x in r["latencies"]])
            if data.size == 0:
                continue
            ax.plot(data, np.arange(1, data.size + 1) / data.size, color=style["color"],
                    linestyle=style["linestyle"], lw=0.8)
        ax.set_title(f"{rate:g} Req/s", fontsize=7, pad=2)
        ax.set_ylim(0, 1)
        ax.grid(True, linestyle="--", linewidth=0.5, alpha=0.7)
        if logx:
            ax.set_xscale("log")
    for ax in axes[len(rates):]:
        ax.set_visible(False)
    for i in range(0, len(rates), ncol):
        axes[i].set_ylabel("CDF")

    styles = [series_style(k, order) for k in order]
    fig.supxlabel("Time (s)", y=0.34 / height)
    handles = [plt.Line2D([0], [0], color=s["color"], linestyle=s["linestyle"], lw=1.5)
               for s in styles]
    fig.legend(handles, [s["label"] for s in styles], loc="lower center",
               bbox_to_anchor=(0.5, 0.07 / height), ncol=min(len(styles), 4), frameon=False)
    fig.savefig(out_path, format="pdf", bbox_inches="tight", dpi=300)
    plt.close(fig)
    print(f"wrote {out_path}")


def main(argv=None) -> int:
    exp_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(description="Plot the experiment results")
    parser.add_argument("--logs-dir", default=os.path.join(exp_dir, "logs"))
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--include-failed", action="store_true")
    parser.add_argument("--logx", action="store_true", help="log x-axis on the ECDF")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.logs_dir):
        args.logs_dir = os.path.join(exp_dir, args.logs_dir)
    if not os.path.isdir(args.logs_dir):
        print(f"no logs directory at {args.logs_dir}", file=sys.stderr)
        return 1

    runs = load_runs(args.logs_dir, args.include_failed)
    if not runs:
        print("no usable runs (all excluded by a failed check?) — try --include-failed",
              file=sys.stderr)
        return 1

    warn_mixed_profiles(runs)

    out_dir = args.out_dir or args.logs_dir
    os.makedirs(out_dir, exist_ok=True)
    summary_table(runs, os.path.join(out_dir, "summary.txt"))

    apply_publication_style()
    for function in sorted({r["function"] for r in runs}):
        figure_throughput(
            runs, function, os.path.join(out_dir, f"{function}_throughput.pdf"))
        figure_latency(
            runs, function, os.path.join(out_dir, f"{function}_latency.pdf"))
        figure_breakdown(runs, function, out_dir)
        figure_ecdf(runs, function, os.path.join(out_dir, f"{function}_ecdf.pdf"), args.logx)
    return 0


if __name__ == "__main__":
    sys.exit(main())
