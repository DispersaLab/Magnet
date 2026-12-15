#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.gridspec as gridspec
from matplotlib.ticker import FuncFormatter
import seaborn as sns
import numpy as np
import os
import glob
import argparse
import itertools
import sys
import re
import json

# User-defined colorblind-friendly palette
COLORBLIND_COLORS = [
    '#0072b2',  # blue
    '#d55e00',  # vermillion
    '#009e73',  # bluish green
    '#e69f00',  # orange  
    '#cc79a7',  # reddish purple
    '#56b4e9',  # sky blue
    '#f0e442',  # yellow
    '#000000',  # black
]

def apply_publication_style():
    """Configure matplotlib for academic papers (double column)"""
    FIG_WIDTH = 3.5
    FIG_HEIGHT = FIG_WIDTH * (3/4)  # 4:3 aspect ratio

    plt.rcParams.update({
        'figure.figsize': (FIG_WIDTH, FIG_HEIGHT),
        'figure.dpi': 300,
        'font.size': 7,
        'axes.labelsize': 7,
        'axes.titlesize': 7,
        'xtick.labelsize': 5.5,
        'ytick.labelsize': 6,
        'legend.fontsize': 5,
        'lines.linewidth': 1.0,
        'lines.markersize': 4,
        'axes.linewidth': 0.5,
        'xtick.direction': 'in',
        'ytick.direction': 'in',
        'legend.frameon': False, 
    })

class Metrics:
    def __init__(self, strategy, ttft, ttft_std, latency, latency_std,
                 inter_token, inter_token_std, tpot, tpot_std,
                 requests_per_sec, total, failed, incomplete) -> None:
        self.strategy = strategy
        self.ttft = ttft
        self.ttft_std = ttft_std
        self.latency = latency
        self.latency_std = latency_std
        self.inter_token = inter_token
        self.inter_token_std = inter_token_std
        self.tpot = tpot
        self.tpot_std = tpot_std
        self.requests_per_sec = requests_per_sec
        self.total = total
        self.failed = failed
        self.incomplete = incomplete

def extract_window_id(filename):
    """Robustly extract window ID using regex"""
    match = re.search(r'window_(\d+)', os.path.basename(filename))
    if match:
        return int(match.group(1))
    return None

def load_window_results(directory):
    """Load all window CSVs from a directory and combine them"""
    all_files = sorted(glob.glob(os.path.join(directory, "window_*.csv")))
    
    csv_files = []
    for f in all_files:
        basename = os.path.basename(f)
        if "vllm_metrics" in basename:
            continue
        if "single_requests" in basename:
            continue
        csv_files.append(f)
    
    if not csv_files:
        return pd.DataFrame()

    dataframes = []
    for csv_file in csv_files:
        try:
            df = pd.read_csv(csv_file)
            window_id = extract_window_id(csv_file)
            if window_id is not None:
                df['window_id'] = window_id
                dataframes.append(df)
            else:
                print(f"Warning: Could not extract window ID from {csv_file}")
        except Exception as e:
            print(f"Warning: Could not load {csv_file}: {e}")
    
    if not dataframes:
        return pd.DataFrame()
    return pd.concat(dataframes, ignore_index=True)

def load_vllm_metrics(directory):
    """Load raw vllm metrics (queue time, e2e latency)"""
    csv_files = sorted(glob.glob(os.path.join(directory, "window_*_vllm_metrics.csv")))
    
    if not csv_files:
        return pd.DataFrame()

    dataframes = []
    for csv_file in csv_files:
        try:
            df = pd.read_csv(csv_file)
            window_id = extract_window_id(csv_file)
            
            if window_id is not None:
                df['window_id'] = window_id
                dataframes.append(df)
            else:
                print(f"Warning: Could not extract ID from {csv_file}")
        except Exception as e:
            print(f"Warning: Could not load {csv_file}: {e}")
            
    if not dataframes:
        return pd.DataFrame()
        
    combined = pd.concat(dataframes, ignore_index=True)
    
    if 'e2e_latency' in combined.columns and 'queue_time' in combined.columns:
        combined['e2e_latency_ms'] = combined['e2e_latency'] * 1000
        combined['queue_time_ms'] = combined['queue_time'] * 1000
        combined['inference_time_ms'] = combined['e2e_latency_ms'] - combined['queue_time_ms']
        combined['inference_time_ms'] = combined['inference_time_ms'].clip(lower=0)
        
    return combined

def prepare_data(df):
    """Convert numeric columns to numeric type and clean names"""
    numeric_cols = [
        'Total Requests per second mean',
        'Total Tokens per second mean',
        'Total Time to first token ms mean',
        'Total Request latency mean',
        'Total Inter token latency ms mean',
        'Total Time per output token ms mean',
        'Total Requests',
        'Errored Requests',
        'Incomplete Requests'
    ]
    if 'Name' in df.columns:
        df['Name'] = df['Name'].astype(str).apply(lambda x: x.split('@')[1] if '@' in x else x)
    
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    # Derive successful requests as weight for latency metrics and req/s numerator
    errored    = df.get('Errored Requests',    pd.Series(0, index=df.index)).fillna(0)
    incomplete = df.get('Incomplete Requests', pd.Series(0, index=df.index)).fillna(0)
    df['Successful Requests'] = (df['Total Requests'] - errored - incomplete).clip(lower=0)

    return df

def setup_plot_style(ax, title, ylabel, xticks, xtick_labels):
    ax.set_title(title)
    ax.set_xlabel('Time / Arrival Rate (req/s)')
    ax.set_ylabel(ylabel)
    ax.grid(True, linestyle='--', linewidth=0.5, alpha=0.7)
    if xticks is not None:
        ax.set_xticks(xticks)
        ax.set_xticklabels(xtick_labels, rotation=45, ha='right')

def plot_single_metric(df, x_col, y_col, y_std_col, hue_col, hue_order, palette, 
                       title, ylabel, output_name, xticks, xtick_labels):
    fig, ax = plt.subplots()
    df_valid = df.dropna(subset=[y_col])
    
    sns.lineplot(
        x=x_col, y=y_col, hue=hue_col, 
        data=df_valid, 
        ax=ax, 
        marker='o', 
        palette=palette,
        hue_order=hue_order
    )
    
    if y_std_col:
        for strat in hue_order:
            strat_data = df_valid[df_valid[hue_col] == strat].sort_values(x_col)
            if not strat_data.empty and y_std_col in strat_data.columns:
                ax.fill_between(
                    strat_data[x_col],
                    strat_data[y_col] - strat_data[y_std_col],
                    strat_data[y_col] + strat_data[y_std_col],
                    alpha=0.2, 
                    color=palette[strat],
                    linewidth=0
                )

    setup_plot_style(ax, title, ylabel, xticks, xtick_labels)
    ax.legend(loc='upper right', ncol=2, frameon=False, columnspacing=1.0, handletextpad=0.5)
    plt.tight_layout()
    plt.savefig(output_name, format='pdf', bbox_inches='tight', dpi=300)
    print(f"Saved {output_name}")
    plt.close()

def short_num(val, _pos=None):
    """Format axis ticks as 1k / 1M / 1G."""
    for div, suffix in ((1e9, 'G'), (1e6, 'M'), (1e3, 'k')):
        if abs(val) >= div:
            return f'{val / div:g}{suffix}'
    return f'{val:g}'

def plot_bar_metric(df, x_col, y_col, hue_col, hue_order, palette,
                    title, ylabel, output_name, xticks, xtick_labels,
                    figsize=(3.5, 2.6), legend_right=False, short_yticks=False):
    fig, ax = plt.subplots(figsize=figsize)
    sns.barplot(
        x=x_col, y=y_col, hue=hue_col,
        data=df, ax=ax,
        palette=palette, hue_order=hue_order,
        errorbar=None, width=0.9, saturation=1.0
    )
    setup_plot_style(ax, title, ylabel, range(len(xticks)), xtick_labels)
    ax.get_legend().remove()
    if short_yticks:
        ax.yaxis.set_major_formatter(FuncFormatter(short_num))
    if legend_right:
        leg = fig.legend(hue_order,
                         loc='center left', bbox_to_anchor=(0.855, 0.5),
                         ncol=1, frameon=False,
                         fontsize=6, labelspacing=0.5,
                         handletextpad=0.4, handlelength=1.0)
        fig.tight_layout(pad=0.3, rect=(0, 0, 0.85, 1))
    else:
        leg = fig.legend(hue_order,
                         loc='lower center', bbox_to_anchor=(0.5, 0.0),
                         ncol=len(hue_order), frameon=False,
                         fontsize=6, columnspacing=0.8,
                         handletextpad=0.4, handlelength=1.0)
        fig.tight_layout(pad=0.3, rect=(0, 0.10, 1, 1))
    fig.savefig(output_name, format='pdf', bbox_inches='tight',
                bbox_extra_artists=(leg,), dpi=300)
    print(f"Saved {output_name}")
    plt.close()

def plot_latency_analysis(df_raw, hue_order, full_palette, title_suffix, output_name):
    """Generates the breakdown matching the reference script's layout style precisely."""
    if df_raw.empty:
        return

    df_means = df_raw.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].mean().reindex(hue_order)
    
    fig = plt.figure(figsize=(3.5, 2.9)) 
    gs = gridspec.GridSpec(2, 2, width_ratios=[1, 1.5], wspace=0.5, hspace=0.5)
    
    ax_bar = fig.add_subplot(gs[:, 0])
    ax_box_q = fig.add_subplot(gs[0, 1])
    ax_box_i = fig.add_subplot(gs[1, 1])

    strategies = df_means.index
    x_pos = np.arange(len(strategies))
    
    col_queue = COLORBLIND_COLORS[3]
    col_inf = COLORBLIND_COLORS[2]
    
    ax_bar.bar(x_pos, df_means['queue_time_ms'], color=col_queue, label='Queue', width=0.6, alpha=0.9)
    ax_bar.bar(x_pos, df_means['inference_time_ms'], bottom=df_means['queue_time_ms'], 
                    color=col_inf, label='Inference', width=0.6, alpha=0.9)
    
    fig.suptitle(f'Latency Breakdown\n{title_suffix}', fontsize=7, y=1.05)
    
    ax_bar.set_ylabel('Time (ms)')
    ax_bar.set_xticks(x_pos)
    ax_bar.set_xticklabels(strategies, rotation=45, ha='right')
    ax_bar.legend(loc='lower center', bbox_to_anchor=(0.5, 1.02), ncol=2, frameon=False, fontsize=5)
    ax_bar.grid(True, linestyle='--', linewidth=0.5, alpha=0.5, axis='y')
    
    sns.boxplot(
        data=df_raw, x='queue_time_ms', y='Strategy', hue='Strategy', 
        legend=False, ax=ax_box_q, palette=full_palette, order=hue_order,
        fliersize=1, linewidth=0.5, width=0.6, showfliers=False, saturation=1.0
    )
    ax_box_q.set_title('Queue Time Distribution')
    ax_box_q.set_xlabel('')
    ax_box_q.set_ylabel('')
    ax_box_q.tick_params(left=False)
    ax_box_q.grid(True, linestyle='--', linewidth=0.5, alpha=0.5, axis='x')
    plt.setp(ax_box_q.get_yticklabels(), rotation=45, ha='right')

    sns.boxplot(
        data=df_raw, x='inference_time_ms', y='Strategy', hue='Strategy', 
        legend=False, ax=ax_box_i, palette=full_palette, order=hue_order,
        fliersize=1, linewidth=0.5, width=0.6, showfliers=False, saturation=1.0
    )
    ax_box_i.set_title('Inference Time Distribution')
    ax_box_i.set_xlabel('Time (ms)')
    ax_box_i.set_ylabel('')
    ax_box_i.tick_params(left=False)
    ax_box_i.grid(True, linestyle='--', linewidth=0.5, alpha=0.5, axis='x')
    plt.setp(ax_box_i.get_yticklabels(), rotation=45, ha='right')

    fig.tight_layout(rect=[0, 0, 1, 0.90])
    plt.savefig(output_name, format='pdf', bbox_inches='tight', dpi=300)
    print(f"Saved {output_name}")
    plt.close()

def print_summary(df, label):
    print(f"\n{'='*70}")
    print(f"Window Summary for {label} (Averaged across runs)")
    print(f"{'='*70}")
    for index, row in df.iterrows():
        strategy = row['Name'] if 'Name' in row else row.get('Strategy', 'Unknown')
        
        ttft = row.get('Total Time to first token ms mean', 0)
        ttft_std = row.get('Total Time to first token ms std dev', 0)
        latency = row.get('Total Request latency mean', 0)
        latency_std = row.get('Total Request latency std dev', 0)
        inter_token = row.get('Total Inter token latency ms mean', 0)
        inter_token_std = row.get('Total Inter token latency ms std dev', 0)
        tpot = row.get('Total Time per output token ms mean', 0)
        tpot_std = row.get('Total Time per output token ms std dev', 0)
        requests_per_sec = row.get('Total Requests per second mean', 0)
        total = row.get('Total Requests', 0)
        failed = row.get('Errored Requests', 0)
        incomplete = row.get('Incomplete Requests', 0)
        
        metrics = Metrics(
            strategy, ttft, ttft_std, latency, latency_std,
            inter_token, inter_token_std, tpot, tpot_std,
            requests_per_sec, total, failed, incomplete
        )
        summary_str = (f"\nStrategy/Rate: {metrics.strategy} (Window {int(row.get('window_id', 0))})\n"
                       f" TTFT (ms): {metrics.ttft:.2f} ± {metrics.ttft_std:.2f}\n"
                       f" Latency (s): {metrics.latency:.2f} ± {metrics.latency_std:.2f}\n"
                       f" Inter-token time (ms): {metrics.inter_token:.2f} ± {metrics.inter_token_std:.2f}\n"
                       f" Time per output token: {metrics.tpot:.2f} ± {metrics.tpot_std:.2f} ms\n"
                       f" Requests per second: {metrics.requests_per_sec:.2f}\n"
                       f" Total Requests (Avg): {int(metrics.total)}\n"
                       f" Failed Requests (Avg): {int(metrics.failed)}\n"
                       f" Incomplete Requests (Avg): {int(metrics.incomplete)}\n")
        print(summary_str)


def compute_weighted_stats(df, val_col, weight_col='Successful Requests', ddof=1):
    valid = df.dropna(subset=[val_col, weight_col])
    if valid.empty or valid[weight_col].sum() == 0:
        return np.nan, np.nan
    weights, vals = valid[weight_col], valid[val_col]
    mean = np.average(vals, weights=weights)
    if ddof == 0:
        var = np.average((vals - mean) ** 2, weights=weights)
    else:
        v1, v2 = weights.sum(), (weights ** 2).sum()
        denom = v1**2 - v2
        if denom <= 0: return mean, np.nan
        var = (v1 / denom) * np.sum(weights * (vals - mean) ** 2)
    return mean, np.sqrt(var)


def print_global_averages(df_all_runs):
    print(f"\n{'='*70}")
    print("GLOBAL AVERAGES ACROSS ALL WINDOWS AND RUNS (WEIGHTED PER RUN)")
    print(f"{'='*70}")

    latency_metrics = {
        'TTFT (ms)':    'Total Time to first token ms mean',
        'TPOT (ms)':    'Total Time per output token ms mean',
        'ITL (ms)':     'Total Inter token latency ms mean',
        'Latency (s)':  'Total Request latency mean',
    }

    for strategy in sorted(df_all_runs['Strategy'].unique()):
        print(f"\nStrategy: {strategy}")
        df_strat = df_all_runs[df_all_runs['Strategy'] == strategy]

        run_records = []
        for run_id, run_data in df_strat.groupby('run_id'):
            record = {'run_id': run_id}

            # Latency: weighted by Successful Requests
            for friendly_name, col_name in latency_metrics.items():
                if col_name in run_data.columns:
                    w_mean, _ = compute_weighted_stats(
                        run_data, col_name, weight_col='Successful Requests', ddof=0
                    )
                    record[friendly_name] = w_mean

            # Throughput: numerator = Successful Requests, denominator = time from Total Requests
            req_col = 'Total Requests per second mean'
            tok_col = 'Total Tokens per second mean'
            if req_col in run_data.columns:
                valid = run_data[run_data[req_col] > 0].copy()
                successful_reqs = valid['Successful Requests'].sum()

                if not valid.empty and successful_reqs > 0:
                    total_time = (valid['Total Requests'] / valid[req_col]).sum()
                    record['Throughput (Req/s)'] = successful_reqs / total_time

                    if tok_col in valid.columns:
                        total_tokens = (
                            valid[tok_col]
                            * (valid['Total Requests'] / valid[req_col])
                        ).sum()
                        record['Throughput (Tok/s)'] = total_tokens / total_time
                else:
                    record['Throughput (Req/s)'] = 0.0
                    record['Throughput (Tok/s)'] = 0.0

            run_records.append(record)

        run_df = pd.DataFrame(run_records).drop(columns=['run_id'], errors='ignore')

        # Mean and sample std across runs (ddof=1)
        all_metrics = list(latency_metrics.keys()) + ['Throughput (Req/s)', 'Throughput (Tok/s)']
        for friendly_name in all_metrics:
            if friendly_name not in run_df.columns:
                continue
            avg_val = run_df[friendly_name].mean()
            std_val = run_df[friendly_name].std(ddof=1)
            std_val = 0.0 if pd.isna(std_val) else std_val

            if pd.notna(avg_val):
                print(f"  {friendly_name}: {avg_val:.4f} ± {std_val:.4f}")
            else:
                print(f"  {friendly_name}: NaN ± NaN")


def weighted_agg_group(group):
    res = {}
    
    # 1. LATENCY METRICS — weighted by Successful Requests
    latency_metrics = [
        'Total Time to first token ms mean',
        'Total Request latency mean',
        'Total Inter token latency ms mean',
        'Total Time per output token ms mean'
    ]
    for col in latency_metrics:
        if col in group.columns:
            w_mean, w_std = compute_weighted_stats(group, col, weight_col='Successful Requests', ddof=1)
            res[col] = w_mean
            res[col + '_std'] = w_std

    # 2. THROUGHPUT METRICS — numerator = Successful Requests, denominator = time from Total Requests
    if 'Total Requests per second mean' in group.columns:
        valid = group[group['Total Requests per second mean'] > 0]
        successful_reqs = group['Successful Requests'].sum()

        if not valid.empty and successful_reqs > 0:
            total_time = (valid['Total Requests'] / valid['Total Requests per second mean']).sum()

            res['Total Requests per second mean'] = successful_reqs / total_time

            if 'Total Tokens per second mean' in group.columns:
                total_tokens = (
                    valid['Total Tokens per second mean']
                    * (valid['Total Requests'] / valid['Total Requests per second mean'])
                ).sum()
                res['Total Tokens per second mean'] = total_tokens / total_time
        else:
            res['Total Requests per second mean'] = 0
            res['Total Tokens per second mean'] = 0

    # 3. SIMPLE TOTALS (Arithmetic Mean across runs)
    for col in ['Total Requests', 'Successful Requests', 'Errored Requests', 'Incomplete Requests']:
        if col in group.columns:
            res[col] = group[col].mean()
            res[col + '_sum'] = group[col].sum()

    return pd.Series(res)


def process_root_directory(root_dir, output_prefix="comparison"):
    run_dirs = sorted([d for d in os.listdir(root_dir) if os.path.isdir(os.path.join(root_dir, d))])
    if not run_dirs:
        raise ValueError(f"No run subdirectories found in {root_dir}")
    
    dfs_summary_all_runs = []
    dfs_raw_metrics = [] 
    
    # 1. Load Data iteratively across runs and strategies
    for run_id in run_dirs:
        run_path = os.path.join(root_dir, run_id)
        strategies = sorted([d for d in os.listdir(run_path) if os.path.isdir(os.path.join(run_path, d))])
        
        for strategy in strategies:
            full_path = os.path.join(run_path, strategy)
            print(f"Loading Run {run_id} - Strategy {strategy}...")
            
            # Load Summary CSVs
            try:
                df = load_window_results(full_path)
                if not df.empty:
                    df['run_id'] = run_id
                    df['Strategy'] = strategy
                    df = prepare_data(df)
                    dfs_summary_all_runs.append(df)
            except Exception as e:
                print(f"Skipping summary for {strategy} in run {run_id}: {e}")

            # Load Raw vLLM Metrics
            try:
                df_vllm = load_vllm_metrics(full_path)
                if not df_vllm.empty:
                    df_vllm['run_id'] = run_id
                    df_vllm['Strategy'] = strategy
                    dfs_raw_metrics.append(df_vllm)
            except Exception as e:
                print(f"Skipping raw metrics for {strategy} in run {run_id}: {e}")
            
    if not dfs_summary_all_runs and not dfs_raw_metrics:
        print("No valid data found to plot.")
        return
    
    # Process Summary Data (Aggregate across runs)
    if dfs_summary_all_runs:
        df_all_runs = pd.concat(dfs_summary_all_runs, ignore_index=True)
        
        groupby_cols = ['Strategy', 'window_id', 'Name']
        numeric_cols_to_agg = [
            'Total Requests per second mean',
            'Total Tokens per second mean',
            'Total Time to first token ms mean',
            'Total Request latency mean',
            'Total Inter token latency ms mean',
            'Total Time per output token ms mean'
        ]
        other_cols = ['Total Requests', 'Successful Requests', 'Errored Requests', 'Incomplete Requests']

        grouped_df = df_all_runs.groupby(groupby_cols).apply(weighted_agg_group).reset_index()
        
        df_combined = grouped_df[groupby_cols + numeric_cols_to_agg + other_cols].copy()
        
        df_combined['Total Time to first token ms std dev'] = grouped_df['Total Time to first token ms mean_std']
        df_combined['Total Request latency std dev'] = grouped_df['Total Request latency mean_std']
        df_combined['Total Inter token latency ms std dev'] = grouped_df['Total Inter token latency ms mean_std']
        df_combined['Total Time per output token ms std dev'] = grouped_df['Total Time per output token ms mean_std']
        
        df_combined = df_combined.sort_values('window_id')
        
        hue_order = sorted(df_combined['Strategy'].unique())
        color_cycle = itertools.cycle(COLORBLIND_COLORS)
        full_palette = {strat: next(color_cycle) for strat in hue_order}
        
        tick_info = df_combined[['window_id', 'Name']].drop_duplicates().sort_values('window_id')
        xtick_labels = [f"{int(row.window_id)} ({row.Name})" for _, row in tick_info.iterrows()]
        xticks = tick_info['window_id'].values

        plot_bar_metric(df_combined, 'window_id', 'Total Requests per second mean', 'Strategy', hue_order, full_palette,
                        'Throughput (Requests)', 'Req/s', f'{output_prefix}_requests_per_second.pdf', xticks, xtick_labels)

        plot_bar_metric(df_combined, 'window_id', 'Total Tokens per second mean', 'Strategy', hue_order, full_palette,
                        'Throughput (Tokens)', 'Tok/s', f'{output_prefix}_tokens_per_second.pdf', xticks, xtick_labels)

        # Double column variant (7.0in wide, shorter)
        plot_bar_metric(df_combined, 'window_id', 'Total Tokens per second mean', 'Strategy', hue_order, full_palette,
                        'Throughput (Tokens)', 'Tok/s', f'{output_prefix}_tokens_per_second_2col.pdf', xticks, xtick_labels,
                        figsize=(7.0, 2.0))

        # Double column variant with legend stacked on the right
        plot_bar_metric(df_combined, 'window_id', 'Total Tokens per second mean', 'Strategy', hue_order, full_palette,
                        'Throughput (Tokens)', 'Tok/s', f'{output_prefix}_tokens_per_second_2col_legend_right.pdf',
                        xticks, xtick_labels, figsize=(7.0, 1.5), legend_right=True, short_yticks=True)

        plot_single_metric(df_combined, 'window_id', 'Total Time to first token ms mean', 'Total Time to first token ms std dev',
                           'Strategy', hue_order, full_palette, 'TTFT', 'Time (ms)', f'{output_prefix}_ttft.pdf', xticks, xtick_labels)

        plot_single_metric(df_combined, 'window_id', 'Total Request latency mean', 'Total Request latency std dev',
                           'Strategy', hue_order, full_palette, 'Latency', 'Time (s)', f'{output_prefix}_request_latency.pdf', xticks, xtick_labels)

        plot_single_metric(df_combined, 'window_id', 'Total Inter token latency ms mean', 'Total Inter token latency ms std dev',
                           'Strategy', hue_order, full_palette, 'ITL', 'Time (ms)', f'{output_prefix}_inter_token_latency.pdf', xticks, xtick_labels)

        plot_single_metric(df_combined, 'window_id', 'Total Time per output token ms mean', 'Total Time per output token ms std dev',
                           'Strategy', hue_order, full_palette, 'TPOT', 'Time (ms)', f'{output_prefix}_tpot.pdf', xticks, xtick_labels)

        for strategy in hue_order:
            df_strat = df_combined[df_combined['Strategy'] == strategy]
            print_summary(df_strat, strategy)
            
        print_global_averages(df_all_runs)
        
        # LaTeX generation
        df_latex = pd.DataFrame()
        df_latex['window_id'] = df_combined['window_id']
        df_latex['Strategy'] = df_combined['Strategy'].str.replace('_', r'\_')
        df_latex['Arrival Rate'] = df_combined['Name']
        
        def fmt_mean_std(val_mean, val_std, precision=2):
            if pd.isna(val_mean): return 'NaN'
            std_str = f"{val_std:.{precision}f}" if pd.notna(val_std) else "0.00"
            return f"${val_mean:.{precision}f} \\pm {std_str}$"

        df_latex['TTFT (ms)'] = df_combined.apply(lambda r: fmt_mean_std(r['Total Time to first token ms mean'], r['Total Time to first token ms std dev']), axis=1)
        df_latex['Latency (s)'] = df_combined.apply(lambda r: fmt_mean_std(r['Total Request latency mean'], r['Total Request latency std dev']), axis=1)
        
        unique_windows = sorted(df_latex['window_id'].unique())
        for win_id in unique_windows:
            df_subset = df_latex[df_latex['window_id'] == win_id].copy().sort_values('Strategy')
            filename = f"{output_prefix}_window_{win_id}.tex"
            with open(filename, 'w') as f:
                f.write(df_subset.drop(columns=['window_id']).to_latex(index=False, escape=False))
            print(f"Saved LaTeX table for Window {win_id} to {filename}")

    if dfs_raw_metrics:
        print("\nGenerating Queue vs Inference Analysis plots...")
        df_raw_combined = pd.concat(dfs_raw_metrics, ignore_index=True)
        
        unique_strats = sorted(df_raw_combined['Strategy'].unique())
        if 'full_palette' not in locals():
            color_cycle = itertools.cycle(COLORBLIND_COLORS)
            full_palette = {strat: next(color_cycle) for strat in unique_strats}
        
        unique_windows = sorted(df_raw_combined['window_id'].unique())
        for win_id in unique_windows:
            df_win = df_raw_combined[df_raw_combined['window_id'] == win_id]
            plot_latency_analysis(
                df_win, unique_strats, full_palette, 
                title_suffix=f"Window {win_id}",
                output_name=f"{output_prefix}_breakdown_window_{win_id}.pdf"
            )
            
        plot_latency_analysis(
            df_raw_combined, unique_strats, full_palette,
            title_suffix="Global Aggregate (All Windows & Runs)",
            output_name=f"{output_prefix}_breakdown_GLOBAL.pdf"
        )

        print_latency_breakdowns(df_raw_combined)

    if dfs_summary_all_runs:
        print_scheduled_results(root_dir, df_all_runs)


def print_latency_breakdowns(df_raw):
    """Print Mean, Min, P50, P90, P99, Max latency breakdown for queue vs inference"""
    if df_raw.empty: return
    
    def _print_stats(subset, label):
        print(f"\n--- {label} ---")
        print(f"{'Strategy':<15} | {'Queue (ms) [Mean / Min / P50 / P90 / P99 / Max]':<65} | {'Inference (ms) [Mean / Min / P50 / P90 / P99 / Max]':<65}")
        print("-" * 150)
        
        val_mean = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].mean()
        val_min  = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].min()
        p50      = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].median()
        p90      = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].quantile(0.90)
        p99      = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].quantile(0.99)
        val_max  = subset.groupby('Strategy')[['queue_time_ms', 'inference_time_ms']].max()
        
        sorted_strategies = subset['Strategy'].drop_duplicates().sort_values()
        
        for strategy in sorted_strategies:
            if strategy not in p50.index: continue
            
            q_str = (f"{val_mean.loc[strategy,'queue_time_ms']:.4f} / {val_min.loc[strategy,'queue_time_ms']:.4f} / "
                     f"{p50.loc[strategy,'queue_time_ms']:.4f} / {p90.loc[strategy,'queue_time_ms']:.4f} / "
                     f"{p99.loc[strategy,'queue_time_ms']:.4f} / {val_max.loc[strategy,'queue_time_ms']:.4f}")
            i_str = (f"{val_mean.loc[strategy,'inference_time_ms']:.4f} / {val_min.loc[strategy,'inference_time_ms']:.4f} / "
                     f"{p50.loc[strategy,'inference_time_ms']:.4f} / {p90.loc[strategy,'inference_time_ms']:.4f} / "
                     f"{p99.loc[strategy,'inference_time_ms']:.4f} / {val_max.loc[strategy,'inference_time_ms']:.4f}")
            
            print(f"{strategy:<15} | {q_str:<65} | {i_str:<65}")

    print("\n" + "="*150)
    print(" LATENCY BREAKDOWN (QUEUE VS INFERENCE) PER WINDOW - SUMMARY (Mean, Min, P50, P90, P99, Max) ")
    print("="*150)
    
    df_sorted = df_raw.sort_values(by=['window_id', 'Strategy'])
    unique_windows = sorted(df_sorted['window_id'].unique())
    
    for win_id in unique_windows:
        subset = df_sorted[df_sorted['window_id'] == win_id]
        if not subset.empty:
            _print_stats(subset, f"Window {win_id}")
            
    print("\n" + "="*150)
    print(" LATENCY BREAKDOWN (QUEUE VS INFERENCE) GLOBAL - SUMMARY (Mean, Min, P50, P90, P99, Max) ")
    print("="*150)
    _print_stats(df_raw, "GLOBAL AGGREGATE")
    print("="*150 + "\n")




def scheduled_window_metrics(path):
    with open(path) as f:
        benchmark = json.load(f)['benchmarks'][0]
    start, end = benchmark['start_time'], benchmark['end_time']
    counts = benchmark['metrics']['request_totals']
    measured = {}
    for status in ('successful', 'incomplete', 'errored'):
        measured[status] = [
            r for r in benchmark['requests'][status]
            if r['request_start_time'] <= end and r['request_end_time'] >= start
        ]
        if len(measured[status]) != counts[status]:
            raise ValueError("measured request counts do not match GuideLLM")

    successful = measured['successful']
    total = successful + measured['incomplete'] + measured['errored']
    for metric in ('request_latency', 'time_to_first_token_ms'):
        for status, requests in (('successful', successful), ('total', total)):
            if not requests:
                continue
            # Reproduce GuideLLM's published distribution before adjusting any timing.
            values = [r[metric] or 0.0 for r in requests]
            reported = benchmark['metrics'][metric][status]
            expected = (reported['count'], reported['mean'], reported['std_dev'])
            actual = (len(values), np.mean(values), np.std(values))
            if not np.allclose(actual, expected, rtol=1e-8, atol=1e-9):
                raise ValueError(f"{metric} ({status}) does not match GuideLLM")

    if not successful:
        return {'scheduled_requests': 0, 'scheduled_ttft_samples': 0}
    times = pd.DataFrame([
        (r['request_start_time'], r['request_end_time'],
         r['info']['timings'].get('targeted_start'), r['time_to_first_token_ms'])
        for r in successful
    ], columns=['start', 'end', 'target', 'ttft'])
    has_ttft = times['ttft'].notna()
    times = times.apply(pd.to_numeric, errors='coerce')
    times = times.where(np.isfinite(times) & times.ge(0))
    delay = (times['start'] - times['target'].where(times['target'].gt(0))) * 1000
    latency = times['end'].where(times['end'].ge(times['start'])) - times['target']
    latency = latency.where(delay.notna() & latency.ge(0))
    request_ttft = times.loc[has_ttft, 'ttft']
    corrected = request_ttft + delay[has_ttft]
    corrected = corrected.where(corrected.ge(0))
    ttft_complete = not corrected.empty and corrected.notna().all()
    return {
        'scheduled_requests': len(successful),
        'scheduled_ttft_samples': len(request_ttft),
        'scheduled_latency_s': latency.mean() if latency.notna().all() else np.nan,
        'dispatch_delay_ms': delay.mean() if delay.notna().all() else np.nan,
        'request_ttft_ms': request_ttft.mean() if ttft_complete else np.nan,
        'scheduled_ttft_ms': corrected.mean() if ttft_complete else np.nan,
        'early_dispatches': delay.lt(0).sum(),
        'min_dispatch_delay_ms': delay.min(),
    }


def scheduled_run_metrics(windows):
    if sorted(windows['window_id']) != list(range(24)):
        return {}
    metrics = {}
    for metric, weight in (
        ('scheduled_latency_s', 'scheduled_requests'),
        ('dispatch_delay_ms', 'scheduled_requests'),
        ('request_ttft_ms', 'scheduled_ttft_samples'),
        ('scheduled_ttft_ms', 'scheduled_ttft_samples'),
    ):
        if weight not in windows or metric not in windows:
            metrics[metric] = np.nan
            continue
        # A window with no samples is available, and has zero weight for this metric.
        has_samples = windows[weight].gt(0)
        if windows[weight].notna().all() and windows.loc[has_samples, metric].notna().all():
            metrics[metric], _ = compute_weighted_stats(
                windows.loc[has_samples], metric, weight_col=weight, ddof=0
            )
        else:
            metrics[metric] = np.nan
    if 'early_dispatches' in windows:
        metrics['early_dispatches'] = windows['early_dispatches'].sum()
        metrics['min_dispatch_delay_ms'] = windows['min_dispatch_delay_ms'].min()
    return metrics


def print_scheduled_results(root_dir, summary):
    results = []
    issues = []
    for (strategy, run_id), windows in summary.groupby(['Strategy', 'run_id']):
        windows = windows.sort_values('window_id')
        row = {'Strategy': strategy, 'Run': run_id, 'request_ttft_ms': np.nan}
        if windows['window_id'].tolist() == list(range(24)):
            row['Profile'] = tuple(windows['Name'])
            window_metrics = []
            for window_id in windows['window_id']:
                path = os.path.join(root_dir, run_id, strategy, f"window_{window_id}.json")
                try:
                    window_metrics.append(scheduled_window_metrics(path))
                except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
                    issues.append(f"{strategy}/{run_id}/window_{window_id}.json: {e}")
                    window_metrics.append({})
            stats = windows[['window_id']].reset_index(drop=True).join(pd.DataFrame(window_metrics))
            row.update(scheduled_run_metrics(stats))
        results.append(row)
    print_scheduled_summary(pd.DataFrame(results))
    for issue in issues:
        print(f"  Scheduled metrics unavailable for {issue}")


def print_scheduled_summary(runs):
    labels = {
        'scheduled_latency_s': 'Latency from scheduled arrival (s)',
        'dispatch_delay_ms': 'Dispatch delay (ms)',
        'scheduled_ttft_ms': 'TTFT from scheduled arrival (ms)',
    }
    rows = [['Strategy', *labels.values()]]
    for strategy, group in runs.groupby('Strategy'):
        if 'Profile' in group and group['Profile'].nunique() > 1:
            rows.append([f"{strategy} (mixed arrival profiles)", "N/A", "N/A", "N/A"])
            continue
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
    parser = argparse.ArgumentParser(description="Process benchmark results from nested run subdirectories")
    parser.add_argument("root_dir", help="Root directory containing run IDs -> Strategies -> Results")
    parser.add_argument("--output", default="comparison", help="Output prefix for figures and table")
    args = parser.parse_args()

    apply_publication_style()
    process_root_directory(args.root_dir, output_prefix=args.output)