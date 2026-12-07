#!/usr/bin/env python3
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from comparison import load_all_results, load_metrics_for_lbr, prepare_data


def load_runs(root_dir):
    """Load one row per Mooncake run from GuideLLM's window_0.csv."""
    runs = load_all_results(root_dir)
    duplicate_runs = runs.duplicated(subset=["Strategy", "Run"], keep=False)
    invalid = runs.loc[duplicate_runs | runs["window_id"].ne(0), ["Strategy", "Run"]]
    if not invalid.empty:
        job = invalid.iloc[0]
        raise ValueError(f"{job['Strategy']}/{job['Run']}: expected one row from window_0.csv")
    runs = prepare_data(runs).set_index(["Strategy", "Run"]).sort_index()
    successful = runs["Successful Requests"]
    runs["Latency (s)"] = runs["Total Request latency mean"].where(successful > 0)
    runs["TTFT (ms)"] = runs["Total Time to first token ms mean"].where(successful > 0)
    rate = runs["Total Requests per second mean"]
    duration = runs["Total Requests"] / rate.where(rate > 0)
    runs["Throughput (req/s)"] = successful / duration.where(duration > 0)
    runs["Cache hit (%)"] = cache_hit_per_run(root_dir, successful)
    return runs.reset_index()


METRICS = ("Latency (s)", "TTFT (ms)", "Throughput (req/s)", "Cache hit (%)")


def cache_hit_per_run(root_dir, expected):
    servers = load_metrics_for_lbr(root_dir)
    if servers.empty:
        return pd.Series(np.nan, index=expected.index)
    columns = ["CachedTokens", "CachePromptTokens", "CacheRequests"]
    totals = servers.groupby(["Strategy", "Run"])[columns].sum()
    prompt = totals["CachePromptTokens"]
    complete = totals["CacheRequests"].eq(expected.reindex(totals.index))
    return 100 * totals["CachedTokens"] / prompt.where(complete & prompt.gt(0))


def relative_change(magnet, baseline, axis=0):
    return 100 * (np.mean(magnet, axis=axis) / np.mean(baseline, axis=axis) - 1)


def print_comparisons(runs, reference):
    groups = runs.groupby("Strategy")
    if reference not in groups.groups:
        raise ValueError(f"{reference!r} missing. Available strategies: {list(groups.groups)}")

    magnet = groups.get_group(reference)
    rng = np.random.default_rng(42)
    tests, effects = [], []
    for baseline, other in groups:
        if baseline == reference:
            continue
        for metric in METRICS:
            x = magnet.loc[np.isfinite(magnet[metric]), metric].to_numpy()
            y = other.loc[np.isfinite(other[metric]), metric].to_numpy()
            mx = x.mean() if x.size else np.nan
            my = y.mean() if y.size else np.nan
            t = p = low = high = np.nan
            change = 100 * (mx / my - 1) if my > 0 else np.nan
            if min(x.size, y.size) >= 2:
                if x.var(ddof=1) > 0 or y.var(ddof=1) > 0:
                    t, p = stats.ttest_ind(x, y, equal_var=False, alternative="two-sided")
                if np.all(y > 0):
                    ci = stats.bootstrap(
                        (x, y), relative_change, paired=False, vectorized=True,
                        confidence_level=0.95, method="percentile",
                        n_resamples=50_000, rng=rng,
                    ).confidence_interval
                    low, high = ci.low, ci.high

            direction = "N/A"
            if change > 0:
                direction = "increase"
            elif change < 0:
                direction = "decrease"
            elif change == 0:
                direction = "equal"
            tests.append((baseline, metric, x.size, y.size, mx, my, t, p))
            effects.append((baseline, metric, direction, change, low, high))

    test_table = pd.DataFrame(tests, columns=[
        "Baseline", "Metric", "n Magnet", "n baseline",
        "Mean Magnet", "Mean baseline", "Welch t", "p (raw)",
    ])
    ordered = test_table["p (raw)"].dropna().sort_values()
    # Keep every planned baseline/metric comparison in the Holm family.
    remaining = len(test_table) - np.arange(len(ordered))
    test_table["p (Holm)"] = (ordered * remaining).cummax().clip(upper=1)
    effect_table = pd.DataFrame(effects, columns=[
        "Baseline", "Metric", "Direction", "Change (%)", "CI low (%)", "CI high (%)",
    ])
    print(f"\nTwo-sided Welch tests (Holm across {len(test_table)} comparisons)")
    print(test_table.to_string(index=False, na_rep="N/A", float_format=lambda x: f"{x:.5g}"))
    print("\nRelative change from baseline with 95% bootstrap intervals")
    print(effect_table.to_string(index=False, na_rep="N/A", float_format=lambda x: f"{x:+.2f}"))


def main():
    parser = argparse.ArgumentParser(description="Load Mooncake run-level metrics for statistical analysis")
    parser.add_argument("root_dir", type=Path, help="Directory containing strategy subfolders")
    parser.add_argument("--magnet", default="Magnet", help="Name of the Magnet strategy directory")
    args = parser.parse_args()

    runs = load_runs(args.root_dir)
    print_comparisons(runs, args.magnet)


if __name__ == "__main__":
    main()
