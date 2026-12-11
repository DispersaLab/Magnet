#!/usr/bin/env python3
"""Plot joint SLO attainment and request-level ECDFs for ChatAlpaca and Tool&Agent."""
import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np
import pandas as pd

ALPHA = (0.125, 0.25, 0.5, 1, 2, 4, 8)
PERCENTILES = (10, 25, 50, 75, 90, 95, 99)
METRICS = ("TTFT", "TPOT", "Latency")
STRATEGIES = {
    "Magnet": ("#0072b2", "Magnet", "magnet_lp_0.01"),
    "CA": ("#d55e00", "vLLM Router CA", "vllm_router_cache_aware"),
    "KVA": ("#009e73", "vLLM Router KVA", "vllm_router_precise"),
    "RR": ("#e69f00", "vLLM Router RR", "vllm_router_rr"),
    "SA": ("#cc79a7", "vLLM Router SA", "vllm_router_consistent_hash"),
}
COLUMNS = ["ttft_ms", "tpot_ms", "latency_ms", "output_tokens"]
GUIDELLM_COLUMNS = {"time_to_first_token_ms": "ttft_ms", "time_per_output_token_ms": "tpot_ms"}


def load_chatalpaca(run):
    records = pd.read_csv(run / "requests.csv", usecols=[*COLUMNS, "error"], keep_default_na=False)
    summary = pd.read_csv(run / "summary.csv")
    if len(summary) != 1:
        raise ValueError(f"{run}: expected a single summary row")
    summary = summary.iloc[0]
    successful = records.loc[records["error"].eq(""), COLUMNS]
    if len(records) != summary["n_total"] or len(successful) != summary["n_success"]:
        raise ValueError(f"{run}: requests.csv and summary.csv disagree")
    return successful, int(summary["n_total"])


def load_mooncake(run):
    with (run / "window_0.json").open() as report:
        (benchmark,) = json.load(report)["benchmarks"]
    counts = benchmark["run_stats"]["requests_made"]
    rows = benchmark["requests"]["successful"]
    if len(rows) != counts["successful"] or sum(counts[k] for k in (
        "successful", "errored", "incomplete"
    )) != counts["total"]:
        raise ValueError(f"{run}: GuideLLM report has inconsistent request counts")
    successful = pd.DataFrame.from_records(
        rows, columns=[*GUIDELLM_COLUMNS, "output_tokens", "start_time", "end_time"]
    ).rename(columns=GUIDELLM_COLUMNS)
    start = pd.to_numeric(successful["start_time"], errors="coerce")
    end = pd.to_numeric(successful["end_time"], errors="coerce")
    successful["latency_ms"] = (end - start.where(start.gt(0))) * 1000
    return successful[COLUMNS], counts["total"]


def measure(requests, total, args):
    ttft, tpot, latency, tokens = requests[COLUMNS].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float).T
    ttft_ok = (tokens >= 1) & np.isfinite(ttft) & (ttft >= 0)
    tpot_ok = (tokens >= 2) & np.isfinite(tpot) & (tpot >= 0)
    latency_ok = np.isfinite(latency) & (latency >= 0)
    eligible = ttft_ok & tpot_ok
    scores = np.maximum(ttft[eligible] / args.ttft_ms, tpot[eligible] / args.tpot_ms)
    hits = np.searchsorted(np.sort(scores), args.alpha, side="right")
    return 100 * hits / total, (ttft[ttft_ok], tpot[tpot_ok], latency[latency_ok])


def summarize(root, loader, args):
    curves = {}
    pooled_by_strategy = {}
    percentile_rows = []
    for strategy, (_, *folder_names) in STRATEGIES.items():
        folders = [root / name for name in folder_names if (root / name).is_dir()]
        if not folders:
            continue
        if len(folders) != 1:
            raise ValueError(f"{root}: multiple folders for {strategy}")
        rates, weights = [], []
        samples = [[] for _ in METRICS]
        for run in sorted(path for path in folders[0].glob("job_*") if path.is_dir()):
            requests, total = loader(run)
            if total <= 0:
                raise ValueError(f"{run}: no benchmark requests")
            rate, valid_samples = measure(requests, total, args)
            rates.append(rate)
            weights.append(total)
            for pool, values in zip(samples, valid_samples):
                pool.append(values)
        if not rates:
            raise ValueError(f"{folders[0]}: no runs")
        mean = np.average(rates, axis=0, weights=weights)
        sd = np.std(rates, axis=0, ddof=1) if len(rates) > 1 else np.zeros_like(mean)
        curves[strategy] = (mean, sd)
        pooled_by_strategy[strategy] = tuple(np.concatenate(pool) for pool in samples)
        for metric, pooled in zip(METRICS, pooled_by_strategy[strategy]):
            values = np.percentile(pooled, PERCENTILES) if pooled.size else np.full(len(PERCENTILES), np.nan)
            percentile_rows.append((strategy, metric, pooled.size, *values))
    if not curves:
        raise ValueError(f"{root}: no recognized strategies")
    return curves, percentile_rows, pooled_by_strategy


def print_summary(workload, curves, scales):
    print(f"\n{workload} — SLO attainment (mean ± sample SD, %)")
    print(f"{'SLO scale':>9}" + "".join(f"{strategy:>16}" for strategy in curves))
    for i in reversed(range(len(scales))):
        values = [f"{mean[i]:.2f} ± {sd[i]:.2f}" for mean, sd in curves.values()]
        print(f"{scales[i]:>9g}" + "".join(f"{value:>16}" for value in values))


def print_percentiles(workload, rows):
    columns = ["Strategy", "Metric", "N", *(f"p{q}" for q in PERCENTILES)]
    print(f"\n{workload} — Pooled per-request percentiles (ms)")
    print(pd.DataFrame(rows, columns=columns).to_string(index=False, float_format=lambda x: f"{x:.2f}", na_rep="N/A"))


def plot(workloads, args):
    plt.rcParams.update({
        "font.size": 6, "axes.labelsize": 6, "axes.titlesize": 6, "axes.titlepad": 3,
        "axes.labelpad": 2, "xtick.labelsize": 4.5, "ytick.labelsize": 5,
        "xtick.major.pad": 2, "ytick.major.pad": 2, "legend.fontsize": 7,
        "xtick.direction": "in", "ytick.direction": "in",
    })
    panel_height, row_gap = 0.7032, 0.265  # Ablation ECDF dimensions in inches
    column_gap = 0.10
    bottom, top = 0.40, 0.19
    nrows = 1 + len(METRICS)
    height = bottom + nrows * panel_height + (nrows - 1) * row_gap + top
    fig, axes = plt.subplots(nrows, 2, figsize=(3.5, height), sharex="row", sharey="row")
    fig.subplots_adjust(left=0.095, right=0.917, bottom=bottom / height,
                        top=1 - top / height, wspace=column_gap, hspace=row_gap / panel_height)
    target_style = {"color": "#b95862", "lw": 0.55, "ls": "--"}
    for ax in axes.flat:
        for spine in ax.spines.values():
            spine.set_linewidth(0.65)

    for ax, (title, curves, _) in zip(axes[0], workloads):
        ax.set_xscale("log", base=2)
        ax.set_xticks(args.alpha, labels=[f"{a:g}" for a in args.alpha])
        ax.xaxis.set_inverted(True)
        ax.set(title=title, ylim=(0, 103), yticks=[0, 25, 50, 75, 100])
        ax.set_axisbelow(True)
        ax.minorticks_off()
        ax.grid(axis="y", ls="--", lw=0.5, alpha=0.7)
        ax.axhline(90, **target_style)
        for strategy, (mean, sd) in curves.items():
            color = STRATEGIES[strategy][0]
            ax.fill_between(args.alpha, np.maximum(0, mean - sd), np.minimum(100, mean + sd),
                            color=color, alpha=0.14, linewidth=0)
            ax.plot(args.alpha, mean, color=color, lw=1.0)

    ecdf_layout = (("TTFT (ms)", 1, 10), ("TPOT (ms)", 1, 10), ("Latency (s)", 1000, 0.1))
    for metric_idx, (row, (xlabel, divisor, linthresh)) in enumerate(zip(axes[1:], ecdf_layout)):
        for ax, (_, _, samples) in zip(row, workloads):
            for strategy, pool in samples.items():
                x = np.sort(pool[metric_idx] / divisor)
                if x.size:
                    ax.plot(x, np.arange(1, x.size + 1) / x.size, color=STRATEGIES[strategy][0], lw=1.0)
            ax.grid(axis="y", ls="--", lw=0.5, alpha=0.7)
        row[0].set_xscale("symlog", linthresh=linthresh, linscale=0.25)
        row[0].set(xlim=(0, None), ylim=(0, 1), yticks=[0, 0.5, 1], ylabel="CDF")
        row[0].xaxis.set_major_formatter("{x:g}")
        row[0].set_xlabel(xlabel, x=1 + column_gap / 2)

    axes[0, 0].set_ylabel("SLO attainment (%)")
    axes[0, 0].set_xlabel("SLO scale", x=1 + column_gap / 2)
    labels = [strategy for strategy in STRATEGIES if any(strategy in curves for _, curves, _ in workloads)]
    handles = [Line2D([0], [0], color=STRATEGIES[strategy][0], lw=1.5) for strategy in labels]
    labels.append("90%")
    handles.append(Line2D([0], [0], **target_style))
    fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(0.5, 0.025 / height),
               ncol=len(labels), columnspacing=0.8, frameon=False,
               handlelength=1.15, handletextpad=0.4, borderaxespad=0)
    fig.savefig(f"{args.output}.pdf")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chatalpaca", type=Path, help="ChatAlpaca results directory")
    parser.add_argument("mooncake", type=Path, help="Mooncake results directory")
    parser.add_argument("--ttft-ms", type=float, default=250, help="Base TTFT threshold in ms")
    parser.add_argument("--tpot-ms", type=float, default=100, help="Base TPOT threshold in ms")
    parser.add_argument("--alpha", type=float, nargs="+", default=ALPHA, help="SLO scale factors")
    parser.add_argument("--output", default="slo_attainment", help="Output filename prefix")
    args = parser.parse_args()
    args.alpha = np.unique(args.alpha)
    if not all(np.isfinite(x) and x > 0 for x in (args.ttft_ms, args.tpot_ms, *args.alpha)):
        parser.error("base thresholds and alpha values must be finite and positive")

    chatalpaca, chatalpaca_percentiles, chatalpaca_samples = summarize(args.chatalpaca, load_chatalpaca, args)
    mooncake, mooncake_percentiles, mooncake_samples = summarize(args.mooncake, load_mooncake, args)
    print_summary("ChatAlpaca", chatalpaca, args.alpha)
    print_summary("Tool&Agent", mooncake, args.alpha)
    print_percentiles("ChatAlpaca", chatalpaca_percentiles)
    print_percentiles("Tool&Agent", mooncake_percentiles)
    plot((("(a) ChatAlpaca", chatalpaca, chatalpaca_samples),
          ("(b) Tool&Agent", mooncake, mooncake_samples)), args)


if __name__ == "__main__":
    main()
