#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.lines import Line2D
import numpy as np
import os
import glob
import argparse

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
            if not os.path.isdir(run_path): continue

            # Load summary.csv
            summary_file = os.path.join(run_path, "summary.csv")
            if os.path.isfile(summary_file):
                try:
                    df_s = pd.read_csv(summary_file)
                    df_s['Strategy'] = strategy
                    df_s['Run'] = run_job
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
                    df_g['Strategy'] = strategy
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
            if not os.path.isdir(run_path):
                continue
            req_file = os.path.join(run_path, "requests.csv")
            if os.path.isfile(req_file):
                try:
                    df = pd.read_csv(req_file)
                    df['Strategy'] = strategy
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
    """For each server instance (metrics_N/ subdir) aggregate requests and tokens.

    Returns a DataFrame with columns:
      Strategy, Run, Server, RequestCount, PromptTokens, CompletionTokens.
    """
    records = []
    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue
        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path):
                continue
            for server_id in range(1, 5):
                metrics_dir = os.path.join(run_path, f"metrics_{server_id}")
                if not os.path.isdir(metrics_dir):
                    continue
                total_rows = 0
                prompt_tokens = 0
                completion_tokens = 0
                for csv_file in glob.glob(os.path.join(metrics_dir, "*.csv")):
                    try:
                        df = pd.read_csv(csv_file)
                        total_rows += len(df)
                        if 'prompt_tokens' in df.columns:
                            prompt_tokens += df['prompt_tokens'].sum()
                        if 'completion_tokens' in df.columns:
                            completion_tokens += df['completion_tokens'].sum()
                    except Exception as e:
                        print(f"Warning: Could not load {csv_file}: {e}")
                if total_rows > 0:
                    records.append({
                        'Strategy': strategy,
                        'Run': run_job,
                        'Server': server_id,
                        'RequestCount': total_rows,
                        'PromptTokens': prompt_tokens,
                        'CompletionTokens': completion_tokens,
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
            if not os.path.isdir(run_path):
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
                        df['Strategy'] = strategy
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


def plot_instance_timeline(timeline_df, strategies, runs_by_strategy, color_map, output_prefix,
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

                # Spawn marker + shutdown/restart detection
                nonzero = np.where(rate > 0)[0]
                if len(nonzero) == 0:
                    continue
                first_active = nonzero[0]
                last_active  = nonzero[-1]
                ax.plot(bin_centers[first_active], 0, marker='v', markersize=4,
                        color=col, markeredgecolor='black',
                        markeredgewidth=0.5, zorder=5, linestyle='None')

                # Detect shutdown/restart events between first and last active bin
                active_set = set(nonzero)
                in_gap = False
                for k in range(first_active, last_active + 1):
                    if k in active_set:
                        if in_gap:
                            # Restart marker
                            ax.plot(bin_centers[k], 0, marker='v', markersize=4,
                                    color=col, markeredgecolor='black',
                                    markeredgewidth=0.5, zorder=6, linestyle='None')
                            in_gap = False
                    else:
                        if not in_gap:
                            # Shutdown marker
                            ax.plot(bin_centers[k], 0, marker='o', markersize=4,
                                    color=col, markeredgecolor='black',
                                    markeredgewidth=0.5, zorder=6, linestyle='None')
                            in_gap = True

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

            # Collect legend handles from last strategy's axes for shared legend
            if row_i == n_strats - 1:
                shared_h1, shared_l1 = ax.get_legend_handles_labels()
                shared_h2, shared_l2 = ax2.get_legend_handles_labels()

        event_handles = [
            Line2D([0], [0], marker='v', color='black', lw=0, markersize=4,
                   markeredgecolor='black', label='Scale-up'),
            Line2D([0], [0], marker='o', color='black', lw=0, markersize=4,
                   markeredgecolor='black', label='Scale-down'),
        ]
        server_handles = shared_h1 + shared_h2
        server_labels  = shared_l1 + shared_l2
        ncol = (len(server_handles) + 1) // 2
        fig.legend(server_handles, server_labels,
                   loc='lower center', bbox_to_anchor=(0.5, 0.07),
                   ncol=ncol, fontsize=6.5, frameon=False)
        fig.legend(event_handles, ['Scale-up', 'Scale-down'],
                   loc='lower center', bbox_to_anchor=(0.5, 0.01),
                   ncol=2, fontsize=6.5, frameon=False)
        fig.tight_layout(rect=[0, 0.17, 1, 1])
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
    # n_total / n_success are constant across runs — take first value.
    perf_cols = ['rps', 'tokens_per_s', 'latency_mean_ms', 'ttft_mean_ms', 'tpot_mean_ms']
    summary_agg = df_summary.groupby('Strategy')[perf_cols].agg(['mean', 'std']).reset_index()
    summary_agg.columns = ['Strategy'] + [f'{m}_{s}' for m, s in summary_agg.columns[1:]]
    for col in summary_agg.columns:
        if col.endswith('_std'):
            summary_agg[col] = summary_agg[col].fillna(0.0)
    const_cols = df_summary.groupby('Strategy')[['n_total', 'n_success']].first().reset_index()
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

    # ---------------------------------------------------------
    # 3. GPU Metrics Processing & Plotting (Grouped Bar Chart)
    # ---------------------------------------------------------
    if not df_gpu.empty:
        # Filter strategies that have GPU data
        gpu_strategies = [s for s in strategies if s in df_gpu['Strategy'].unique()]
        gpu_x_positions = np.arange(len(gpu_strategies))
        
        # Find unique GPU IDs (e.g., '0', '1', '2', '3') and sort
        gpu_ids = sorted(df_gpu['GPU_ID'].unique())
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
        
        # Aggregate by calculating the mean per Strategy AND per single GPU
        gpu_agg = df_gpu.groupby(['Strategy', 'GPU_ID']).mean(numeric_only=True).reset_index()
        
        for ax, m, yl, t in gpu_metrics_cfg:
            for j, g_id in enumerate(gpu_ids):
                # Offset to place bars side-by-side (e.g., if there are 4 GPUs, move them left and right of the center)
                pos = gpu_x_positions + (j - n_gpus/2 + 0.5) * single_bar_width
                
                vals = []
                for strat in gpu_strategies:
                    mask = (gpu_agg['Strategy'] == strat) & (gpu_agg['GPU_ID'] == g_id)
                    if mask.any():
                        vals.append(gpu_agg.loc[mask, m].values[0])
                    else:
                        vals.append(0)
                        
                # Use COLORBLIND_COLORS to differentiate GPUs in this plot
                ax.bar(pos, vals, width=single_bar_width, label=f'GPU {g_id}', 
                       color=COLORBLIND_COLORS[j % len(COLORBLIND_COLORS)])
                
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
        print("Warning: No gpu_metrics_*.csv data processed.")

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
    print("Loading requests data for ECDF plots...")
    requests_df = load_requests_data(root_dir)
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
    plot_instance_timeline(timeline_df, list(strategies), runs_by_strategy,
                           color_map, output_prefix)

    # --- PRINT GLOBAL SUMMARIES ---
    print(f"\n{'#'*105}\nTEST SUMMARY METRICS\n{'#'*105}")
    print(f"{'Strategy':<15} | {'RPS (mean±std)':<14} | {'TTFT ms (mean±std)':<14} | {'Latency ms (mean±std)':<16} | {'Success Ratio':<20} | {'GPU Util (Per Device)':<25}")
    print("-" * 105)
    
    # Prepare a dictionary to print the average utilization for each GPU to the screen
    gpu_stats = {}
    if not df_gpu.empty:
        agg = df_gpu.groupby(['Strategy', 'GPU_ID']).mean(numeric_only=True).reset_index()
        for strat in agg['Strategy'].unique():
            strat_data = agg[agg['Strategy'] == strat].sort_values('GPU_ID')
            # Create a string like: [75.0%, 82.1%, 80.5%, 79.2%]
            utils = [f"{row['GPU']:.1f}%" for _, row in strat_data.iterrows()]
            gpu_stats[strat] = "[" + ", ".join(utils) + "]"
            
    n_runs_per_strat = df_summary.groupby('Strategy').size().to_dict()
    for _, row in summary_agg.iterrows():
        strat = row['Strategy']
        rps_str  = f"{row['rps_mean']:.2f}±{row['rps_std']:.2f}"
        ttft_str = f"{row['ttft_mean_ms_mean']:.2f}±{row['ttft_mean_ms_std']:.2f}"
        lat_str  = f"{row['latency_mean_ms_mean']:.2f}±{row['latency_mean_ms_std']:.2f}"
        n_tot  = int(row['n_total'])
        n_succ = int(row['n_success'])
        success_ratio = (n_succ / n_tot * 100) if n_tot > 0 else 0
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
    print_scheduled_summary(pd.DataFrame(scheduled_runs))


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Analyze summary logs and multi-GPU metrics")
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)