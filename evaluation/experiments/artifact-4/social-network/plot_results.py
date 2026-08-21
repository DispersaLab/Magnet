#!/usr/bin/env python3
"""Plot benchmark results from the magnet social-network wrk2 CSV (results.csv).

Produces publication-style (double-column) PDF figures. This is the wrk2 path;
for the default load-generator backend use aggregate_results.py instead.

Usage:
    python3 plot_results.py --csv logs/results.csv [--out plots/] \
        [--aggregate last|mean] [--filter affinity,round-robin]
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

# --- STYLE CONFIGURATION (shared with the other artifacts' comparison.py) ---
COLORBLIND_COLORS = [
    '#0072b2', '#d55e00', '#009e73', '#e69f00',
    '#cc79a7', '#56b4e9', '#f0e442', '#000000',
]

# Fixed mapping so a strategy keeps the same colour across every figure.
STRATEGY_COLORS = {
    "affinity":    COLORBLIND_COLORS[0],
    "round-robin": COLORBLIND_COLORS[1],
}

LATENCY_COLS = [
    ("latency_p50_ms",  "p50"),
    ("latency_p99_ms",  "p99"),
    ("latency_p999_ms", "p99.9"),
]


def apply_publication_style() -> None:
    """Configure matplotlib for academic papers (double column)."""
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


def color_for(strategy: str, index: int) -> str:
    return STRATEGY_COLORS.get(strategy, COLORBLIND_COLORS[index % len(COLORBLIND_COLORS)])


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
    n_cols = len(LATENCY_COLS)
    bar_w = 0.8 / n_cols
    x = range(len(exps))

    fig, ax = plt.subplots()
    for i, (col, label) in enumerate(LATENCY_COLS):
        vals = [df.loc[df["experiment"] == e, col].values[0] if col in df.columns else 0.0
                for e in exps]
        offsets = [xi + (i - n_cols / 2 + 0.5) * bar_w for xi in x]
        ax.bar(offsets, vals, bar_w, label=label,
               color=COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)])

    ax.set_xticks(list(x))
    ax.set_xticklabels(exps)
    ax.set_ylabel("Latency (ms)")
    ax.set_title("Latency (p50 / p99 / p99.9)")
    ax.legend(title="Percentile")
    ax.grid(axis="y", linestyle="--", lw=0.5, alpha=0.7)
    fig.tight_layout()
    path = out / "latency_bars.pdf"
    fig.savefig(path)
    plt.close(fig)
    print(f"Saved: {path}")


def plot_single_metric(df: pd.DataFrame, col: str, ylabel: str, title: str,
                       out: Path, filename: str, ymax: float | None = None,
                       hline: float | None = None) -> None:
    if col not in df.columns or df[col].isna().all():
        print(f"No {col} data — skipping {filename}")
        return

    sub = df.dropna(subset=[col])
    fig, ax = plt.subplots()
    ax.bar(sub["experiment"], sub[col],
           color=[color_for(e, i) for i, e in enumerate(sub["experiment"])])
    if hline is not None:
        ax.axhline(hline, color="black", lw=0.5, ls="--", alpha=0.6)
    ax.set_ylabel(ylabel)
    if ymax is not None:
        ax.set_ylim(0, ymax)
    ax.set_title(title)
    ax.grid(axis="y", linestyle="--", lw=0.5, alpha=0.7)
    fig.tight_layout()
    path = out / filename
    fig.savefig(path)
    plt.close(fig)
    print(f"Saved: {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Plot magnet wrk2 benchmark results")
    parser.add_argument("--csv", required=True, help="Path to results.csv (wrk2)")
    parser.add_argument("--out", default="plots", help="Output directory for PDFs")
    parser.add_argument("--aggregate", choices=["last", "mean"], default="last",
                        help="How to aggregate multiple runs per experiment type")
    parser.add_argument("--filter", default=None,
                        help="Comma-separated experiment names, e.g. affinity,round-robin")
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

    apply_publication_style()
    print(f"Plotting {len(df)} experiment(s): {df['experiment'].tolist()}")
    plot_latency_bars(df, out)
    plot_single_metric(df, "cache_hit_ratio_pct", "Cache hit ratio (%)",
                       "Cache hit ratio", out, "cache_hit_ratio.pdf", ymax=0)
    plot_single_metric(df, "rps", "Requests / second", "Throughput",
                       out, "throughput.pdf")
    plot_single_metric(df, "load_imbalance_ratio", "Load imbalance (max / mean)",
                       "Load imbalance", out, "load_imbalance.pdf", hline=1.0)


if __name__ == "__main__":
    main()
