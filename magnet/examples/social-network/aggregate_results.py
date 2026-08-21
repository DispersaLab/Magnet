#!/usr/bin/env python3
"""Aggregate magnet social-network benchmark results.

Usage:
    python3 aggregate_results.py --csv logs/results-lg.csv \
        [--out logs/aggregate_results.csv] [--filter affinity,round-robin]

Output:
    - weighted latency and throughput by flows per experiment
    - total cache_hits, cache_misses, cache_total
    - derived cache_hit_ratio_pct from totals
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Aggregate social-network benchmark results from a CSV file"
    )
    parser.add_argument("--csv", required=True, help="Path to results-lg.csv")
    parser.add_argument(
        "--out",
        default="logs/aggregate_results.csv",
        help="Output CSV path for the aggregated results",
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


def weighted_average(series: pd.Series, weights: pd.Series):
    if weights.sum() == 0 or series.dropna().empty:
        return pd.NA
    valid = series.notna() & weights.notna()
    if not valid.any():
        return pd.NA
    weighted_sum = (series[valid] * weights[valid]).sum()
    total_weight = weights[valid].sum()
    if total_weight == 0:
        return pd.NA
    return weighted_sum / total_weight


def aggregate(df: pd.DataFrame, group_by: list[str]) -> pd.DataFrame:
    df = df.copy()

    def reduce_group(group: pd.DataFrame) -> pd.Series:
        flows = group["flows"].fillna(0)
        total_flows = flows.sum()

        cache_hits    = group["cache_hits"].fillna(0).sum()    if "cache_hits"    in group else 0
        cache_misses  = group["cache_misses"].fillna(0).sum()  if "cache_misses"  in group else 0
        cache_total   = group["cache_total"].fillna(0).sum()   if "cache_total"   in group else 0
        requests_ok   = group["requests_ok"].fillna(0).sum()   if "requests_ok"   in group else 0
        requests_failed = group["requests_failed"].fillna(0).sum() if "requests_failed" in group else 0
        errors        = group["errors"].fillna(0).sum()        if "errors"        in group else 0

        def wa(col):
            return weighted_average(group.get(col, pd.Series(dtype=float)), flows)

        latency_mean      = wa("flow_mean_ms")
        latency_p50       = wa("flow_p50_ms")
        latency_p99       = wa("flow_p99_ms")
        actual_rate       = wa("actual_rate")
        load_imb          = wa("load_imbalance")
        timeline_mean     = wa("timeline_mean_ms")
        post_mean         = wa("post_mean_ms")
        image_mean        = wa("image_mean_ms")
        plugin_score      = wa("plugin_score_avg_us")
        plugin_event      = wa("plugin_event_avg_us")
        ttfb              = wa("ttfb_avg_us")
        service_time      = wa("service_time_avg_us")

        hit_ratio = pd.NA
        if cache_total > 0:
            hit_ratio = cache_hits / cache_total * 100.0

        def f(v):
            return float(v) if pd.notna(v) else pd.NA

        return pd.Series(
            {
                "total_flows":             int(total_flows),
                "actual_rate":             f(actual_rate),
                "flow_mean_ms":            f(latency_mean),
                "flow_p50_ms":             f(latency_p50),
                "flow_p99_ms":             f(latency_p99),
                "timeline_mean_ms":        f(timeline_mean),
                "post_mean_ms":            f(post_mean),
                "image_mean_ms":           f(image_mean),
                "errors":                  int(errors),
                "cache_hits":              int(cache_hits),
                "cache_misses":            int(cache_misses),
                "cache_total":             int(cache_total),
                "cache_hit_ratio_pct":     f(hit_ratio),
                "requests_ok":             int(requests_ok),
                "requests_failed":         int(requests_failed),
                "load_imbalance":          f(load_imb),
                "plugin_score_avg_us":     f(plugin_score),
                "plugin_event_avg_us":     f(plugin_event),
                "ttfb_avg_us":             f(ttfb),
                "service_time_avg_us":     float(service_time) if pd.notna(service_time) else pd.NA,
            }
        )

    grouped = df.groupby(group_by, sort=False)
    aggregated = grouped.apply(reduce_group, include_groups=False).reset_index()
    return aggregated


def format_group_label(row: pd.Series, group_by: list[str]) -> str:
    return " / ".join(str(row[col]) for col in group_by)


def plot_grouped_bar(
    groups: list[str],
    subgroups: list[str],
    values: list[list[float]],
    title: str,
    ylabel: str,
    path: Path,
    legend_title: str = "",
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
    colors = ["#3f51b5", "#e91e63", "#4caf50", "#ff9800", "#9c27b0", "#00bcd4"]

    all_vals = [v for row in values for v in row if v is not None]
    y_max = max(all_vals) if all_vals else 1.0

    fig, ax = plt.subplots(figsize=(max(6, n_groups * max(n_sub, 2) * 0.9), 5))
    for j, sub in enumerate(subgroups):
        offsets = x + (j - n_sub / 2 + 0.5) * bar_width
        vals = [values[i][j] for i in range(n_groups)]
        bars = ax.bar(
            offsets, vals, width=bar_width * 0.9,
            label=str(sub), color=colors[j % len(colors)], edgecolor="white",
        )
        for bar, v in zip(bars, vals):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + 0.01 * max(y_max, 1.0),
                f"{v:.1f}",
                ha="center", va="bottom", fontsize=7,
            )

    ax.set_title(title)
    ax.set_ylabel(ylabel)
    ax.set_xticks(x)
    ax.set_xticklabels(groups, rotation=15, ha="right")
    ax.legend(title=legend_title, fontsize=8)
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved plot: {path}")


def _pivot_grouped(df: pd.DataFrame, outer_col: str, inner_col: str, metric: str) -> tuple[list[str], list[str], list[list[float]]]:
    groups = list(dict.fromkeys(df[outer_col].tolist()))
    subgroups = sorted(df[inner_col].unique().tolist(), key=lambda v: (isinstance(v, str), v))
    matrix = []
    for g in groups:
        row = []
        for s in subgroups:
            mask = (df[outer_col] == g) & (df[inner_col] == s)
            cell = df.loc[mask, metric]
            row.append(float(cell.iloc[0]) if not cell.empty and pd.notna(cell.iloc[0]) else 0.0)
        matrix.append(row)
    return groups, [str(s) for s in subgroups], matrix


def plot_phase_latency_per_cache(df: pd.DataFrame, experiment_col: str, cache_col: str, out_dir: Path) -> None:
    """One plot per cache size: grouped bars with strategies on x-axis, bars = phases."""
    import matplotlib.pyplot as plt
    import numpy as np

    phases = [
        ("timeline_mean_ms", "Timeline"),
        ("post_mean_ms",     "Get Post"),
        ("image_mean_ms",    "Get Media"),
    ]
    colors = ["#3f51b5", "#e91e63", "#4caf50"]

    cache_sizes = sorted(df[cache_col].unique())
    strategies  = sorted(df[experiment_col].unique())

    for cache in cache_sizes:
        subset = df[df[cache_col] == cache]
        x = np.arange(len(strategies))
        bar_width = 0.8 / len(phases)

        fig, ax = plt.subplots(figsize=(max(5, len(strategies) * 2.5), 5))
        all_vals = []
        for j, (col, label) in enumerate(phases):
            vals = [
                float(subset.loc[subset[experiment_col] == s, col].iloc[0])
                if not subset.loc[subset[experiment_col] == s, col].empty
                   and pd.notna(subset.loc[subset[experiment_col] == s, col].iloc[0])
                else 0.0
                for s in strategies
            ]
            all_vals.extend(v for v in vals if v > 0)
            offsets = x + (j - len(phases) / 2 + 0.5) * bar_width
            bars = ax.bar(offsets, vals, width=bar_width * 0.9,
                          label=label, color=colors[j % len(colors)], edgecolor="white")
            y_max = max(all_vals) if all_vals else 1.0
            for bar, v in zip(bars, vals):
                if v > 0:
                    ax.text(bar.get_x() + bar.get_width() / 2,
                            bar.get_height() + 0.01 * y_max,
                            f"{v:.1f}", ha="center", va="bottom", fontsize=8)

        ax.set_title(f"Phase Latency — cache size {cache}")
        ax.set_ylabel("Mean latency (ms)")
        ax.set_xticks(x)
        ax.set_xticklabels(strategies, rotation=10, ha="right")
        ax.legend(title="Phase", fontsize=8)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        fig.tight_layout()
        path = out_dir / f"phase_latency_cache{cache}.png"
        fig.savefig(path, dpi=150)
        plt.close(fig)
        print(f"Saved plot: {path}")


def plot_wasm_timing(df: pd.DataFrame, experiment_col: str, cache_col: str, out_dir: Path) -> None:
    """One plot: x = cache size, grouped bars = strategies, two subplots (score / event)."""
    import matplotlib.pyplot as plt
    import numpy as np

    metrics = [
        ("plugin_score_avg_us", "Plugin score (µs)"),
        ("plugin_event_avg_us", "Plugin event (µs)"),
    ]

    strategies  = sorted(df[experiment_col].unique())
    cache_sizes = sorted(df[cache_col].unique())
    colors = ["#3f51b5", "#e91e63", "#4caf50", "#ff9800"]

    fig, axes = plt.subplots(1, len(metrics), figsize=(6 * len(metrics), 5), sharey=False)
    if len(metrics) == 1:
        axes = [axes]

    x = np.arange(len(cache_sizes))
    bar_width = 0.8 / len(strategies)

    for ax, (col, ylabel) in zip(axes, metrics):
        for j, strat in enumerate(strategies):
            vals = []
            for cache in cache_sizes:
                cell = df.loc[(df[experiment_col] == strat) & (df[cache_col] == cache), col]
                vals.append(float(cell.iloc[0]) if not cell.empty and pd.notna(cell.iloc[0]) else 0.0)
            offsets = x + (j - len(strategies) / 2 + 0.5) * bar_width
            bars = ax.bar(offsets, vals, width=bar_width * 0.9,
                          label=strat, color=colors[j % len(colors)], edgecolor="white")
            y_max = max(vals) if vals else 1.0
            for bar, v in zip(bars, vals):
                if v > 0:
                    ax.text(bar.get_x() + bar.get_width() / 2,
                            bar.get_height() + 0.01 * y_max,
                            f"{v:.1f}", ha="center", va="bottom", fontsize=7)
        ax.set_title(ylabel)
        ax.set_ylabel(ylabel)
        ax.set_xticks(x)
        ax.set_xticklabels([str(c) for c in cache_sizes], rotation=10, ha="right")
        ax.set_xlabel("Cache size")
        ax.legend(title="Strategy", fontsize=8)
        ax.grid(axis="y", linestyle="--", alpha=0.4)

    fig.suptitle("WASM Plugin Timing by Strategy and Cache Size")
    fig.tight_layout()
    path = out_dir / "wasm_timing.png"
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"Saved plot: {path}")


def plot_aggregated_results(df: pd.DataFrame, group_by: list[str], out_dir: Path) -> None:
    if df.empty:
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    outer_col, inner_col = group_by[0], group_by[1]

    try:
        charts = [
            ("flow_mean_ms",       "Weighted Mean Flow Latency", "Latency (ms)",    "aggregate_weighted_latency.png"),
            ("actual_rate",        "Weighted Throughput",        "Flows / second",  "aggregate_weighted_rps.png"),
            ("cache_hit_ratio_pct","Cache Hit Ratio",            "Hit ratio (%)",   "aggregate_cache_hit_ratio.png"),
        ]
        for metric, title, ylabel, filename in charts:
            if metric not in df.columns:
                continue
            groups, subgroups, matrix = _pivot_grouped(df, outer_col, inner_col, metric)
            plot_grouped_bar(
                groups, subgroups, matrix,
                title, ylabel,
                out_dir / filename,
                legend_title=inner_col,
            )
        plot_phase_latency_per_cache(df, outer_col, inner_col, out_dir)
        plot_wasm_timing(df, outer_col, inner_col, out_dir)
    except RuntimeError as exc:
        print(f"Warning: {exc}", file=sys.stderr)
        print("Skipping plot generation because matplotlib is not available.")


def main() -> None:
    args = parse_args()
    csv_path = Path(args.csv)
    if not csv_path.exists():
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
    for col in group_by:
        if col not in df.columns:
            print(f"Error: column '{col}' not found in CSV", file=sys.stderr)
            sys.exit(1)

    aggregated = aggregate(df, group_by)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    aggregated.to_csv(out_path, index=False)

    plot_aggregated_results(aggregated, group_by, out_path.parent)

    print(f"Saved aggregated results to {out_path}")
    print(aggregated.to_string(index=False))


if __name__ == "__main__":
    main()
