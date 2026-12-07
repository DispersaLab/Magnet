#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.lines import Line2D
import numpy as np
import os
import glob
import argparse

import json
import re
from pathlib import Path

from matplotlib.backends.backend_pdf import PdfPages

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


def plot_ecdf_combined(requests_df, color_map, output_path):
    """Two stacked ECDF plots (TTFT and Latency) in a single figure."""
    strategies = sorted(requests_df['Strategy'].unique())
    base_w, _ = plt.rcParams['figure.figsize']
    fig, (ax_ttft, ax_lat) = plt.subplots(2, 1, figsize=(base_w, 2.2), sharex=False)

    for col, xlabel, ax in [
        ('ttft_ms',    'TTFT (s)',    ax_ttft),
        ('latency_ms', 'Latency (s)', ax_lat),
    ]:
        for strat in strategies:
            data = requests_df[requests_df['Strategy'] == strat][col].dropna().values / 1000.0
            if len(data) == 0:
                continue
            x = np.sort(data)
            y = np.arange(1, len(x) + 1) / len(x)
            ax.plot(x, y, color=color_map[strat], label=strat, lw=0.8)
        ax.set_xlabel(xlabel)
        ax.set_ylabel('CDF')
        ax.set_ylim(0, 1)
        ax.grid(True, ls='--', lw=0.5, alpha=0.7)

    fig.suptitle('ECDF — TTFT and Latency')

    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.00),
               ncol=min(4, len(strategies)), frameon=False)
    fig.tight_layout(rect=(0.05, 0.08, 1, 1), pad=0.4)
    fig.savefig(output_path)
    plt.close()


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


def plot_load_ratio(lbr_df, color_map, output_path):
    """2×2 summary plot (requests, prompt, completion, total tokens) + per-run plots."""
    strategies = sorted(lbr_df['Strategy'].unique())
    runs_by_strategy = {
        strat: sorted(lbr_df[lbr_df['Strategy'] == strat]['Run'].unique())
        for strat in strategies
    }
    n_runs = max(len(v) for v in runs_by_strategy.values()) if runs_by_strategy else 0
    base_path = output_path.replace('.pdf', '')
    x = np.arange(len(strategies))
    w = 0.6

    lbr_metrics = [
        ('LBR_requests',   'LIR Requests'),
        ('LBR_prompt',     'LIR Prompt tokens'),
        ('LBR_completion', 'LIR Completion tokens'),
        ('LBR_total',      'LIR Total tokens'),
    ]
    handles = [plt.Rectangle((0, 0), 1, 1, color=color_map[s]) for s in strategies]

    # Per-run plots (one 2×2 figure per run)
    for run_idx in range(n_runs):
        fig, axes = plt.subplots(2, 2, figsize=(7.0, 5.0))
        for ax, (col, title) in zip(axes.flat, lbr_metrics):
            for i, strat in enumerate(strategies):
                runs = runs_by_strategy[strat]
                if run_idx >= len(runs):
                    continue
                row = lbr_df[(lbr_df['Strategy'] == strat) & (lbr_df['Run'] == runs[run_idx])]
                if row.empty or col not in row.columns:
                    continue
                ax.bar(i, row[col].values[0], w, color=color_map[strat])
            ax.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
            ax.set_xticks(x)
            ax.set_xticklabels(['' for _ in strategies])
            ax.set_ylabel('LIR')
            ax.set_title(title)
            ax.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
        fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.01),
                   ncol=(len(strategies) + 1) // 2, frameon=False)
        fig.tight_layout(rect=[0, 0.08, 1, 1])
        fig.savefig(f'{base_path}_run{run_idx + 1}.pdf')
        plt.close()

    # Summary plot: mean ± sample std across runs
    fig, axes = plt.subplots(2, 2, figsize=(7.0, 5.0))
    for ax, (col, title) in zip(axes.flat, lbr_metrics):
        for i, strat in enumerate(strategies):
            vals = lbr_df[lbr_df['Strategy'] == strat][col].dropna().values
            if len(vals) == 0:
                continue
            mean = vals.mean()
            err  = vals.std(ddof=1) if len(vals) > 1 else 0.0
            ax.bar(i, mean, w, color=color_map[strat], yerr=err, capsize=3, error_kw={'lw': 0.8})
        ax.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
        ax.set_xticks(x)
        ax.set_xticklabels(['' for _ in strategies])
        ax.set_ylabel('LBR')
        ax.set_title(f'{title} (mean ± s)')
        ax.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.01),
               ncol=min(len(strategies), 3), title="Strategy", frameon=False)
    fig.tight_layout(rect=[0, 0.08, 1, 1])
    fig.savefig(f'{base_path}_summary.pdf')
    plt.close()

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


def plot_instance_timeline(timeline_df, strategies, runs_by_strategy, output_prefix,
                           bin_s=10):
    """For each run index, create a timeline plot with one subplot per strategy.

    Each subplot shows request rate (req/s) over time for every server instance,
    plus a secondary y-axis with mean e2e latency per bin.
    """
    n_runs = max(len(v) for v in runs_by_strategy.values()) if runs_by_strategy else 0
    if n_runs == 0 or timeline_df.empty:
        print("  -> Skipping instance timeline plots (no data).")
        return

    server_colors = COLORBLIND_COLORS

    for run_idx in range(n_runs):
        n_strats = len(strategies)
        fig, axes = plt.subplots(n_strats, 1,
                                 figsize=(3.5, 1.4 * n_strats),
                                 squeeze=False)

        for row_i, strat in enumerate(strategies):
            ax = axes[row_i, 0]
            ax2 = ax.twinx()

            runs = runs_by_strategy.get(strat, [])
            if run_idx >= len(runs):
                ax.set_visible(False)
                ax2.set_visible(False)
                continue

            run_key = runs[run_idx]
            df_run = timeline_df[
                (timeline_df['Strategy'] == strat) &
                (timeline_df['Run'] == run_key)
            ]

            if df_run.empty:
                ax.set_title(f"{strat}  (no data)")
                continue

            t_max = df_run['time_s'].max()
            bins = np.arange(0, t_max + bin_s, bin_s)
            bin_centers = (bins[:-1] + bins[1:]) / 2

            servers = sorted(df_run['Server'].unique())
            for j, srv in enumerate(servers):
                df_srv = df_run[df_run['Server'] == srv]
                counts, _ = np.histogram(df_srv['time_s'], bins=bins)
                rate = counts / bin_s  # req/s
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
                         lw=0.7, alpha=0.6, label=f"S{srv} lat")

            ax.set_title(f"{strat}", fontsize=6)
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
        if legend:
            fig.legend(legend.values(), legend.keys(), loc='lower center',
                       ncol=(len(legend) + 1) // 2, fontsize=6.5, frameon=False)
        fig.tight_layout(rect=[0, 0.12, 1, 1])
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
    strategies = df_summary['Strategy'].unique()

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

    # ---------------------------------------------------------
    # 1. Throughput Combined Plot
    # ---------------------------------------------------------
    fig, axes = plt.subplots(1, 2, figsize=(3.5, 2.0))
    metrics_cfg_throughput = [
        (axes[0], 'rps', 'Req/s', 'Throughput RPS (mean ± sd)'),
        (axes[1], 'tokens_per_s', 'Tok/s', 'Throughput Tok/s (mean ± sd)')
    ]

    for ax, m, yl, t in metrics_cfg_throughput:
        for i, strat in enumerate(strategies):
            row = summary_agg[summary_agg['Strategy'] == strat].iloc[0]
            ax.bar(i, row[f'{m}_mean'], width=0.6, color=color_map[strat],
                   yerr=row[f'{m}_std'], capsize=2, error_kw={'lw': 0.8})
        style_ax(ax, x_positions, strategies, yl, t)

    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.02),
               ncol=(len(strategies) + 1) // 2, frameon=False)
    fig.tight_layout(rect=[0, 0.15, 1, 1])
    fig.savefig(f'{output_prefix}_throughput_combined.pdf', bbox_inches='tight')
    plt.close()

    # ---------------------------------------------------------
    # 2. Combined Latency/TTFT/TPOT + LBR
    # ---------------------------------------------------------
    fig = plt.figure(figsize=(3.5, 2.8))
    gs = gridspec.GridSpec(2, 2, hspace=0.25, wspace=0.4)
    ax_l  = fig.add_subplot(gs[0, 0])
    ax_tt = fig.add_subplot(gs[0, 1])
    ax_tp = fig.add_subplot(gs[1, 0])
    ax_lb = fig.add_subplot(gs[1, 1])

    plot_cfg_latency = [
        (ax_l,  'latency_mean_ms', 'Time (ms)', 'Latency (mean ± sd)'),
        (ax_tt, 'ttft_mean_ms',    'Time (ms)', 'TTFT (mean ± sd)'),
        (ax_tp, 'tpot_mean_ms',    'Time (ms)', 'TPOT (mean ± sd)'),
    ]

    for ax, m, yl, t in plot_cfg_latency:
        for i, strat in enumerate(strategies):
            row = summary_agg[summary_agg['Strategy'] == strat].iloc[0]
            ax.bar(i, row[f'{m}_mean'], width=0.6, color=color_map[strat],
                   yerr=row[f'{m}_std'], capsize=1.5, error_kw={'lw': 0.8})
        style_ax(ax, x_positions, strategies, yl, t)

    # LIR panel — total tokens (most informative for LLM workloads)
    if not lbr_df.empty:
        lbr_strategies = sorted(lbr_df['Strategy'].unique())
        lbr_col = 'LBR_total' if 'LBR_total' in lbr_df.columns else 'LBR_requests'
        for i, strat in enumerate(lbr_strategies):
            vals = lbr_df[lbr_df['Strategy'] == strat][lbr_col].dropna().values
            if len(vals) == 0:
                continue
            mean = vals.mean()
            err  = vals.std(ddof=1) if len(vals) > 1 else 0.0
            ax_lb.bar(i, mean, 0.6, color=color_map.get(strat, COLORBLIND_COLORS[i]),
                      yerr=err, capsize=1.5, error_kw={'lw': 0.8})
        ax_lb.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
        style_ax(ax_lb, np.arange(len(lbr_strategies)), lbr_strategies, 'LIR', 'LIR (total tokens)')
        ax_lb.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    else:
        ax_lb.axis('off')

    # Place the legend below the figure
    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, -0.04),
               ncol=(len(strategies) + 1) // 2, frameon=False)

    fig.tight_layout(pad=0.2)
    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf', bbox_inches='tight')
    plt.close()

    print("Loading requests data for ECDF and scheduled metrics...")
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
    gpu_agg = summarize(gpu_runs, ['Strategy', 'GPU_ID'], ['GPU', 'memUsed', 'memReserved'])

    # ---------------------------------------------------------
    # 3. GPU Metrics Processing & Plotting (Grouped Bar Chart)
    # ---------------------------------------------------------
    if not gpu_agg.empty:
        # Filter strategies that have GPU data
        gpu_strategies = [s for s in strategies if s in gpu_agg['Strategy'].unique()]
        gpu_x_positions = np.arange(len(gpu_strategies))
        
        # Find unique GPU IDs (e.g., '0', '1', '2', '3') and sort
        gpu_ids = sorted(gpu_agg['GPU_ID'].unique())
        n_gpus = len(gpu_ids)
        
        # Calculate widths for grouped bars
        total_bar_width = 0.8
        single_bar_width = total_bar_width / n_gpus

        fig, axes = plt.subplots(1, 3, figsize=(7.0, 2.5))
        gpu_metrics_cfg = [
            (axes[0], 'GPU',         'Util (%)',    'Avg GPU Core Util'),
            (axes[1], 'memUsed',     'Memory (MB)', 'Avg Memory Used'),
            (axes[2], 'memReserved', 'Memory (MB)', 'Avg Memory Reserved')
        ]
        
        for ax, m, yl, t in gpu_metrics_cfg:
            for j, g_id in enumerate(gpu_ids):
                # Offset to place bars side-by-side (e.g., if there are 4 GPUs, move them left and right of the center)
                pos = gpu_x_positions + (j - n_gpus/2 + 0.5) * single_bar_width
                
                device = gpu_agg[gpu_agg['GPU_ID'] == g_id].set_index('Strategy').reindex(gpu_strategies)
                vals = device[f'{m}_mean'].to_numpy()
                err = device[f'{m}_std'].to_numpy()
                ax.bar(pos, vals, width=single_bar_width, label=f'GPU {g_id}',
                       color=COLORBLIND_COLORS[j % len(COLORBLIND_COLORS)])
                measured = np.isfinite(err)
                ax.errorbar(pos[measured], vals[measured], yerr=err[measured],
                            fmt='none', ecolor='black', capsize=2)
                
            style_ax(ax, gpu_x_positions, gpu_strategies, yl, t)
            ax.set_xticklabels(gpu_strategies, rotation=45, ha='right', fontsize=5)
            
        # Place the legend below the figure
        handles, labels = axes[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc='lower center', bbox_to_anchor=(0.5, -0.15),
                   ncol=(n_gpus + 1) // 2, frameon=False)

        fig.tight_layout()
        fig.savefig(f'{output_prefix}_gpu_aggregates.pdf', bbox_inches='tight')
        plt.close()
    else:
        fig, ax = plt.subplots(figsize=(7.0, 2.5))
        ax.axis('off')
        ax.text(0.5, 0.5, 'No GPU monitors cover a complete Usagi interval',
                ha='center', va='center', transform=ax.transAxes)
        fig.savefig(f'{output_prefix}_gpu_aggregates.pdf', bbox_inches='tight')
        plt.close(fig)

    # ---------------------------------------------------------
    # 4. Load Imbalance Ratio — per-run and summary plots
    # ---------------------------------------------------------
    if not lbr_df.empty:
        plot_load_ratio(lbr_df, color_map, f'{output_prefix}_load_ratio.pdf')
        print("  -> Load ratio per-run and summary plots saved.")
    else:
        print("  -> Skipping LIR plots (no metrics_N/ data found).")

    # ---------------------------------------------------------
    # 5. ECDF plots from requests.csv
    # ---------------------------------------------------------
    if not requests_df.empty:
        plot_ecdf_combined(requests_df, color_map, f'{output_prefix}_ecdf.pdf')
        print("  -> ECDF plot saved.")
    else:
        print("  -> Skipping ECDF plots (no requests.csv files found).")

    # ---------------------------------------------------------
    # 6. Per-instance timeline — one plot per run index
    # ---------------------------------------------------------
    print("Loading per-instance metrics for timeline plots...")
    timeline_df = load_metrics_timeline(root_dir)
    runs_by_strategy = {
        strat: sorted(df_summary[df_summary['Strategy'] == strat]['Run'].unique())
        for strat in strategies
    }
    plot_instance_timeline(timeline_df, list(strategies), runs_by_strategy, output_prefix)

    # --- PRINT GLOBAL SUMMARIES ---
    print(f"\n{'#'*105}\nTEST SUMMARY METRICS\n{'#'*105}")
    print(f"{'Strategy':<15} | {'RPS (mean±std)':<14} | {'TTFT ms (mean±std)':<14} | {'Latency ms (mean±std)':<16} | {'Success Ratio':<20} | {'GPU Util (Per Device)':<25}")
    print("-" * 105)
    
    # Prepare a dictionary to print the average utilization for each GPU to the screen
    gpu_stats = {}
    if not gpu_agg.empty:
        agg = gpu_agg
        for strat in agg['Strategy'].unique():
            strat_data = agg[agg['Strategy'] == strat].sort_values('GPU_ID')
            # Create a string like: [75.0%, 82.1%, 80.5%, 79.2%]
            utils = [f"GPU {row['GPU_ID']}: {row['GPU_mean']:.1f}% (n={row['GPU_count']})"
                     for _, row in strat_data.iterrows()]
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
        print(f"{strat:<15} | {rps_str:<14} | {ttft_str:<14} | {lat_str:<16} | {success_ratio:>5.2f}% ({n_succ}/{n_tot}) [n={n_runs}] | {gpu_util_str:<25}")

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
        # Aggregate LIR table (already printed by plot_load_ratio — skip duplicate)

    print_scheduled_summary(scheduled_runs)
    write_scaling_outputs(run_metrics, gpu_runs, events, timelines, request_groups, output_prefix)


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
SCALING_ALIASES = {"magnet_scaling": "magnet_scaling_u200"}
SENSITIVITY_ORDER = {
    "magnet_scaling_u100": "U100",
    "magnet_scaling_u200": "U200",
    "magnet_scaling_u400": "U400",
    "magnet_scaling_d20": "D20",
    "magnet_scaling_d80": "D80",
}
FIXED_COUNTS = {"Serverful": 4, "Magnet": 4, "magnet_fixed": 4, "magnet_lp_0.01": 4,
                "fixed_pool": 4, "Single Instance": 1, "magnet_single": 1, "single": 1}
INIT = re.compile(r"AppState initialized: (\d+) total backends, (\d+) initially active, scaling=(true|false)")
SCALING_CONFIG = re.compile(r"magnet_bin\]\s+scaling: enabled, scale_up=(\d+), scale_down_threshold=([\d.]+),")
EVENT = re.compile(r"^\[(\S+).*?Scaling (UP|DOWN): (\d+) -> (\d+) active backends")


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


def write_scaling_outputs(runs, gpu_runs, events, timelines, request_groups, output_prefix):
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
    for _, row in aggregated.iterrows():
        entries = []
        for metric in metrics[-5:]:
            n = row[f"{metric}_count"]
            mean, std = row[f"{metric}_mean"], row[f"{metric}_std"]
            entries.append(f"{metric}={mean:.3f} ± {std:.3f} (n={n})" if n > 1 else
                           f"{metric}={mean:.3f} (n=1)" if n else f"{metric}=N/A")
        print(f"{row['Strategy']}: {', '.join(entries)}")
    if not gpu_agg.empty:
        print("\nGPU utilization in the Usagi request interval (mean / sample SD / n)")
        print(gpu_agg[["Strategy", "GPU_ID", "GPU_mean", "GPU_std", "GPU_count"]].to_string(index=False))

    if "Experiment" not in runs:
        return
    sensitivity = runs[runs["Experiment"].isin(SENSITIVITY_ORDER)]
    if sensitivity.empty:
        return
    plot_sensitivity(sensitivity, metrics, output_prefix)
    plot_routing_timelines(sensitivity, timelines, request_groups, output_prefix)


def plot_sensitivity(runs, metrics, output_prefix):
    groups = runs.groupby("Experiment")
    order = [key for key in SENSITIVITY_ORDER if key in groups.groups]
    means = groups[metrics].mean().reindex(order)
    errors = groups[metrics].std().reindex(order)
    labels = ["Throughput (req/s)", "TTFT (ms)", "Latency (ms)", "Success (%)",
              "Scheduled latency (s)", "Scheduled TTFT (ms)", "Dispatch delay (ms)", "KV-cache hit (%)",
              "Mean active instances", "Active-instance seconds", "Scale-ups", "Scale-downs"]
    fig, axes = plt.subplots(3, 4, figsize=(9, 5), layout="constrained")
    x = np.arange(len(order))
    for ax, metric, label in zip(axes.flat, metrics, labels):
        ax.bar(x, means[metric])
        measured = errors[metric].notna()
        ax.errorbar(x[measured], means.loc[measured, metric], yerr=errors.loc[measured, metric],
                    fmt="none", ecolor="black", capsize=2)
        ax.set_title(label)
        ax.set_xticks(x, [SENSITIVITY_ORDER[k] for k in order], rotation=25)
    fig.savefig(f"{output_prefix}_scaling_sensitivity.pdf")
    plt.close(fig)


def plot_routing_timelines(runs, timelines, request_groups, output_prefix):
    groups = []
    for experiment, label in SENSITIVITY_ORDER.items():
        keys = [tuple(pair) for pair in runs.loc[runs["Experiment"] == experiment, RUN_KEYS].to_numpy()]
        keys = [key for key in keys if key in timelines and key in request_groups]
        if keys:
            groups.append((label, keys))
    if not groups:
        return
    with PdfPages(f"{output_prefix}_scaling_timeline.pdf") as pdf:
        for label, keys in groups:
            fig, ax = plt.subplots(figsize=(6, 2.8), layout="constrained")
            for key in keys:
                times, counts = timelines[key]
                ax.stairs(counts, times, baseline=None, linewidth=0.8, alpha=0.55)
            arrivals = request_groups[keys[0]]["scheduled_offset_s"].dropna()
            if not arrivals.empty:
                bins = np.arange(0, arrivals.max() + 10, 10)
                rates = np.histogram(arrivals, bins)[0] / 10
                ax2 = ax.twinx()
                ax2.stairs(rates, bins, baseline=None, color="grey", linestyle="--")
                ax2.set_ylabel("Scheduled requests/s (10 s bins)")
            ax.set(title=f"{label} (n={len(keys)})", xlabel="Time from replay start (s)",
                   ylabel="Active routing instances", yticks=[1, 2, 3, 4])
            ax.set_ylim(0.75, 4.25)
            pdf.savefig(fig)
            plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Analyze summary logs and multi-GPU metrics")
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)
