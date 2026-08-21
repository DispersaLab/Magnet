#!/usr/bin/env python3
"""Plot benchmark results from the magnet social-network CSV.

Usage:
    python3 plot_results.py --csv logs/results.csv [--out plots/] [--aggregate last|mean]
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

LATENCY_COLS = [
    ("latency_p50_ms",  "p50"),
    ("latency_p99_ms",  "p99"),
    ("latency_p999_ms", "p99.9"),
]

COLORS = {
    "affinity":    "#2196F3",
    "round-robin": "#FF5722",
}

def color(exp):
    return COLORS.get(exp, "#9E9E9E")


def load(csv_path: str, aggregate: str, experiments: list[str] | None) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    numeric = [
        "target_rate", "duration_s", "users", "zipf_s", "cache_capacity",
        "requests_sent", "rps",
        "latency_mean_ms", "latency_p50_ms", "latency_p75_ms",
        "latency_p90_ms",  "latency_p99_ms", "latency_p999_ms", "latency_max_ms",
        "cache_hits", "cache_misses", "cache_total", "cache_hit_ratio_pct",
        "req_ok", "req_failed", "load_imbalance_ratio",
    ]
    for col in numeric:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if experiments:
        df = df[df["experiment"].isin(experiments)]

    if aggregate == "last":
        df = df.groupby("experiment", sort=False).last().reset_index()
    else:
        df = df.groupby("experiment", sort=False).mean(numeric_only=True).reset_index()

    return df


def plot_latency_bars(df: pd.DataFrame, out: Path) -> None:
    exps = df["experiment"].tolist()
    n_exps = len(exps)
    n_cols = len(LATENCY_COLS)
    bar_w = 0.25
    x = range(n_exps)

    fig, ax = plt.subplots(figsize=(max(6, n_exps * 2), 5))
    for i, (col, label) in enumerate(LATENCY_COLS):
        vals = [df.loc[df["experiment"] == e, col].values[0]
                if col in df.columns else 0.0
                for e in exps]
        offsets = [xi + (i - n_cols / 2 + 0.5) * bar_w for xi in x]
        bars = ax.bar(offsets, vals, bar_w, label=label,
                      color=[color(e) for e in exps], alpha=0.6 + 0.15 * i,
                      edgecolor="white")
        for bar, v in zip(bars, vals):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.3,
                    f"{v:.1f}", ha="center", va="bottom", fontsize=7)

    ax.set_xticks(list(x))
    ax.set_xticklabels(exps)
    ax.set_ylabel("Latency (ms)")
    ax.set_title("Latency comparison (p50 / p99 / p99.9)")
    ax.legend(title="Percentile")
    ax.yaxis.set_minor_locator(ticker.AutoMinorLocator())
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    path = out / "latency_bars.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved: {path}")


def plot_cache_ratio(df: pd.DataFrame, out: Path) -> None:
    sub = df.dropna(subset=["cache_hit_ratio_pct"])
    if sub.empty:
        print("No cache_hit_ratio_pct data — skipping cache_hit_ratio.png")
        return

    fig, ax = plt.subplots(figsize=(max(4, len(sub) * 1.5), 4))
    bars = ax.bar(sub["experiment"], sub["cache_hit_ratio_pct"],
                  color=[color(e) for e in sub["experiment"]], edgecolor="white")
    for bar, v in zip(bars, sub["cache_hit_ratio_pct"]):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.5,
                f"{v:.1f}%", ha="center", va="bottom", fontsize=9)

    ax.set_ylabel("Cache hit ratio (%)")
    ax.set_ylim(0, 105)
    ax.set_title("Cache hit ratio")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    path = out / "cache_hit_ratio.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved: {path}")


def plot_load_imbalance(df: pd.DataFrame, out: Path) -> None:
    if "load_imbalance_ratio" not in df.columns or df["load_imbalance_ratio"].isna().all():
        print("No load_imbalance_ratio data — skipping load_imbalance.png")
        return

    sub = df.dropna(subset=["load_imbalance_ratio"])
    fig, ax = plt.subplots(figsize=(max(4, len(sub) * 1.5), 4))
    bars = ax.bar(sub["experiment"], sub["load_imbalance_ratio"],
                  color=[color(e) for e in sub["experiment"]], edgecolor="white")
    for bar, v in zip(bars, sub["load_imbalance_ratio"]):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.01,
                f"{v:.3f}", ha="center", va="bottom", fontsize=9)

    ax.axhline(1.0, color="gray", linestyle="--", linewidth=1, label="perfect balance")
    ax.set_ylabel("Load imbalance ratio (max / mean)")
    ax.set_title("Load imbalance ratio (1.0 = perfectly balanced)")
    ax.legend()
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    path = out / "load_imbalance.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved: {path}")


def plot_throughput(df: pd.DataFrame, out: Path) -> None:
    if "rps" not in df.columns or df["rps"].isna().all():
        print("No rps data — skipping throughput.png")
        return

    fig, ax = plt.subplots(figsize=(max(4, len(df) * 1.5), 4))
    bars = ax.bar(df["experiment"], df["rps"],
                  color=[color(e) for e in df["experiment"]], edgecolor="white")
    for bar, v in zip(bars, df["rps"]):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 1,
                f"{v:.0f}", ha="center", va="bottom", fontsize=9)

    ax.set_ylabel("Requests / second")
    ax.set_title("Throughput")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    path = out / "throughput.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved: {path}")


def main():
    parser = argparse.ArgumentParser(description="Plot magnet benchmark results")
    parser.add_argument("--csv", required=True, help="Path to results.csv")
    parser.add_argument("--out", default="plots", help="Output directory for PNGs")
    parser.add_argument("--aggregate", choices=["last", "mean"], default="last",
                        help="How to aggregate multiple runs per experiment type")
    parser.add_argument("--filter", default=None,
                        help="Comma-separated experiment names to include, e.g. affinity,round-robin")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"Error: {csv_path} not found", file=sys.stderr)
        sys.exit(1)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    experiments = args.filter.split(",") if args.filter else None
    df = load(str(csv_path), args.aggregate, experiments)

    if df.empty:
        print("No data after filtering.", file=sys.stderr)
        sys.exit(1)

    print(f"Plotting {len(df)} experiment(s): {df['experiment'].tolist()}")
    plot_latency_bars(df, out)
    plot_cache_ratio(df, out)
    plot_throughput(df, out)
    plot_load_imbalance(df, out)


if __name__ == "__main__":
    main()
