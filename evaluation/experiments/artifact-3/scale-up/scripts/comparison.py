#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator
import numpy as np
import os
import glob
import argparse

import json
import re
from pathlib import Path

# --- STYLE CONFIGURATION ---
COLORBLIND_COLORS = [
    '#0072b2', '#d55e00', '#009e73', '#e69f00', 
    '#cc79a7', '#56b4e9', '#f0e442', '#000000'
]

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

# --- DATA LOADING ---
def load_all_results(root_dir):
    summary_dfs = []
    gpu_dfs = []
    
    if not os.path.isdir(root_dir):
        raise NotADirectoryError(f"Directory {root_dir} not found.")

    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path): continue

        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path) or not completed_run(run_path): continue

            # Load summary.csv
            summary_file = os.path.join(run_path, "summary.csv")
            if os.path.isfile(summary_file):
                try:
                    df_s = pd.read_csv(summary_file)
                    df_s['Strategy'] = SCALING_ALIASES.get(strategy, strategy)
                    df_s['Run'] = run_job
                    df_s['RunPath'] = run_path
                    summary_dfs.append(df_s)
                except Exception as e:
                    print(f"Warning: Could not load {summary_file}: {e}")
            else:
                print(f"Warning: summary.csv not found in {run_path}")
            
            # Load gpu_metrics_*.csv (For the 4 GPUs)
            gpu_files = glob.glob(os.path.join(run_path, "gpu_metrics_*.csv"))
            for gpu_file in gpu_files:
                try:
                    df_g = pd.read_csv(gpu_file)
                    df_g['Strategy'] = SCALING_ALIASES.get(strategy, strategy)
                    df_g['Run'] = run_job
                    
                    # Extract GPU ID from filename (e.g., gpu_metrics_0.csv -> 0)
                    base_name = os.path.basename(gpu_file)
                    gpu_id = base_name.replace("gpu_metrics_", "").replace(".csv", "")
                    df_g['GPU_ID'] = str(gpu_id)
                    
                    gpu_dfs.append(df_g)
                except Exception as e:
                    print(f"Warning: Could not load {gpu_file}: {e}")

    if not summary_dfs:
        raise ValueError(f"No summary.csv file found in {root_dir}.")
    
    df_summary = pd.concat(summary_dfs, ignore_index=True)
    df_gpu = pd.concat(gpu_dfs, ignore_index=True) if gpu_dfs else pd.DataFrame()
    
    return df_summary, df_gpu

# --- LOAD BALANCE RATIO ---

def load_requests_data(root_dir):
    """Load all requests.csv files from strategy/job subdirectories."""
    records = []
    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue
        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path) or not completed_run(run_path):
                continue
            req_file = os.path.join(run_path, "requests.csv")
            if os.path.isfile(req_file):
                try:
                    df = pd.read_csv(req_file)
                    df['Strategy'] = SCALING_ALIASES.get(strategy, strategy)
                    df['Run'] = run_job
                    records.append(df)
                except Exception as e:
                    print(f"Warning: Could not load {req_file}: {e}")
    if not records:
        print("Warning: No requests.csv files found.")
        return pd.DataFrame()
    return pd.concat(records, ignore_index=True)


def bootstrap_interval(values, statistic, rng):
    if len(values) < 2:
        return None
    samples = rng.choice(values, size=(50_000, len(values)), replace=True)
    return np.quantile(statistic(samples, axis=1), [0.025, 0.975])


def cache_hit_statistics(runs):
    rng = np.random.default_rng(42)
    stats = {}
    for strategy, group in runs.groupby("Strategy"):
        values = np.sort(group["cache_hit_pct"].dropna().to_numpy())
        if not len(values):
            continue
        interval = bootstrap_interval(values, np.median, rng)
        stats[strategy] = (values, np.median(values), interval)
    return stats


def print_cache_hit_summary(cache_stats, strategies):
    print("\nKV-cache hit across runs (median and 95% percentile bootstrap CI)")
    for strategy in strategies:
        if strategy not in cache_stats:
            print(f"{strategy_label(strategy)}: N/A")
            continue
        values, median, interval = cache_stats[strategy]
        ci = "N/A" if interval is None else f"[{interval[0]:.2f}%, {interval[1]:.2f}%]"
        print(f"{strategy_label(strategy)}: {median:.2f}%, 95% CI {ci} (n={len(values)})")


def plot_ecdf_with_cache(requests, cache_stats, strategies, color_map, output_path):
    fig = plt.figure(figsize=(3.56, 2.33))
    grid = fig.add_gridspec(2, 2, left=0.10, right=0.98, bottom=0.16, top=0.965,
                            height_ratios=(1, 1.02), wspace=0.12, hspace=0.35)
    ax_ttft = fig.add_subplot(grid[0, 0])
    ax_lat = fig.add_subplot(grid[0, 1])
    ax_cache = fig.add_subplot(grid[1, :])
    groups = dict(tuple(requests.groupby("Strategy"))) if not requests.empty else {}
    for ax, col, xlabel, linthresh in (
        (ax_ttft, "ttft_ms", "TTFT (s)", 0.01),
        (ax_lat, "latency_ms", "Latency (s)", 0.1),
    ):
        for strategy in strategies:
            if strategy not in groups:
                continue
            x = np.sort(groups[strategy][col].dropna().to_numpy() / 1000)
            if len(x):
                ax.plot(x, np.arange(1, len(x) + 1) / len(x), color=color_map[strategy], lw=0.8)
        ax.set_xscale("symlog", linthresh=linthresh, linscale=0.25)
        ax.set_xlim(left=0)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}" if value else ""))
        ax.set(xlabel=xlabel, ylim=(0, 1), yticks=[0, 0.5, 1])
    ax_ttft.set_ylabel("CDF")
    ax_lat.tick_params(labelleft=False)

    for i, strategy in enumerate(strategies):
        if strategy not in cache_stats:
            continue
        values, _, _ = cache_stats[strategy]
        color = color_map[strategy]
        ax_cache.boxplot(values, positions=[i], widths=0.62, whis=1.5, showmeans=True,
                         orientation="horizontal",
                         patch_artist=True, manage_ticks=False,
                         boxprops={"facecolor": color, "edgecolor": color},
                         whiskerprops={"linewidth": 0.45},
                         capprops={"linewidth": 0.45},
                         medianprops={"color": "#c62828", "linewidth": 0.8},
                         meanprops={"marker": "D", "markersize": 2, "markerfacecolor": "white",
                                    "markeredgecolor": "black", "markeredgewidth": 0.5},
                         flierprops={"marker": "o", "markersize": 2, "markeredgecolor": color})
    if not cache_stats:
        ax_cache.text(0.5, 0.5, "N/A", transform=ax_cache.transAxes, ha="center", va="center")
    ax_cache.set(xlabel="Cache hit ratio (%)", yticks=[], ylim=(len(strategies) - 0.5, -0.5))
    ax_cache.margins(x=0.04)
    ax_cache.xaxis.set_major_locator(MaxNLocator(nbins=7, integer=True))
    ax_cache.set_axisbelow(True)
    ax_cache.grid(True, axis="x", ls="--", lw=0.5, alpha=0.7)

    for ax in (ax_ttft, ax_lat):
        ax.grid(True, axis="y", ls="--", lw=0.5, alpha=0.7)
    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, [strategy_label(s) for s in strategies], loc="lower center",
               bbox_to_anchor=(0.5, 0.012), ncol=len(strategies), frameon=False,
               columnspacing=0.8, handlelength=1.35, handletextpad=0.45,
               borderaxespad=0, borderpad=0)
    fig.savefig(output_path)
    plt.close(fig)


def load_metrics_for_lbr(root_dir):
    """Aggregate requests, prompt/completion tokens and cache coverage per server."""
    records = []
    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue
        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path) or not completed_run(run_path):
                continue
            for server_id in range(1, 5):
                metrics_dir = os.path.join(run_path, f"metrics_{server_id}")
                if not os.path.isdir(metrics_dir):
                    continue
                total_rows = 0
                prompt_tokens = 0
                completion_tokens = 0
                cached_tokens = cache_prompt_tokens = cache_requests = 0
                first_arrival = np.inf
                last_completion = -np.inf
                timed_requests = 0
                for csv_file in glob.glob(os.path.join(metrics_dir, "*.csv")):
                    try:
                        df = pd.read_csv(csv_file)
                        total_rows += len(df)
                        if 'prompt_tokens' in df.columns:
                            prompt_tokens += df['prompt_tokens'].sum()
                        if 'completion_tokens' in df.columns:
                            completion_tokens += df['completion_tokens'].sum()
                        if {'timestamp', 'e2e_latency'}.issubset(df.columns):
                            arrival = pd.to_numeric(df['timestamp'], errors='coerce')
                            elapsed = pd.to_numeric(df['e2e_latency'], errors='coerce')
                            completion = arrival + elapsed
                            valid_times = arrival.gt(0) & elapsed.ge(0) & np.isfinite(completion)
                            if valid_times.any():
                                first_arrival = min(first_arrival, arrival[valid_times].min())
                                last_completion = max(last_completion, completion[valid_times].max())
                                timed_requests += int(valid_times.sum())
                        if {'prompt_tokens', 'cached_tokens'}.issubset(df.columns):
                            prompt = pd.to_numeric(df['prompt_tokens'], errors='coerce')
                            cached = pd.to_numeric(df['cached_tokens'], errors='coerce')
                            valid = prompt.gt(0) & cached.ge(0) & cached.le(prompt)
                            cached_tokens += cached[valid].sum()
                            cache_prompt_tokens += prompt[valid].sum()
                            cache_requests += valid.sum()
                    except Exception as e:
                        print(f"Warning: Could not load {csv_file}: {e}")
                if total_rows > 0:
                    records.append({
                        'Strategy': SCALING_ALIASES.get(strategy, strategy),
                        'Run': run_job,
                        'Server': server_id,
                        'RequestCount': total_rows,
                        'PromptTokens': prompt_tokens,
                        'CompletionTokens': completion_tokens,
                        'CachedTokens': cached_tokens,
                        'CachePromptTokens': cache_prompt_tokens,
                        'CacheRequests': cache_requests,
                        'FirstArrival': first_arrival,
                        'LastCompletion': last_completion,
                        'TimedRequests': timed_requests,
                    })
    if not records:
        print("Warning: No metrics_N/ directories with CSV data found.")
        return pd.DataFrame()
    return pd.DataFrame(records)


def compute_lbr(lbr_data):
    """LBR = max_load / mean_load across servers per (Strategy, Run).

    Computes LBR for requests, prompt tokens, completion tokens, and total tokens.
    LBR = 1.0 means perfect balance; higher means more skew.
    """
    records = []
    for (strat, run), group in lbr_data.groupby(['Strategy', 'Run']):
        def _lbr(col):
            vals = group[col]
            return vals.max() / vals.mean() if vals.mean() > 0 else np.nan

        records.append({
            'Strategy': strat,
            'Run': run,
            'LBR_requests':    _lbr('RequestCount'),
            'LBR_prompt':      _lbr('PromptTokens') if 'PromptTokens' in group else np.nan,
            'LBR_completion':  _lbr('CompletionTokens') if 'CompletionTokens' in group else np.nan,
            'LBR_total':       (group['PromptTokens'] + group['CompletionTokens']).max() /
                               (group['PromptTokens'] + group['CompletionTokens']).mean()
                               if 'PromptTokens' in group and
                                  (group['PromptTokens'] + group['CompletionTokens']).mean() > 0
                               else np.nan,
        })
    return pd.DataFrame(records)


def print_load_ratio(lbr_df):
    strategies = sorted(lbr_df['Strategy'].unique())
    print("\nLoad Imbalance Ratio (LIR = max / mean, 1.0 = perfect):")
    header = f"  {'Strategy':<30} {'Requests':>10} {'Prompt tok':>12} {'Compl tok':>12} {'Total tok':>12}"
    print(header)
    print("  " + "-" * (len(header) - 2))
    for strat in strategies:
        row = lbr_df[lbr_df['Strategy'] == strat]
        def _fmt(col):
            v = row[col].dropna().values
            if len(v) == 0: return "  N/A"
            m = v.mean()
            e = v.std(ddof=1) if len(v) > 1 else 0.0
            return f"{m:.3f}±{e:.3f}"
        print(f"  {strat:<30} {_fmt('LBR_requests'):>10} {_fmt('LBR_prompt'):>12} {_fmt('LBR_completion'):>12} {_fmt('LBR_total'):>12}")


# --- INSTANCE TIMELINE ---

def load_metrics_timeline(root_dir, max_servers=4):
    """Load per-instance metrics CSVs and return a DataFrame with normalized time.

    Columns: Strategy, Run, Server, timestamp, queue_time, processing_time,
             e2e_latency, prefill, prompt_tokens, completion_tokens
    """
    records = []
    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue
        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path) or not completed_run(run_path):
                continue
            for server_id in range(1, max_servers + 1):
                metrics_dir = os.path.join(run_path, f"metrics_{server_id}")
                if not os.path.isdir(metrics_dir):
                    continue
                for csv_file in glob.glob(os.path.join(metrics_dir, "*.csv")):
                    try:
                        df = pd.read_csv(csv_file)
                        if 'timestamp' not in df.columns:
                            continue
                        df['Strategy'] = SCALING_ALIASES.get(strategy, strategy)
                        df['Run'] = run_job
                        df['Server'] = server_id
                        records.append(df)
                    except Exception as e:
                        print(f"Warning: Could not load {csv_file}: {e}")
    if not records:
        return pd.DataFrame()
    df_all = pd.concat(records, ignore_index=True)
    # Normalize timestamp to seconds from start of each (Strategy, Run) pair
    t0 = df_all.groupby(['Strategy', 'Run'])['timestamp'].transform('min')
    df_all['time_s'] = df_all['timestamp'] - t0
    return df_all


def plot_instance_timeline(timeline_df, events, strategies, runs_by_strategy, output_prefix):
    """For each run index, create a timeline plot with one subplot per strategy.

    Each subplot shows request rate (req/s) over time for every server instance,
    plus a secondary y-axis with mean e2e latency per bin.
    """
    n_runs = max(len(v) for v in runs_by_strategy.values()) if runs_by_strategy else 0
    if n_runs == 0 or timeline_df.empty:
        print("  -> Skipping instance timeline plots (no data).")
        return

    server_colors = COLORBLIND_COLORS
    event_groups = dict(tuple(events.groupby(RUN_KEYS)))

    for run_idx in range(n_runs):
        plotted = [strat for strat in strategies if run_idx < len(runs_by_strategy.get(strat, []))]
        n_strats = len(plotted)
        fig, axes = plt.subplots(n_strats, 1,
                                 figsize=(3.5, 1.4 * n_strats),
                                 squeeze=False)

        for row_i, strat in enumerate(plotted):
            ax = axes[row_i, 0]
            ax2 = ax.twinx()

            run_key = runs_by_strategy[strat][run_idx]
            df_run = timeline_df[
                (timeline_df['Strategy'] == strat) &
                (timeline_df['Run'] == run_key)
            ]

            if df_run.empty:
                ax.set_title(f"{strat}  (no data)")
                continue

            t_max = df_run['time_s'].max()
            bins = np.arange(0, t_max + TIMELINE_BIN_S, TIMELINE_BIN_S)
            bin_centers = (bins[:-1] + bins[1:]) / 2

            servers = sorted(df_run['Server'].unique())
            for j, srv in enumerate(servers):
                df_srv = df_run[df_run['Server'] == srv]
                counts, _ = np.histogram(df_srv['time_s'], bins=bins)
                rate = counts / TIMELINE_BIN_S
                rate_masked = np.where(rate > 0, rate, np.nan)

                col = server_colors[j % len(server_colors)]
                ax.plot(bin_centers, rate_masked, ls=':', color=col,
                        lw=1.0, label=f"S{srv} req/s")

                # Mean latency per bin (secondary axis)
                lat_vals = []
                for k in range(len(bins) - 1):
                    mask = (df_srv['time_s'] >= bins[k]) & (df_srv['time_s'] < bins[k + 1])
                    lat_vals.append(df_srv.loc[mask, 'e2e_latency'].mean() * 1000
                                    if mask.any() else np.nan)
                ax2.plot(bin_centers, lat_vals, ls='-', color=col,
                         lw=0.7, label=f"S{srv} lat")

            if (strat, run_key) in event_groups:
                t0 = df_run["timestamp"].min()
                for _, event in event_groups[strat, run_key].iterrows():
                    direction = event["Direction"]
                    server = int(event["After"] if direction == "UP" else event["Before"])
                    offset = pd.Timestamp(event["Time UTC"]).timestamp() - t0
                    ax.plot(offset, 0, marker=EVENT_MARKERS[direction], color=server_colors[server - 1],
                            markeredgecolor="black", markeredgewidth=0.4, linestyle="none", zorder=5,
                            label=EVENT_LABELS[direction])

            ax.set_title(strategy_label(strat), fontsize=6)
            ax.set_ylabel("Req/s", fontsize=6)
            ax2.set_ylabel("Latency (ms)", fontsize=6, color='#555555')
            ax2.tick_params(axis='y', labelcolor='#555555', labelsize=5)
            ax.grid(True, ls='--', lw=0.4, alpha=0.6)

            if row_i == n_strats - 1:
                ax.set_xlabel("Time (s)", fontsize=6)

        legend = {}
        for ax in fig.axes:
            handles, labels = ax.get_legend_handles_labels()
            legend.update(zip(labels, handles))
        for direction, label in EVENT_LABELS.items():
            if label in legend:
                legend[label] = Line2D([], [], marker=EVENT_MARKERS[direction], color='black', linestyle='none')
        if legend:
            fig.legend(legend.values(), legend.keys(), loc='lower center',
                       ncol=(len(legend) + 1) // 2, fontsize=6.5, frameon=False)
        fig.tight_layout(rect=[0, 0.4 / fig.get_figheight(), 1, 1], h_pad=0.8)
        out_path = f"{output_prefix}_instance_timeline_run{run_idx + 1}.pdf"
        fig.savefig(out_path, bbox_inches='tight')
        plt.close()
        print(f"  -> Saved instance timeline: {out_path}")


# --- PLOTTING ---
def analyze_directory(root_dir, output_prefix):
    print(f"Loading and processing data from {root_dir}...")
    df_summary, df_gpu = load_all_results(root_dir)

    # Sort by strategy
    df_summary = df_summary.sort_values('Strategy').reset_index(drop=True)
    strategies = sorted(df_summary['Strategy'].unique(), key=lambda s: (
        0 if s in SERVERFUL_STRATEGIES else 1,
        list(SENSITIVITY_ORDER).index(s) if s in SENSITIVITY_ORDER else len(SENSITIVITY_ORDER),
        s,
    ))

    # Color mapping for strategies (used in summary plots)
    color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategies)}

    # Load LBR data
    print("Loading per-server metrics for LBR...")
    lbr_data = load_metrics_for_lbr(root_dir)
    lbr_df = compute_lbr(lbr_data) if not lbr_data.empty else pd.DataFrame()
    x_positions = np.arange(len(strategies))

    # Aggregate performance metrics across runs: mean ± std(ddof=1) per strategy.
    # Sum request counts for the coverage figures in the summary table.
    perf_cols = ['rps', 'tokens_per_s', 'latency_mean_ms', 'ttft_mean_ms', 'tpot_mean_ms']
    summary_agg = df_summary.groupby('Strategy')[perf_cols].agg(['mean', 'std']).reset_index()
    summary_agg.columns = ['Strategy'] + [f'{m}_{s}' for m, s in summary_agg.columns[1:]]
    for col in summary_agg.columns:
        if col.endswith('_std'):
            summary_agg[col] = summary_agg[col].fillna(0.0)
    const_cols = df_summary.groupby('Strategy')[['n_total', 'n_success']].sum().reset_index()
    summary_agg = summary_agg.merge(const_cols, on='Strategy')

    def style_ax(ax, x_pos, x_labels, yl, t, is_bar=True):
        ax.set_title(t)
        ax.set_ylabel(yl)
        if is_bar:
            ax.set_xticks(x_pos)
            ax.set_xticklabels(['' for _ in x_labels])
        ax.grid(True, ls='--', lw=0.5, alpha=0.7)

    # LIR, latency, TTFT and TPOT share the ChatAlpaca figure layout.
    fig = plt.figure(figsize=(3.5, 0.95))
    width = fig.get_figwidth()
    left = 0.16
    gaps = [0.24, 0.18, 0.24]
    panel_width = (width - left - 0.02 - sum(gaps)) / 4
    axes = []
    for gap in [*gaps, 0]:
        axes.append(fig.add_axes([left / width, 0.06, panel_width / width, 0.74]))
        left += panel_width + gap
    ax_lb, ax_l, ax_tt, ax_tp = axes

    plot_cfg = [
        (ax_l, 'latency_mean_ms', 'Time (s)', 'Latency'),
        (ax_tt, 'ttft_mean_ms', '', 'TTFT'),
        (ax_tp, 'tpot_mean_ms', '', 'TPOT'),
    ]
    for ax, metric, ylabel, title in plot_cfg:
        for i, strat in enumerate(strategies):
            row = summary_agg.loc[summary_agg['Strategy'] == strat].iloc[0]
            ax.bar(i, row[f'{metric}_mean'] / 1000, width=0.6, color=color_map[strat],
                   yerr=row[f'{metric}_std'] / 1000, capsize=1.5, error_kw={'lw': 0.8})
        style_ax(ax, x_positions, strategies, ylabel, title)

    if not lbr_df.empty:
        for i, strat in enumerate(strategies):
            vals = lbr_df.loc[lbr_df['Strategy'] == strat, 'LBR_total'].dropna()
            if not vals.empty:
                err = vals.std(ddof=1) if len(vals) > 1 else None
                ax_lb.bar(i, vals.mean(), width=0.6, color=color_map[strat], yerr=err,
                          capsize=1.5, error_kw={'lw': 0.8})
        ax_lb.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
        style_ax(ax_lb, x_positions, strategies, '', 'LIR')
    else:
        ax_lb.axis('off')

    for ax in axes:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 5, 10]))
    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, [strategy_label(s) for s in strategies], loc='lower center',
               bbox_to_anchor=(0.5, -0.38), ncol=(len(strategies) + 1) // 2, frameon=False)
    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf', bbox_inches='tight')
    plt.close()

    print("Loading requests for scheduled metrics...")
    requests_df = load_requests_data(root_dir)
    request_groups = {}
    if not requests_df.empty:
        request_groups = dict(tuple(requests_df.groupby(['Strategy', 'Run'])))
    scheduled_runs = []
    for (strategy, run), summary in df_summary.groupby(['Strategy', 'Run']):
        metrics = {}
        if len(summary) == 1:
            row = summary.iloc[0]
            requests = request_groups.get((strategy, run), pd.DataFrame())
            metrics = scheduled_run_metrics(requests, row['n_total'], row['n_success'])
        scheduled_runs.append({'Strategy': strategy, 'Run': run, **metrics})
    scheduled_runs = pd.DataFrame(scheduled_runs)
    run_metrics, gpu_runs, events, timelines = collect_metrics(
        df_summary, df_gpu, lbr_data, scheduled_runs,
    )
    cache_stats = cache_hit_statistics(run_metrics)
    if not requests_df.empty or cache_stats:
        plot_ecdf_with_cache(requests_df, cache_stats, strategies, color_map, f"{output_prefix}_ecdf.pdf")
    gpu_agg = summarize(gpu_runs, ['Strategy', 'GPU_ID'], ['GPU', 'memUsed', 'memReserved'])

    timeline_strategies = [s for s in strategies if s not in SERVERFUL_STRATEGIES]
    if timeline_strategies:
        print("Loading per-instance metrics for timeline plots...")
        timeline_df = load_metrics_timeline(root_dir)
        runs_by_strategy = {
            strat: sorted(df_summary.loc[df_summary['Strategy'] == strat, 'Run'].unique())
            for strat in timeline_strategies
        }
        plot_instance_timeline(timeline_df, events, timeline_strategies, runs_by_strategy, output_prefix)

    # --- PRINT GLOBAL SUMMARIES ---
    print(f"\n{'#'*105}\nTEST SUMMARY METRICS\n{'#'*105}")
    print(f"{'Strategy':<15} | {'RPS (mean±std)':<14} | {'TTFT ms (mean±std)':<14} | {'Latency ms (mean±std)':<16} | {'Success Ratio':<20} | {'GPU Util (Per Device)':<25} | {'KV-cache hit ratio'}")
    print("-" * 105)
    
    # Prepare a dictionary to print the average utilization for each GPU to the screen
    gpu_intervals = mean_bootstrap_intervals(gpu_runs, ['Strategy', 'GPU_ID'], 'GPU')
    gpu_stats = {}
    if not gpu_agg.empty:
        agg = gpu_agg
        for strat in agg['Strategy'].unique():
            strat_data = agg[agg['Strategy'] == strat].sort_values('GPU_ID')
            utils = []
            for _, row in strat_data.iterrows():
                device = row['GPU_ID']
                mean, n = row['GPU_mean'], row['GPU_count']
                ci = format_bootstrap_ci(gpu_intervals[(strat, device)], digits=1)
                utils.append(f"GPU {device}: {mean:.1f}% (n={n}, {ci})")
            gpu_stats[strat] = "[" + ", ".join(utils) + "]"
            
    n_runs_per_strat = df_summary.groupby('Strategy').size().to_dict()
    for _, row in summary_agg.iterrows():
        strat = row['Strategy']
        rps_str  = f"{row['rps_mean']:.2f}±{row['rps_std']:.2f}"
        ttft_str = f"{row['ttft_mean_ms_mean']:.2f}±{row['ttft_mean_ms_std']:.2f}"
        lat_str  = f"{row['latency_mean_ms_mean']:.2f}±{row['latency_mean_ms_std']:.2f}"
        n_tot  = int(row['n_total'])
        n_succ = int(row['n_success'])
        success_ratio = run_metrics.loc[run_metrics['Strategy'] == strat, 'success_pct'].mean()
        n_runs = n_runs_per_strat.get(strat, 1)
        gpu_util_str = gpu_stats.get(strat, "N/A")
        cache = cache_stats.get(strat)
        cache_text = "N/A"
        if cache:
            values, _, _ = cache
            sd_text = f" ± {values.std(ddof=1):.2f}" if len(values) > 1 else " (SD N/A)"
            cache_text = f"{values.mean():.2f}%{sd_text}"
        print(f"{strat:<15} | {rps_str:<14} | {ttft_str:<14} | {lat_str:<16} | {success_ratio:>5.2f}% ({n_succ}/{n_tot}) [n={n_runs}] | {gpu_util_str:<25} | {cache_text}")

    if not lbr_df.empty:
        print(f"\n{'#'*105}\nLOAD IMBALANCE RATIO  (LIR = max / mean across servers, 1.0 = perfect)\n{'#'*105}")
        # Per-server breakdown for the last available run of each strategy
        for strat in sorted(lbr_df['Strategy'].unique()):
            last_run = lbr_data[lbr_data['Strategy'] == strat]['Run'].max()
            srv = lbr_data[(lbr_data['Strategy'] == strat) & (lbr_data['Run'] == last_run)].sort_values('Server')
            parts = []
            for _, r in srv.iterrows():
                total_tok = int(r.get('PromptTokens', 0) + r.get('CompletionTokens', 0))
                parts.append(f"S{int(r['Server'])}: reqs={int(r['RequestCount'])} tok={total_tok}")
            print(f"\n  {strat}")
            print(f"    per-server (last run): {', '.join(parts)}")
        print()
        print_load_ratio(lbr_df)

    print_request_percentiles(requests_df, strategies)
    print_scheduled_summary(scheduled_runs)
    print_cache_hit_summary(cache_stats, strategies)
    write_scaling_outputs(run_metrics, gpu_runs, events, timelines, request_groups, color_map, output_prefix)


def print_request_percentiles(requests, strategies):
    if requests.empty:
        return
    print("\nPER-REQUEST PERCENTILES (pooled across runs, as in the ECDFs)")
    print(f"{'Strategy':<12} | {'Metric':<12} | {'Samples':>8} | {'p50':>8} | {'p90':>8} | {'p99':>8}")
    groups = requests.groupby("Strategy")
    for strategy in strategies:
        if strategy not in groups.indices:
            continue
        group = groups.get_group(strategy)
        for column, label in (("ttft_ms", "TTFT (ms)"), ("latency_ms", "Latency (ms)")):
            values = group[column].dropna()
            percentiles = values.quantile([0.50, 0.90, 0.99])
            fields = " | ".join(f"{value:>8.1f}" if pd.notna(value) else f"{'N/A':>8}"
                                for value in percentiles)
            print(f"{strategy_label(strategy):<12} | {label:<12} | {len(values):>8} | {fields}")


def scheduled_run_metrics(requests, n_total, n_success):
    columns = ['latency_ms', 'send_delay_ms', 'ttft_ms']
    if len(requests) != n_total or not set(columns + ['error']).issubset(requests):
        return {}
    ok = requests.loc[requests['error'].isna(), columns]
    if ok.empty or len(ok) != n_success:
        return {}

    values = ok.apply(pd.to_numeric, errors='coerce')
    values = values.where(np.isfinite(values) & values.ge(0))
    delay = values['send_delay_ms']
    latency = values['latency_ms'] + delay
    ttft = (values['ttft_ms'] + delay)[ok['ttft_ms'].notna()]
    return {
        'scheduled_latency_s': latency.mean() / 1000 if latency.notna().all() else np.nan,
        'dispatch_delay_ms': delay.mean() if delay.notna().all() else np.nan,
        'scheduled_ttft_ms': ttft.mean() if ttft.notna().all() else np.nan,
    }


def print_scheduled_summary(runs):
    labels = {
        'scheduled_latency_s': 'Latency from scheduled arrival (s)',
        'dispatch_delay_ms': 'Dispatch delay (ms)',
        'scheduled_ttft_ms': 'TTFT from scheduled arrival (ms)',
    }
    rows = [['Strategy', *labels.values()]]
    for strategy, group in runs.groupby('Strategy'):
        row = [strategy]
        for column in labels:
            values = group.get(column, pd.Series(dtype=float)).dropna()
            text = f"{values.mean():.4f}" if not values.empty else "N/A"
            if len(values) > 1:
                text += f" ± {values.std(ddof=1):.4f}"
            if 0 < len(values) < len(group):
                text += f" ({len(values)}/{len(group)} runs)"
            row.append(text)
        rows.append(row)

    widths = [max(map(len, column)) for column in zip(*rows)]
    print("\nScheduled-arrival metrics")
    for row in (rows[0], ['-' * width for width in widths], *rows[1:]):
        print(f"{row[0]:<{widths[0]}} | " + " | ".join(
            f"{value:>{width}}" for value, width in zip(row[1:], widths[1:])
        ))


# --- SCALING AND BENCHMARK GPU METRICS ---

GPU_METRICS = ["GPU", "memUsed", "memReserved"]
RUN_KEYS = ["Strategy", "Run"]
SENSITIVITY_ORDER = {
    "magnet_scaling_u100": "U100",
    "magnet_scaling_u200": "U200",
    "magnet_scaling_u400": "U400",
    "magnet_scaling_d20": "D20",
    "magnet_scaling_d80": "D80",
}
SCALING_ALIASES = {
    "magnet_scaling": "magnet_scaling_u200",
    **{label: strategy for strategy, label in SENSITIVITY_ORDER.items()},
}
SERVERFUL_STRATEGIES = {"Serverful", "Magnet", "magnet_fixed", "magnet_lp_0.01", "fixed_pool"}
TIMELINE_BIN_S = 10
SCALING_FIGURE_WIDTH = 3.66  # Match the saved TTFT/latency comparison width.
EVENT_MARKERS = {"UP": "^", "DOWN": "v"}
EVENT_LABELS = {"UP": "Scale-up", "DOWN": "Scale-down"}
FIXED_COUNTS = {"Serverful": 4, "Magnet": 4, "magnet_fixed": 4, "magnet_lp_0.01": 4,
                "fixed_pool": 4, "Single Instance": 1, "magnet_single": 1, "single": 1}
INIT = re.compile(r"AppState initialized: (\d+) total backends, (\d+) initially active, scaling=(true|false)")
SCALING_CONFIG = re.compile(r"magnet_bin\]\s+scaling: enabled, scale_up=(\d+), scale_down_threshold=([\d.]+),")
EVENT = re.compile(r"^\[(\S+).*?Scaling (UP|DOWN): (\d+) -> (\d+) active backends")


def strategy_label(strategy):
    if strategy in SERVERFUL_STRATEGIES:
        return "Serverful"
    return SENSITIVITY_ORDER.get(strategy, strategy)


def completed_run(path):
    path = Path(path)
    status = path / "launcher-exit-code"
    if status.is_file():
        return status.read_text().strip() == "0"
    return (path / "summary.csv").is_file()


def replay_bounds(path, duration_s):
    # The unchanged load generator reports monotonic elapsed time to 1 ms.
    # Its actual replay start lies between client launch and client exit minus
    # elapsed time. The intersection excludes setup and teardown for any t0.
    window = pd.read_csv(path / "benchmark-window.csv").iloc[0]
    launch = float(window["client_start_epoch_s"])
    finish = float(window["client_end_epoch_s"])
    latest_start = finish - duration_s + 0.001
    earliest_end = launch + duration_s - 0.001
    if not launch <= latest_start < earliest_end <= finish:
        raise ValueError("Invalid benchmark window or empty guaranteed replay interval")
    return launch, finish, latest_start, earliest_end


def router_run_config(log_path):
    thresholds = None
    with log_path.open() as log:
        for line in log:
            if match := SCALING_CONFIG.search(line):
                thresholds = match.groups()
            elif match := INIT.search(line):
                total, initial, enabled = match.groups()
                break
        else:
            raise ValueError("Missing router initialization")
    if enabled != "true" or thresholds is None:
        raise ValueError("Missing scaling configuration in router log")
    up, down = thresholds
    return {
        "serving_devices": int(total), "initial_active": int(initial),
        "scaling_enabled": True, "scale_up_threshold": int(up),
        "scale_down_absolute": int(up) * float(down),
    }


def router_steps(path, log_path, metadata, bounds, duration_s):
    """Read routing state transitions in logged order and validate final state."""
    launch, finish, latest_start, _ = bounds
    start = (launch + latest_start) / 2
    count = metadata["initial_active"]
    times, active, events = [0.0], [count], []
    initialization = []
    previous_time = -np.inf
    previous_transition = None

    with log_path.open() as log:
        for line in log:
            if match := INIT.search(line):
                total, initial, enabled = match.groups()
                initialization.append((int(total), int(initial), enabled == "true"))
            if "Scaling UP:" not in line and "Scaling DOWN:" not in line:
                continue
            match = EVENT.search(line)
            if match is None:
                raise ValueError("Malformed scaling event")
            timestamp, direction, before, after = match.groups()
            epoch = pd.Timestamp(timestamp).timestamp()
            before, after = int(before), int(after)
            if not np.floor(launch) <= epoch <= finish or epoch < previous_time:
                raise ValueError("Scaling event outside the benchmark or out of order")
            if not 1 <= after <= metadata["serving_devices"] or after - before != (1 if direction == "UP" else -1):
                raise ValueError("Invalid scaling transition")
            transition = (direction, before, after)
            if before != count:
                if after == count and transition == previous_transition:
                    continue
                raise ValueError("Discontinuous active-instance sequence")
            previous_time, previous_transition, count = epoch, transition, after
            offset = float(np.clip(epoch - start, 0, duration_s))
            times.append(offset)
            active.append(count)
            events.append((timestamp, offset, direction, before, after))

    expected = (metadata["serving_devices"], metadata["initial_active"], metadata["scaling_enabled"])
    final_count = json.loads((path / "magnet-metrics.json").read_text())["active_instances"]
    if initialization != [expected] or count != final_count:
        raise ValueError("Router log disagrees with initial configuration or final /metrics")
    times.append(duration_s)
    return times, active, events


def usagi_window(servers, expected_requests, device_count):
    if len(servers) != device_count:
        raise ValueError(f"Usagi metrics from {len(servers)}/{device_count} backends")
    valid = servers["TimedRequests"].sum()
    if valid != expected_requests or valid != servers["RequestCount"].sum():
        raise ValueError(f"Usagi timestamps for {valid}/{expected_requests} requests")
    first = servers["FirstArrival"].min()
    last = servers["LastCompletion"].max()
    if not np.isfinite(first) or not np.isfinite(last) or first >= last:
        raise ValueError("Invalid Usagi request interval")
    return first, last


def gpu_run_means(samples, window, run_label):
    if samples.empty:
        return []
    first, last = window
    result = []
    for device, gpu in samples.groupby("GPU_ID"):
        gpu = gpu.reindex(columns=["time", *GPU_METRICS]).apply(pd.to_numeric, errors="coerce")
        gpu = gpu.loc[np.isfinite(gpu).all(axis=1)]
        epoch = gpu["time"].to_numpy() / 1e9
        # The monitor samples at 1 Hz. Allow one sample of uncertainty at each edge.
        gaps = np.diff(epoch)
        within = (epoch[:-1] < last) & (epoch[1:] > first)
        selected = gpu.loc[(epoch >= first) & (epoch <= last), GPU_METRICS]
        if (selected.empty or epoch[0] > first + 1.5 or epoch[-1] < last - 1.5
                or (gaps <= 0).any() or (gaps[within] > 3).any()):
            print(f"Warning: {run_label}: GPU {device} does not cover the Usagi interval")
            continue
        result.append({"GPU_ID": device, "Samples": len(selected), **selected.mean().to_dict()})
    return result


def collect_metrics(summary, gpu_samples, servers, scheduled_runs):
    gpu_groups = dict(tuple(gpu_samples.groupby(RUN_KEYS))) if not gpu_samples.empty else {}
    cache_columns = ["CachedTokens", "CachePromptTokens", "CacheRequests"]
    cache = servers.groupby(RUN_KEYS)[cache_columns].sum().to_dict("index") if not servers.empty else {}
    server_groups = dict(tuple(servers.groupby(RUN_KEYS))) if not servers.empty else {}
    run_rows, gpu_rows, event_rows, timelines = [], [], [], {}
    for _, row in summary.iterrows():
        strategy, run = key = row["Strategy"], row["Run"]
        path = Path(row["RunPath"])
        duration = float(row["duration_s"])
        record = dict(zip(RUN_KEYS, key))
        record.update(row[["rps", "ttft_mean_ms", "latency_mean_ms", "duration_s"]].to_dict())
        record.update(
            success_pct=100 * row["n_success"] / row["n_total"] if row["n_total"] > 0 else np.nan,
            cache_hit_pct=np.nan, mean_active_instances=np.nan, active_instance_seconds=np.nan,
            scale_up_events=np.nan, scale_down_events=np.nan, start_uncertainty_s=np.nan,
            scale_up_threshold=np.nan, scale_down_absolute=np.nan, gpu_devices_covered=0,
            gpu_window_source=None, gpu_window_s=np.nan,
        )
        tokens = cache.get(key)
        expected = row.get("cache_metrics_requests", np.nan)
        if pd.isna(expected):
            expected = row["n_success"]
        cache_covered = tokens and tokens["CachePromptTokens"] > 0 and tokens["CacheRequests"] == expected
        if cache_covered:
            record["cache_hit_pct"] = 100 * tokens["CachedTokens"] / tokens["CachePromptTokens"]

        scaling = strategy == "Serverless" or strategy in SENSITIVITY_ORDER
        device_count = 4 if scaling else FIXED_COUNTS.get(strategy)
        if device_count is None:
            run_rows.append(record)
            continue

        try:
            if scaling:
                record["Experiment"] = strategy
                bounds = replay_bounds(path, duration)
                record["start_uncertainty_s"] = bounds[2] - bounds[0]
                log_path = path / "router.err"
                metadata = router_run_config(log_path)
                device_count = metadata["serving_devices"]
                record.update(scale_up_threshold=metadata["scale_up_threshold"],
                              scale_down_absolute=metadata["scale_down_absolute"])
                times, active, events = router_steps(path, log_path, metadata, bounds, duration)
            else:
                times, active, events = [0.0, duration], [device_count], []
            active_seconds = float(np.dot(np.diff(times), active))
            record.update(
                mean_active_instances=active_seconds / duration, active_instance_seconds=active_seconds,
                scale_up_events=sum(event[2] == "UP" for event in events),
                scale_down_events=sum(event[2] == "DOWN" for event in events),
            )
            timelines[key] = (times, active)
            event_rows.extend((*key, *event) for event in events)
        except (OSError, ValueError, KeyError, IndexError) as error:
            print(f"Warning: {strategy}/{run}: {error}")
        try:
            window = usagi_window(server_groups.get(key, pd.DataFrame()), expected, device_count)
            record["gpu_window_source"] = "Usagi request lifetime"
            record["gpu_window_s"] = window[1] - window[0]
            devices = gpu_run_means(gpu_groups.get(key, pd.DataFrame()), window, f"{strategy}/{run}")
            record["gpu_devices_covered"] = len(devices)
            if len(devices) != device_count:
                print(f"Warning: {strategy}/{run}: GPU coverage {len(devices)}/{device_count}")
            gpu_rows.extend({**dict(zip(RUN_KEYS, key)), **device} for device in devices)
        except ValueError as error:
            print(f"Warning: {strategy}/{run}: {error}")
        run_rows.append(record)

    runs = pd.DataFrame(run_rows).merge(scheduled_runs, on=RUN_KEYS, validate="one_to_one")
    gpu_runs = pd.DataFrame(gpu_rows, columns=[*RUN_KEYS, "GPU_ID", "Samples", *GPU_METRICS])
    events = pd.DataFrame(event_rows, columns=[*RUN_KEYS, "Time UTC", "Offset (s)", "Direction", "Before", "After"])
    return runs, gpu_runs, events, timelines


def summarize(frame, keys, columns):
    agg = frame.groupby(keys)[columns].agg(["mean", "std", "count"])
    agg.columns = [f"{metric}_{stat}" for metric, stat in agg.columns]
    return agg.reset_index()


def mean_bootstrap_intervals(frame, keys, column):
    rng = np.random.default_rng(42)
    return {
        key: bootstrap_interval(np.sort(group[column].dropna().to_numpy()), np.mean, rng)
        for key, group in frame.groupby(keys)
    }


def format_bootstrap_ci(interval, digits):
    if interval is None:
        return "95% bootstrap CI N/A"
    lower, upper = interval
    return f"95% bootstrap CI [{lower:.{digits}f}, {upper:.{digits}f}]"


def write_scaling_outputs(runs, gpu_runs, events, timelines, request_groups, color_map, output_prefix):
    metrics = ["rps", "ttft_mean_ms", "latency_mean_ms", "success_pct", "scheduled_latency_s",
               "scheduled_ttft_ms", "dispatch_delay_ms", "cache_hit_pct", "mean_active_instances",
               "active_instance_seconds", "scale_up_events", "scale_down_events"]
    runs = runs.reindex(columns=[*runs.columns, *[m for m in metrics if m not in runs]])
    aggregated = summarize(runs, ["Strategy"], metrics)
    gpu_agg = summarize(gpu_runs, ["Strategy", "GPU_ID"], GPU_METRICS)
    for name, frame in (
        ("scaling_runs", runs), ("scaling_summary", aggregated), ("scaling_events", events),
        ("gpu_runs", gpu_runs), ("gpu_summary", gpu_agg),
    ):
        frame.to_csv(f"{output_prefix}_{name}.csv", index=False)

    print("\nScaling and cache (mean ± sample SD; n is the number of available runs)")
    active_intervals = mean_bootstrap_intervals(runs, "Strategy", "mean_active_instances")
    for _, row in aggregated.iterrows():
        entries = []
        for metric in metrics[-5:]:
            n = row[f"{metric}_count"]
            mean, std = row[f"{metric}_mean"], row[f"{metric}_std"]
            entry = (f"{metric}={mean:.3f} ± {std:.3f} (n={n})" if n > 1 else
                     f"{metric}={mean:.3f} (n=1)" if n else f"{metric}=N/A")
            if metric == "mean_active_instances" and n:
                entry += f" ({format_bootstrap_ci(active_intervals[row['Strategy']], digits=3)})"
            entries.append(entry)
        print(f"{row['Strategy']}: {', '.join(entries)}")

    if "Experiment" not in runs:
        return
    sensitivity = runs[runs["Experiment"].isin(SENSITIVITY_ORDER)]
    if sensitivity.empty:
        return
    serverful = runs[runs["Strategy"] == "Serverful"]
    if serverful.empty:
        fixed = runs[runs["Strategy"].isin(SERVERFUL_STRATEGIES)]
        if fixed["Strategy"].nunique() == 1:
            serverful = fixed
    plot_sensitivity(sensitivity, serverful, output_prefix)
    plot_routing_timelines(sensitivity, timelines, request_groups, color_map, output_prefix)


def plot_sensitivity(runs, serverful, output_prefix):
    sweeps = [
        ("Scale-up", ("u100", "u200", "u400"), "s", COLORBLIND_COLORS[0], "none", 4.5),
        ("Scale-down", ("d20", "u200", "d80"), "o", COLORBLIND_COLORS[1], COLORBLIND_COLORS[1], 3),
    ]
    x = "mean_active_instances"
    labels = {"U100": (4, 1, "left"), "U200": (-4, 4, "right"), "U400": (4, -5, "left"),
              "D20": (3, 5, "left"), "D80": (4, 4, "left")}
    fig, axes = plt.subplots(1, 2, figsize=(SCALING_FIGURE_WIDTH, 1.52), sharex=True)
    for ax, metric, title in zip(axes, ("ttft_mean_ms", "latency_mean_ms"), ("TTFT", "Latency")):
        paired = runs.dropna(subset=[x, metric])
        groups = paired.groupby("Experiment")[[x, metric]]
        means, deviations = groups.mean(), groups.std()
        for name, configs, marker, color, face, size in sweeps:
            keys = [f"magnet_scaling_{c}" for c in configs if f"magnet_scaling_{c}" in means.index]
            if not keys:
                continue
            ax.plot(means.loc[keys, x], means.loc[keys, metric] / 1000, color=color)
            for i, key in enumerate(keys):
                mx, my = means.loc[key]
                sx, sy = deviations.loc[key]
                ax.errorbar(mx, my / 1000, xerr=sx if pd.notna(sx) else None,
                            yerr=sy / 1000 if pd.notna(sy) else None,
                            fmt=marker, markersize=size, markerfacecolor=face, color=color,
                            capsize=1.5, elinewidth=0.55, capthick=0.55,
                            label=name if i == 0 else None)
        for key, (mx, my) in means.iterrows():
            label = strategy_label(key)
            dx, dy, align = labels[label]
            ax.annotate(label, (mx, my / 1000), xytext=(dx, dy),
                        textcoords="offset points", ha=align, fontsize=5)
        reference = serverful[metric].dropna() / 1000
        if not reference.empty:
            ax.errorbar(4, reference.mean(), yerr=reference.std() if len(reference) > 1 else None,
                        fmt="D", color="black", markersize=3, capsize=1.5,
                        elinewidth=0.55, capthick=0.55, label="Serverful")
        ax.set_title(title)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.margins(x=0.13, y=0.14)
        ax.set_axisbelow(True)
        ax.grid(True, ls="--", lw=0.5, alpha=0.7)

    handles, legend_labels = axes[0].get_legend_handles_labels()
    axes[0].set_ylabel("Time (s)")
    fig.supxlabel("Mean active instances", y=0.15, fontsize=plt.rcParams["axes.labelsize"])
    fig.legend(handles, legend_labels, loc="lower center", bbox_to_anchor=(0.5, 0.035),
               ncol=3, columnspacing=0.7, handlelength=1, handletextpad=0.35,
               borderaxespad=0, borderpad=0)
    fig.subplots_adjust(left=0.07, right=0.98, bottom=0.31, top=0.87, wspace=0.22)
    fig.savefig(f"{output_prefix}_scaling_sensitivity.pdf")
    plt.close(fig)


def plot_routing_timelines(runs, timelines, request_groups, color_map, output_prefix):
    groups = {}
    for experiment in SENSITIVITY_ORDER:
        rows = runs.loc[runs["Experiment"] == experiment].sort_values("Run")
        keys = list(rows[RUN_KEYS].itertuples(index=False, name=None))
        keys = [key for key in keys if key in timelines and key in request_groups]
        if keys:
            groups[experiment] = keys
    if not groups:
        return

    line_width = plt.rcParams["lines.linewidth"]
    for i in range(max(map(len, groups.values()))):
        selected = {exp: keys[i] for exp, keys in groups.items() if i < len(keys)}
        fig, axes = plt.subplots(1 + len(selected), 1, sharex=True,
                                 figsize=(SCALING_FIGURE_WIDTH, 0.46 * len(selected) + 0.82),
                                 gridspec_kw={"height_ratios": [1.32] + [1] * len(selected)})
        end = max(timelines[key][0][-1] for key in selected.values())
        arrivals = request_groups[next(iter(selected.values()))]["scheduled_offset_s"].dropna()
        if not arrivals.empty:
            bins = np.arange(0, arrivals.max() + TIMELINE_BIN_S, TIMELINE_BIN_S)
            rates = np.histogram(arrivals, bins)[0] / TIMELINE_BIN_S
            axes[0].stairs(rates, bins, baseline=None, color="0.25", lw=line_width)
            axes[0].yaxis.set_major_locator(MaxNLocator(nbins=3))
            end = max(end, bins[-1])
        for ax, (experiment, key) in zip(axes[1:], selected.items()):
            times, counts = timelines[key]
            ax.stairs(counts, times, baseline=None, color=color_map[experiment], lw=line_width)
            ax.set(ylim=(0.55, 4.45), yticks=[1, 2, 3, 4])
            ax.text(0.99, 0.13, strategy_label(experiment), transform=ax.transAxes,
                    ha="right", va="bottom")

        axes[-1].set(xlabel="Time (s)", xlim=(0, end * 1.12))
        for ax in axes:
            ax.set_axisbelow(True)
            ax.grid(True, ls="--", lw=0.5, alpha=0.7)
        axes[-1].xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
        fig.subplots_adjust(left=0.116, right=0.985, bottom=0.097, top=0.976, hspace=0.08)
        arrival_panel = axes[0].get_position()
        active_top = axes[1].get_position().y1
        active_bottom = axes[-1].get_position().y0
        fig.text(0.035, (arrival_panel.y0 + arrival_panel.y1) / 2, "Arrivals\n(req/s)",
                 rotation=90, ha="center", va="center", multialignment="center")
        fig.text(0.035, (active_top + active_bottom) / 2, "Active instances",
                 rotation=90, ha="center", va="center")
        out_path = f"{output_prefix}_scaling_timeline_run{i + 1}.pdf"
        fig.savefig(out_path)
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Analyze summary logs and multi-GPU metrics")
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)
