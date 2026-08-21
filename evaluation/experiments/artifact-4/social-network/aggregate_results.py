#!/usr/bin/env python3
"""Aggregate magnet social-network benchmark results.

Usage:
    python3 aggregate_results.py [logs_dir] [--filter affinity,round-robin]

    logs_dir holds results-lg.csv and the per-run hist/*.hlog (default: logs).

Output:
    - flow-weighted mean +/- weighted sample std (ddof=1) across run_ids per
      (experiment, cache_capacity); percentiles pooled from the merged histograms
    - plots with error bars reflecting that cross-run std
"""

import argparse
import sys
from pathlib import Path
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import pandas as pd
from hdrh.histogram import HdrHistogram
from hdrh.log import HistogramLogReader

# --- STYLE CONFIGURATION (shared with the other artifacts' comparison.py) ---
COLORBLIND_COLORS = [
    '#0072b2', '#d55e00', '#009e73', '#e69f00',
    '#cc79a7', '#56b4e9', '#f0e442', '#000000',
]


def apply_publication_style() -> None:
    """Configure matplotlib for academic papers (double column, single-column figures)."""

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



NUMERIC_COLUMNS = [
    "rate_target",
    "duration",
    "flows",
    "actual_rate",
    "errors",
    "flow_mean_ms",
    "flow_p50_ms",
    "flow_p75_ms",
    "flow_p90_ms",
    "flow_p99_ms",
    "flow_p999_ms",
    "timeline_mean_ms",
    "timeline_p50_ms",
    "timeline_p99_ms",
    "post_mean_ms",
    "post_p50_ms",
    "post_p99_ms",
    "image_mean_ms",
    "image_p50_ms",
    "image_p99_ms",
    "bytes_sent_mb",
    "bytes_recv_mb",
    "cache_hit_ratio_pct",
    "cache_hits",
    "cache_misses",
    "cache_total",
    "load_imbalance",
    "requests_ok",
    "requests_failed",
    "plugin_score_avg_us",
    "plugin_score_count",
    "plugin_event_avg_us",
    "plugin_event_count",
    "ttfb_avg_us",
    "service_time_avg_us",
]

# Percentile columns are pooled from the per-run HDR logs, never averaged across runs.
PERCENTILE_SPECS = {
    "flow_p50_ms":      ("flow",     50.0),
    "flow_p75_ms":      ("flow",     75.0),
    "flow_p90_ms":      ("flow",     90.0),
    "flow_p99_ms":      ("flow",     99.0),
    "flow_p999_ms":     ("flow",     99.9),
    "timeline_p50_ms":  ("timeline", 50.0),
    "timeline_p99_ms":  ("timeline", 99.0),
    "post_p50_ms":      ("post",     50.0),
    "post_p99_ms":      ("post",     99.0),
    "image_p50_ms":     ("image",    50.0),
    "image_p99_ms":     ("image",    99.0),
}

HIST_LOWEST, HIST_HIGHEST, HIST_SIGFIG = 1, 60_000_000, 3


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Aggregate social-network benchmark results from a results directory"
    )
    parser.add_argument(
        "logs_dir",
        nargs="?",
        default="logs",
        help="Directory holding results-lg.csv and hist/ (default: logs)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Output CSV path (default: <logs_dir>/aggregate_results.csv)",
    )
    parser.add_argument(
        "--filter",
        default=None,
        help="Comma-separated experiment names to include, e.g. affinity,round-robin",
    )
    return parser.parse_args()


def load_data(csv_path: str) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    for col in NUMERIC_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def format_group_label(row: pd.Series, group_by: list[str]) -> str:
    return " / ".join(str(row[col]) for col in group_by)


def weighted_mean_std(values: pd.Series, weights: pd.Series) -> tuple:
    """Flow-weighted mean and sample std (ddof=1), reliability-weights formula.

    Reduces to the plain unweighted mean/std(ddof=1) when all weights are
    equal (true today, since every run completes the same target flow
    count) — stays correct if a future run ever completes a different
    number of flows than its peers.
    """
    valid = values.notna() & weights.notna()
    vals, w = values[valid], weights[valid]
    if vals.empty or w.sum() == 0:
        return pd.NA, pd.NA
    mean = float((vals * w).sum() / w.sum())
    if len(vals) == 1:
        return mean, 0.0
    v1, v2 = float(w.sum()), float((w ** 2).sum())
    denom = v1 ** 2 - v2
    if denom <= 0:
        return mean, 0.0
    var = (v1 / denom) * float((w * (vals - mean) ** 2).sum())
    return mean, var ** 0.5


def _fmt_key(value) -> str:
    """Group key as the load generator spelled it in the .hlog filename."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def merge_histograms(hist_dir: Path, experiment, cache_capacity) -> dict:
    """Sum every run's histograms of this group, one accumulator per tag."""
    merged: dict[str, HdrHistogram] = {}
    pattern = f"{_fmt_key(experiment)}_{_fmt_key(cache_capacity)}_*.hlog"
    for path in sorted(hist_dir.glob(pattern)):
        reader = HistogramLogReader(
            str(path), HdrHistogram(HIST_LOWEST, HIST_HIGHEST, HIST_SIGFIG)
        )
        while True:
            hist = reader.get_next_interval_histogram()
            if hist is None:
                break
            acc = merged.setdefault(
                hist.get_tag(),
                HdrHistogram(HIST_LOWEST, HIST_HIGHEST, HIST_SIGFIG),
            )
            acc.add(hist)
    return merged


def pooled_percentiles(merged: dict) -> dict:
    """Percentiles off the merged histograms, in ms. Averaging quantiles is not valid."""
    out = {}
    for col, (tag, pct) in PERCENTILE_SPECS.items():
        hist = merged.get(tag)
        if hist is not None and hist.get_total_count() > 0:
            out[col] = hist.get_value_at_percentile(pct) / 1000.0
    return out


def aggregate_across_runs(
    df: pd.DataFrame, group_by: list[str], hist_dir: Path
) -> pd.DataFrame:
    """Flow-weighted mean +/- weighted sample std (ddof=1) across runs, per group.

    Percentiles bypass that path and come from the merged HDR histograms instead.
    """
    metric_cols = [
        c
        for c in NUMERIC_COLUMNS
        if c in df.columns and c not in group_by and c not in PERCENTILE_SPECS
    ]

    rows = []
    for keys, group in df.groupby(group_by, sort=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        row = dict(zip(group_by, keys))
        row["n_runs"] = group["run_id"].nunique()

        weights = group["flows"].fillna(0)
        for col in metric_cols:
            mean, std = weighted_mean_std(group[col], weights)
            row[f"{col}_mean"] = mean
            row[f"{col}_std"] = std

        merged = merge_histograms(hist_dir, *keys[:2])
        if not merged:
            print(
                f"Warning: no .hlog under {hist_dir} for {'/'.join(map(str, keys))} "
                f"— percentiles omitted for this group",
                file=sys.stderr,
            )
        row.update(pooled_percentiles(merged))
        rows.append(row)

    return pd.DataFrame(rows)


def print_global_summary(global_df: pd.DataFrame, group_by: list[str]) -> None:
    if global_df.empty:
        return

    metrics = [
        ("flow_mean_ms",        "Flow latency mean (ms)"),
        ("actual_rate",         "Actual rate (flow/s)"),
        ("cache_hit_ratio_pct", "Cache hit ratio (%)"),
        ("timeline_mean_ms",    "Timeline mean (ms)"),
        ("post_mean_ms",        "Get Post mean (ms)"),
        ("image_mean_ms",       "Get Media mean (ms)"),
        ("load_imbalance",      "Load imbalance"),
        ("plugin_score_avg_us", "Plugin score (us)"),
        ("plugin_event_avg_us", "Plugin event (us)"),
        ("ttfb_avg_us",         "TTFB (us)"),
        ("service_time_avg_us", "Service time (us)"),
    ]

    sep = "#" * 70
    print(
        f"\n{sep}\nGLOBAL AGGREGATED METRICS\n"
        f"  Means: flow-weighted across runs, ± sample std (ddof=1)\n"
        f"  Percentiles: pooled over the runs of the group, not averaged\n{sep}"
    )

    for _, row in global_df.sort_values(group_by).iterrows():
        label = format_group_label(row, group_by)
        n_runs = int(row["n_runs"]) if pd.notna(row["n_runs"]) else 0
        print(f"\nStrategy: {label}  (n_runs={n_runs})")
        for col, title in metrics:
            mean, std = row.get(f"{col}_mean"), row.get(f"{col}_std")
            if pd.isna(mean):
                continue
            print(f"  [Global] {title:<24}: {mean:.2f} ± {std:.2f}")

        for tag, title in [("flow", "Flow"), ("timeline", "Timeline"),
                           ("post", "Get Post"), ("image", "Get Media")]:
            cells = [
                f"p{pct:g} {row[col]:.1f}"
                for col, (t, pct) in PERCENTILE_SPECS.items()
                if t == tag and col in row and pd.notna(row[col])
            ]
            if cells:
                print(f"  [Global] {title + ' pct (ms)':<24}: " + "   ".join(cells))


def _pretty(s) -> str:
    """Display label for a raw column name or value, e.g. cache_capacity -> Cache Capacity."""
    return str(s).replace("_", " ").title()


def _annotate_bars(ax, bars) -> None:
    """Write each bar's value on top of it (rotated to fit narrow grouped bars)."""
    labels = []
    for rect in bars:
        h = rect.get_height()
        if h >= 100:
            labels.append(f"{h:.0f}")
        elif h >= 10:
            labels.append(f"{h:.1f}")
        else:
            labels.append(f"{h:.2f}")
    ax.bar_label(bars, labels=labels, padding=1, fontsize=5.5)


def _finalize_with_bottom_legend(fig, labels: list[str], path: Path, bottom: float = 0.20) -> None:
    """Save fig with a comparison.py-style legend: colored lines, no title, centered below."""
    handles = [Line2D([0], [0], color=COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)], lw=1.5)
               for i in range(len(labels))]
    fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(0.5, 0.10),
               ncol=min(len(labels), 2), frameon=False)
    fig.tight_layout(rect=(0, bottom, 1, 1))
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved plot: {path}")


def plot_grouped_bar(
    groups: list[str],
    subgroups: list[str],
    values: list[list[float]],
    title: str,
    ylabel: str,
    path: Path,
    errors: list[list[float]] | None = None,
) -> None:
    """Grouped bar chart: one cluster per group, one bar per subgroup inside each cluster."""
    try:
        import matplotlib.pyplot as plt
        import numpy as np
    except Exception as exc:
        raise RuntimeError(
            "Unable to import matplotlib/numpy for plotting: "
            f"{exc.__class__.__name__}: {exc}. "
            "Install a compatible matplotlib/numpy version to enable plots."
        ) from exc

    n_groups = len(groups)
    n_sub = len(subgroups)
    x = np.arange(n_groups)
    bar_width = 0.8 / n_sub

    fig, ax = plt.subplots(figsize=(3.5, 1.8))
    for j in range(n_sub):
        offsets = x + (j - n_sub / 2 + 0.5) * bar_width
        vals = [values[i][j] for i in range(n_groups)]
        yerr = [errors[i][j] for i in range(n_groups)] if errors else None
        bars = ax.bar(
            offsets, vals, width=bar_width * 0.9,
            color=COLORBLIND_COLORS[j % len(COLORBLIND_COLORS)],
            yerr=yerr, capsize=1.5, error_kw={"lw": 0.8},
        )
        _annotate_bars(ax, bars)

    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.set_xlabel("Cache Size")
    ax.set_xticks(x)
    ax.set_xticklabels([_pretty(g) for g in groups], rotation=15, ha="right")
    ax.grid(axis="y", linestyle="--", lw=0.5, alpha=0.7)
    ax.margins(y=0.15)
    _finalize_with_bottom_legend(fig, [_pretty(s) for s in subgroups], path, bottom=0.20)


def _pivot_grouped(
    df: pd.DataFrame, outer_col: str, inner_col: str, metric: str
) -> tuple[list[str], list[str], list[list[float]], list[list[float]]]:
    """Pivot a global (mean/std-suffixed) table into group x subgroup matrices."""
    groups = sorted(df[outer_col].unique().tolist(), key=lambda v: (isinstance(v, str), v))
    subgroups = sorted(df[inner_col].unique().tolist(), key=lambda v: (isinstance(v, str), v))
    mean_col, std_col = f"{metric}_mean", f"{metric}_std"
    means, errs = [], []
    for g in groups:
        mean_row, err_row = [], []
        for s in subgroups:
            mask = (df[outer_col] == g) & (df[inner_col] == s)
            mean_cell = df.loc[mask, mean_col]
            std_cell = df.loc[mask, std_col]
            mean_row.append(float(mean_cell.iloc[0]) if not mean_cell.empty and pd.notna(mean_cell.iloc[0]) else 0.0)
            err_row.append(float(std_cell.iloc[0]) if not std_cell.empty and pd.notna(std_cell.iloc[0]) else 0.0)
        means.append(mean_row)
        errs.append(err_row)
    return groups, [str(s) for s in subgroups], means, errs


def plot_phase_latency_per_cache(df: pd.DataFrame, experiment_col: str, cache_col: str, out_dir: Path) -> None:
    """One plot per cache size: grouped bars with strategies on x-axis, bars = phases."""
    import matplotlib.pyplot as plt
    import numpy as np

    phases = [
        ("timeline_mean_ms", "ReadTimeline"),
        ("post_mean_ms",     "GetPost"),
        ("image_mean_ms",    "GetMedia"),
    ]

    cache_sizes = sorted(df[cache_col].unique())
    strategies  = sorted(df[experiment_col].unique())

    def _cell(subset: pd.DataFrame, s, col: str) -> float:
        cell = subset.loc[subset[experiment_col] == s, col]
        return float(cell.iloc[0]) if not cell.empty and pd.notna(cell.iloc[0]) else 0.0

    for cache in cache_sizes:
        subset = df[df[cache_col] == cache]
        x = np.arange(len(strategies))
        bar_width = 0.8 / len(phases)

        fig, ax = plt.subplots(figsize=(3.5, 1.9))
        for j, (col, label) in enumerate(phases):
            vals = [_cell(subset, s, f"{col}_mean") for s in strategies]
            errs = [_cell(subset, s, f"{col}_std") for s in strategies]
            offsets = x + (j - len(phases) / 2 + 0.5) * bar_width
            bars = ax.bar(offsets, vals, width=bar_width * 0.9,
                          label=label, color=COLORBLIND_COLORS[j % len(COLORBLIND_COLORS)],
                          yerr=errs, capsize=1.5, error_kw={"lw": 0.8})
            _annotate_bars(ax, bars)

        ax.set_title(f"Per-request Latency (Cache Size {cache})")
        ax.set_ylabel("Time (ms)")
        ax.set_xticks(x)
        ax.set_xticklabels([_pretty(s) for s in strategies], rotation=0, ha="center", fontsize=7)
        ax.tick_params(axis='x', pad=6.5)
        ax.legend(fontsize=7)
        ax.grid(axis="y", linestyle="--", lw=0.5, alpha=0.7)
        ax.margins(y=0.15)
        fig.tight_layout()
        path = out_dir / f"phase_latency_cache{cache}.pdf"
        fig.savefig(path)
        plt.close(fig)
        print(f"Saved plot: {path}")


def plot_wasm_timing(df: pd.DataFrame, experiment_col: str, cache_col: str, out_dir: Path) -> None:
    """One plot: x = cache size, grouped bars = strategies, two subplots (score / event)."""
    import matplotlib.pyplot as plt
    import numpy as np

    metrics = [
        ("plugin_score_avg_us", "Scoring"),
        ("plugin_event_avg_us", "Event Handling"),
    ]

    strategies  = sorted(df[experiment_col].unique())
    cache_sizes = sorted(df[cache_col].unique())

    fig, axes = plt.subplots(1, len(metrics), figsize=(3.5, 2.0), sharey=False)
    if len(metrics) == 1:
        axes = [axes]

    x = np.arange(len(cache_sizes))
    bar_width = 0.8 / len(strategies)

    def _cell(strat, cache, col: str) -> float:
        cell = df.loc[(df[experiment_col] == strat) & (df[cache_col] == cache), col]
        return float(cell.iloc[0]) if not cell.empty and pd.notna(cell.iloc[0]) else 0.0

    for ax, (col, title) in zip(axes, metrics):
        for j, strat in enumerate(strategies):
            vals = [_cell(strat, cache, f"{col}_mean") for cache in cache_sizes]
            errs = [_cell(strat, cache, f"{col}_std") for cache in cache_sizes]
            offsets = x + (j - len(strategies) / 2 + 0.5) * bar_width
            ax.bar(offsets, vals, width=bar_width * 0.9,
                   color=COLORBLIND_COLORS[j % len(COLORBLIND_COLORS)],
                   yerr=errs, capsize=1.5, error_kw={"lw": 0.8})
        ax.set_title(title)
        ax.set_xticks(x)
        ax.set_xticklabels([str(c) for c in cache_sizes], rotation=10, ha="right")
        ax.set_xlabel("Cache Size")
        ax.grid(axis="y", linestyle="--", lw=0.5, alpha=0.7)
        ax.margins(y=0.15)

    axes[0].set_ylabel("Time (µs)")

    path = out_dir / "wasm_timing.pdf"
    _finalize_with_bottom_legend(fig, [_pretty(s) for s in strategies], path, bottom=0.16)


def plot_aggregated_results(df: pd.DataFrame, group_by: list[str], out_dir: Path) -> None:
    if df.empty:
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    outer_col, inner_col = group_by[0], group_by[1]

    try:
        apply_publication_style()
        charts = [
            ("flow_mean_ms",       "Weighted Mean Request Chain Latency", "Time (ms)",    "aggregate_weighted_latency.pdf"),
            ("actual_rate",        "Throughput",        "Request Chains / second",  "aggregate_weighted_rps.pdf"),
            ("cache_hit_ratio_pct","Cache Hit Ratio",            "Hit Ratio (%)",   "aggregate_cache_hit_ratio.pdf"),
        ]
        for metric, title, ylabel, filename in charts:
            if f"{metric}_mean" not in df.columns:
                continue
            # xticks = cache_capacity (inner_col), legend = experiment (outer_col)
            groups, subgroups, matrix, errs = _pivot_grouped(df, inner_col, outer_col, metric)
            plot_grouped_bar(
                groups, subgroups, matrix,
                title, ylabel,
                out_dir / filename,
                errors=errs,
            )
        plot_phase_latency_per_cache(df, outer_col, inner_col, out_dir)
        plot_wasm_timing(df, outer_col, inner_col, out_dir)
    except RuntimeError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
        print("Skipping plot generation because matplotlib is not available.")


def main() -> None:
    args = parse_args()
    logs_dir = Path(args.logs_dir)
    csv_path = logs_dir / "results-lg.csv"
    if not csv_path.is_file():
        print(f"Error: {csv_path} not found", file=sys.stderr)
        sys.exit(1)

    df = load_data(str(csv_path))
    if df.empty:
        print("Error: input CSV is empty", file=sys.stderr)
        sys.exit(1)

    if args.filter:
        experiments = [exp.strip() for exp in args.filter.split(",") if exp.strip()]
        df = df[df["experiment"].isin(experiments)]

    group_by = ["experiment", "cache_capacity"]
    for col in group_by + ["run_id", "flows"]:
        if col not in df.columns:
            print(f"Error: column '{col}' not found in CSV", file=sys.stderr)
            sys.exit(1)

    global_df = aggregate_across_runs(df, group_by, logs_dir / "hist")

    out_path = Path(args.out) if args.out else logs_dir / "aggregate_results.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    global_df.to_csv(out_path, index=False)

    print_global_summary(global_df, group_by)
    plot_aggregated_results(global_df, group_by, out_path.parent)

    print(f"\nSaved aggregated results to {out_path}")


if __name__ == "__main__":
    main()
