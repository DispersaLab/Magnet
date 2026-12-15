#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
import numpy as np
import os
import argparse

# --- STYLE CONFIGURATION ---
COLORBLIND_COLORS = [
    '#0072b2', '#d55e00', '#009e73', '#e69f00', 
    '#cc79a7', '#56b4e9', '#f0e442', '#000000'
]

BUCKET_MAP = {
    '1s': 1,
    '10s': 10,
    '5m': 300,
    '10m': 600
}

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
    batch_dfs = []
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

            # Load batch_metrics.csv
            batch_file = os.path.join(run_path, "batch_metrics.csv")
            if os.path.isfile(batch_file):
                try:
                    df_b = pd.read_csv(batch_file)
                    df_b['Strategy'] = strategy
                    df_b['Run'] = run_job
                    batch_dfs.append(df_b)
                except Exception as e:
                    print(f"Warning: Could not load {batch_file}: {e}")

            # Load gpu_metrics.csv
            gpu_file = os.path.join(run_path, "gpu_metrics.csv")
            if os.path.isfile(gpu_file):
                try:
                    df_g = pd.read_csv(gpu_file)
                    df_g['Strategy'] = strategy
                    df_g['Run'] = run_job
                    gpu_dfs.append(df_g)
                except Exception as e:
                    print(f"Warning: Could not load {gpu_file}: {e}")

    if not summary_dfs:
        raise ValueError(f"No summary.csv files found in {root_dir}.")
    
    df_summary = pd.concat(summary_dfs, ignore_index=True)
    df_batch = pd.concat(batch_dfs, ignore_index=True) if batch_dfs else pd.DataFrame()
    df_gpu = pd.concat(gpu_dfs, ignore_index=True) if gpu_dfs else pd.DataFrame()
    
    return df_summary, df_batch, df_gpu

# --- PLOTTING ---
def analyze_directory(root_dir, output_prefix, bucket_str):
    print(f"Loading and processing data from {root_dir}...")
    df_summary, df_batch, df_gpu = load_all_results(root_dir)
    
    # Sort by strategy name
    df_summary = df_summary.sort_values('Strategy').reset_index(drop=True)
    strategies = df_summary['Strategy'].unique()
    
    color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategies)}
    x_positions = np.arange(len(strategies))

    def style_ax(ax, x_pos, x_labels, yl, t, is_bar=True):
        ax.set_title(t)
        ax.set_ylabel(yl)
        if is_bar:
            ax.set_xticks(x_pos)
            ax.set_xticklabels(x_labels, rotation=45, ha='right')
        ax.grid(True, ls='--', lw=0.5, alpha=0.7)

    # ---------------------------------------------------------
    # 1. Throughput Combined Plot
    # ---------------------------------------------------------
    fig, axes = plt.subplots(1, 2, figsize=(3.5, 1.7))
    metrics_cfg_throughput = [
        (axes[0], 'rps', 'Req/s', 'Throughput (RPS)'),
        (axes[1], 'tokens_per_s', 'Tok/s', 'Throughput (Tokens)')
    ]

    for ax, m, yl, t in metrics_cfg_throughput:
        for i, strat in enumerate(strategies):
            val = df_summary[df_summary['Strategy'] == strat][m].values[0]
            ax.bar(i, val, width=0.6, color=color_map[strat])
        style_ax(ax, x_positions, strategies, yl, t)

    fig.tight_layout()
    fig.savefig(f'{output_prefix}_throughput_combined.pdf')
    plt.close()

    # ---------------------------------------------------------
    # 2. Combined Latency/TTFT Figures
    # ---------------------------------------------------------
    fig = plt.figure(figsize=(3.5, 2.8))
    gs = gridspec.GridSpec(2, 2, hspace=0.6, wspace=0.4)
    ax_l = fig.add_subplot(gs[0,0])
    ax_tt = fig.add_subplot(gs[0,1])
    ax_tp = fig.add_subplot(gs[1,0])

    plot_cfg_latency = [
        (ax_l,  'latency_mean_ms', 'Time (ms)', 'Latency (Mean)'),
        (ax_tt, 'ttft_mean_ms',    'Time (ms)', 'TTFT (Mean)'),
        (ax_tp, 'tpot_mean_ms',    'Time (ms)', 'TPOT (Mean)')
    ]
    
    for ax, m, yl, t in plot_cfg_latency:
        for i, strat in enumerate(strategies):
            val = df_summary[df_summary['Strategy'] == strat][m].values[0]
            ax.bar(i, val, width=0.6, color=color_map[strat])
        style_ax(ax, x_positions, strategies, yl, t)
        
    ax_leg = fig.add_subplot(gs[1,1])
    ax_leg.axis('off')
    handles = [plt.Rectangle((0,0),1,1, color=color_map[s]) for s in strategies]
    ax_leg.legend(handles, strategies, loc='center', title="Strategy", frameon=False)
    
    fig.tight_layout(pad=0.2)
    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf')
    plt.close()

    # ---------------------------------------------------------
    # 3. Batch Metrics Processing & Plotting
    # ---------------------------------------------------------
    bucket_size = BUCKET_MAP[bucket_str]

    if not df_batch.empty:
        batch_strategies = [s for s in strategies if s in df_batch['Strategy'].unique()]
        batch_x_positions = np.arange(len(batch_strategies))

        # 3a. Batch aggregates — stacked 3×1 for single-column layout
        fig, axes = plt.subplots(3, 1, figsize=(3.5, 3.6))
        batch_metrics_cfg = [
            (axes[0], 'batch_duration_s',   'Time (s)', 'Avg Batch Duration'),
            (axes[1], 'inter_batch_idle_s', 'Time (s)', 'Avg Inter-Batch Idle'),
            (axes[2], 'intra_imbalance_s',  'Time (s)', 'Avg Intra-Batch Imbalance')
        ]
        batch_agg = df_batch.groupby('Strategy').mean(numeric_only=True).reset_index()
        for ax, m, yl, t in batch_metrics_cfg:
            for i, strat in enumerate(batch_strategies):
                val = batch_agg[batch_agg['Strategy'] == strat][m].values[0]
                ax.bar(i, val, width=0.6, color=color_map[strat])
            style_ax(ax, batch_x_positions, batch_strategies, yl, t)
        fig.tight_layout()
        fig.savefig(f'{output_prefix}_batch_aggregates.pdf')
        plt.close()

        # 3b. Batch timeline
        df_batch['relative_time_s'] = df_batch.groupby('Strategy')['batch_start_wall'].transform(lambda x: x - x.min())
        df_batch['time_bucket'] = (df_batch['relative_time_s'] // bucket_size) * bucket_size
        df_bucketed = df_batch.groupby(['Strategy', 'time_bucket']).mean(numeric_only=True).reset_index()

        fig, axes = plt.subplots(3, 1, figsize=(3.5, 3.8), sharex=True)
        fig.subplots_adjust(hspace=0.3)

        timeline_cfg = [
            (axes[0], 'batch_duration_s',   'Duration (s)', 'Batch Duration Over Time'),
            (axes[1], 'inter_batch_idle_s', 'Idle (s)',     'Inter-Batch Idle Over Time'),
            (axes[2], 'intra_imbalance_s',  'Imbalance (s)','Intra-Batch Imbalance Over Time')
        ]

        for ax, m, yl, t in timeline_cfg:
            for strat in batch_strategies:
                strat_data = df_bucketed[df_bucketed['Strategy'] == strat]
                if not strat_data.empty:
                    ax.plot(strat_data['time_bucket'], strat_data[m], label=strat,
                            color=color_map[strat], lw=1.2, alpha=0.9)
            style_ax(ax, None, None, yl, t, is_bar=False)

        axes[2].set_xlabel(f'Time (s) - [{bucket_str} buckets]')
        axes[2].legend(loc='upper center', bbox_to_anchor=(0.5, -0.50),
                       ncol=min(3, len(batch_strategies)), fontsize=7)
        fig.tight_layout()
        fig.savefig(f'{output_prefix}_batch_timeline.pdf', bbox_inches='tight')
        plt.close()
    else:
        print("Warning: No batch_metrics.csv data found.")

    # ---------------------------------------------------------
    # 4. GPU Metrics Processing & Plotting
    # ---------------------------------------------------------
    if not df_gpu.empty:
        gpu_strategies = [s for s in strategies if s in df_gpu['Strategy'].unique()]
        gpu_x_positions = np.arange(len(gpu_strategies))

        # 4a. GPU aggregates — stacked 3×1 for single-column layout
        fig, axes = plt.subplots(3, 1, figsize=(3.5, 3.6))
        gpu_metrics_cfg = [
            (axes[0], 'GPU',         'Util (%)', 'Avg GPU Core Util'),
            (axes[1], 'memUsed',     'Memory',   'Avg Memory Used'),
            (axes[2], 'memReserved', 'Memory',   'Avg Memory Reserved')
        ]
        gpu_agg = df_gpu.groupby('Strategy').mean(numeric_only=True).reset_index()
        for ax, m, yl, t in gpu_metrics_cfg:
            for i, strat in enumerate(gpu_strategies):
                if strat in gpu_agg['Strategy'].values:
                    val = gpu_agg[gpu_agg['Strategy'] == strat][m].values[0]
                    ax.bar(i, val, width=0.6, color=color_map[strat])
            style_ax(ax, gpu_x_positions, gpu_strategies, yl, t)
        fig.tight_layout()
        fig.savefig(f'{output_prefix}_gpu_aggregates.pdf')
        plt.close()

        # 4b. GPU timeline — convert nanosecond timestamps to seconds
        df_gpu['time_s'] = df_gpu['time'] / 1e9
        df_gpu['relative_time_s'] = df_gpu.groupby('Strategy')['time_s'].transform(lambda x: x - x.min())
        df_gpu['time_bucket'] = (df_gpu['relative_time_s'] // bucket_size) * bucket_size
        df_gpu_bucketed = df_gpu.groupby(['Strategy', 'time_bucket']).mean(numeric_only=True).reset_index()

        fig, axes = plt.subplots(3, 1, figsize=(3.5, 3.8), sharex=True)
        fig.subplots_adjust(hspace=0.3)

        gpu_timeline_cfg = [
            (axes[0], 'GPU',         'Util (%)', 'GPU Core Util Over Time'),
            (axes[1], 'memUsed',     'Memory',   'Memory Used Over Time'),
            (axes[2], 'memReserved', 'Memory',   'Memory Reserved Over Time')
        ]

        for ax, m, yl, t in gpu_timeline_cfg:
            for strat in gpu_strategies:
                strat_data = df_gpu_bucketed[df_gpu_bucketed['Strategy'] == strat]
                if not strat_data.empty:
                    ax.plot(strat_data['time_bucket'], strat_data[m], label=strat,
                            color=color_map[strat], lw=1.2, alpha=0.9)
            style_ax(ax, None, None, yl, t, is_bar=False)

        axes[2].set_xlabel(f'Time (s) - [{bucket_str} buckets]')
        axes[2].legend(loc='upper center', bbox_to_anchor=(0.5, -0.50),
                       ncol=min(3, len(gpu_strategies)), fontsize=7)
        fig.tight_layout()
        fig.savefig(f'{output_prefix}_gpu_timeline.pdf', bbox_inches='tight')
        plt.close()
    else:
        print("Warning: No gpu_metrics.csv data found.")

    # --- PRINT GLOBAL SUMMARIES ---
    col_w = 120
    print(f"\n{'#'*col_w}\nTEST SUMMARY METRICS\n{'#'*col_w}")
    print(f"{'Strategy':<15} | {'RPS':<8} | {'TTFT (ms)':<9} | {'Latency (ms)':<12} | {'Success Ratio':<15} | {'GPU Util (%)':<12} | {'Batch Dur (s)':<14} | {'Idle (s)':<10} | {'Imbalance (s)':<13}")
    print("-" * col_w)

    # Build a lookup dict for GPU stats
    gpu_stats = {}
    if not df_gpu.empty:
        agg = df_gpu.groupby('Strategy').mean(numeric_only=True)
        for s in agg.index:
            gpu_stats[s] = f"{agg.loc[s, 'GPU']:.2f}%"

    # Build a lookup dict for batch aggregate stats
    batch_stats = {}
    if not df_batch.empty:
        batch_agg = df_batch.groupby('Strategy').mean(numeric_only=True)
        for s in batch_agg.index:
            batch_stats[s] = {
                'batch_duration_s':   batch_agg.loc[s, 'batch_duration_s']   if 'batch_duration_s'   in batch_agg.columns else float('nan'),
                'inter_batch_idle_s': batch_agg.loc[s, 'inter_batch_idle_s'] if 'inter_batch_idle_s' in batch_agg.columns else float('nan'),
                'intra_imbalance_s':  batch_agg.loc[s, 'intra_imbalance_s']  if 'intra_imbalance_s'  in batch_agg.columns else float('nan'),
            }

    for _, row in df_summary.iterrows():
        strat = row['Strategy']
        rps = row['rps']
        ttft = row['ttft_mean_ms']
        lat = row['latency_mean_ms']

        n_tot = row['n_total']
        n_succ = row['n_success']
        success_ratio = (n_succ / n_tot * 100) if n_tot > 0 else 0
        gpu_util_str = gpu_stats.get(strat, "N/A")

        bs = batch_stats.get(strat, {})
        bd  = f"{bs['batch_duration_s']:.4f}"   if bs and not pd.isna(bs['batch_duration_s'])   else "N/A"
        bi  = f"{bs['inter_batch_idle_s']:.4f}" if bs and not pd.isna(bs['inter_batch_idle_s']) else "N/A"
        bim = f"{bs['intra_imbalance_s']:.4f}"  if bs and not pd.isna(bs['intra_imbalance_s'])  else "N/A"

        print(f"{strat:<15} | {rps:<8.2f} | {ttft:<9.2f} | {lat:<12.2f} | {success_ratio:>5.2f}% ({int(n_succ)}/{int(n_tot)}) | {gpu_util_str:<12} | {bd:<14} | {bi:<10} | {bim:<13}")

    scheduled_runs = []
    for (strategy, run), summary in df_summary.groupby(['Strategy', 'Run']):
        metrics = {}
        if len(summary) == 1:
            row = summary.iloc[0]
            path = os.path.join(root_dir, strategy, run, "requests.csv")
            try:
                requests = pd.read_csv(
                    path, usecols=['error', 'latency_ms', 'send_delay_ms', 'ttft_ms'],
                    dtype={'error': str},
                )
                metrics = scheduled_run_metrics(requests, row['n_total'], row['n_success'])
            except (OSError, ValueError):
                pass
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
    parser = argparse.ArgumentParser(description="Analizza summary logs, batch metrics e GPU metrics")
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    parser.add_argument("--bucket", choices=['1s', '10s', '5m', '10m'], default='10s', 
                        help="Dimensione del bucket temporale per i grafici timeline")
    args = parser.parse_args()
    
    apply_publication_style()
    analyze_directory(args.root_dir, args.output, args.bucket)