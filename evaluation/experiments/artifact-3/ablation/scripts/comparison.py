#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator
import seaborn as sns
import numpy as np
import os
import glob
import argparse
import json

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

def strategy_order(names):
    """Keep the baseline mode first and its policies together."""
    baseline_mode = 'Only Push LL'.rsplit(' ', 1)[0]
    return sorted(names, key=lambda s: (s.rsplit(' ', 1)[0] != baseline_mode, s))

def place_row(fig, left_in, gaps_in, right_in, bottom, top):
    """Manual 1-row layout: uniform panel width, per-gap inch spacing."""
    W, _ = fig.get_size_inches()
    n = len(gaps_in) + 1
    w = (W - left_in - right_in - sum(gaps_in)) / n
    xs = [left_in]
    for g in gaps_in:
        xs.append(xs[-1] + w + g)
    return [fig.add_axes([x / W, bottom, w / W, top - bottom]) for x in xs]

# --- DATA LOADING & PROCESSING (from guidellm JSON reports) ---

def load_guidellm_window(json_file, w_id, strategy, run_job):
    with open(json_file) as f:
        benchmarks = json.load(f)['benchmarks']

    summary_rows = []
    request_rows = []
    for benchmark in benchmarks:
        metrics = benchmark['metrics']
        counts = benchmark['run_stats']['requests_made']
        # GuideLLM 0.3.1 derives per-request latency and TTFT from these timestamps.
        times = [
            (r['start_time'], r['end_time'], r['scheduler_info'].get('targeted_start_time'),
             1000 * (r['first_token_time'] - r['start_time']))
            for r in benchmark['requests']['successful']
        ]
        scheduled_metrics = scheduled_run_metrics(
            times, counts['successful'], metrics['time_to_first_token_ms']['successful']['count'],
        )
        summary_rows.append({
            'Total Requests per second mean':        metrics['requests_per_second']['total']['mean'],
            'Total Requests per second std dev':     metrics['requests_per_second']['total']['std_dev'],
            'Total Tokens per second mean':          metrics['tokens_per_second']['total']['mean'],
            'Total Tokens per second std dev':       metrics['tokens_per_second']['total']['std_dev'],
            'Total Time to first token ms mean':     metrics['time_to_first_token_ms']['total']['mean'],
            'Total Time to first token ms std dev':  metrics['time_to_first_token_ms']['total']['std_dev'],
            'Total Request latency mean':            metrics['request_latency']['total']['mean'],
            'Total Request latency std dev':         metrics['request_latency']['total']['std_dev'],
            'Total Inter token latency ms mean':     metrics['inter_token_latency_ms']['total']['mean'],
            'Total Inter token latency ms std dev':  metrics['inter_token_latency_ms']['total']['std_dev'],
            'Total Time per output token ms mean':   metrics['time_per_output_token_ms']['total']['mean'],
            'Total Time per output token ms std dev': metrics['time_per_output_token_ms']['total']['std_dev'],
            'Total Requests':      counts['total'],
            'Errored Requests':    counts['errored'],
            'Incomplete Requests': counts['incomplete'],
            'Name': str(w_id),
            'window_id': w_id,
            'Strategy': strategy,
            'Run': run_job,
            **scheduled_metrics,
        })
        for start, end, _, ttft in times:
            request_rows.append({
                'ttft_ms':    ttft,
                'latency_ms': (end - start) * 1000.0,
                'Strategy':   strategy,
                'Run':        run_job,
            })
    return summary_rows, request_rows


def load_guidellm_reports(root_dir):
    """Load every window_*.json (one per run).

    Returns (summary_df, requests_df):
      - summary_df: aggregate means/std from the `total` status distributions.
      - requests_df: per-request ttft_ms / latency_ms (used only for ECDF/percentiles).
    """
    if not os.path.isdir(root_dir):
        raise NotADirectoryError(f"Directory {root_dir} not found.")

    summary_rows = []
    request_rows = []

    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue

        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            if not os.path.isdir(run_path):
                continue

            for json_file in glob.glob(os.path.join(run_path, "window_*.json")):
                try:
                    w_id = int(os.path.basename(json_file)
                               .replace("window_", "").replace(".json", ""))
                    summary, requests = load_guidellm_window(json_file, w_id, strategy, run_job)
                except (OSError, ValueError, KeyError, TypeError) as e:
                    print(f"Warning: Could not load {json_file}: {e}")
                    continue
                summary_rows.extend(summary)
                request_rows.extend(requests)

    if not summary_rows:
        raise ValueError(f"No window_*.json files found in {root_dir}.")

    requests_df = pd.DataFrame(request_rows) if request_rows else pd.DataFrame()
    if requests_df.empty:
        print("Warning: No per-request data found in guidellm JSON reports.")
    return pd.DataFrame(summary_rows), requests_df

def prepare_data(df):
    cols = ['Total Requests per second mean', 'Total Tokens per second mean',
            'Total Time to first token ms mean', 'Total Request latency mean',
            'Total Inter token latency ms mean', 'Total Time per output token ms mean',
            'Total Requests', 'Errored Requests', 'Incomplete Requests']
    if 'Name' in df.columns:
        df['Name'] = df['Name'].astype(str).str.split('@').str[-1]
    for col in cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    # Derive successful requests as weight for latency metrics and req/s numerator
    errored    = df.get('Errored Requests',    pd.Series(0, index=df.index)).fillna(0)
    incomplete = df.get('Incomplete Requests', pd.Series(0, index=df.index)).fillna(0)
    df['Successful Requests'] = (df['Total Requests'] - errored - incomplete).clip(lower=0)
    return df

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

def aggregate_across_runs(df):
    def agg_group(group):
        res = {}

        # Latency metrics — weighted by Successful Requests
        l_cols = {
            'Total Time to first token ms mean':      'Total Time to first token ms std dev',
            'Total Request latency mean':             'Total Request latency std dev',
            'Total Inter token latency ms mean':      'Total Inter token latency ms std dev',
            'Total Time per output token ms mean':    'Total Time per output token ms std dev'
        }
        for m, s in l_cols.items():
            res[m], res[s] = compute_weighted_stats(group, m, weight_col='Successful Requests', ddof=1)

        # Throughput metrics — time-consistent mean + inter-run std dev (ddof=1)
        for c in ['Total Requests per second mean', 'Total Tokens per second mean']:
            v = group.dropna(subset=[c, 'Total Requests'])
            v = v[v[c] > 0]

            if not v.empty:
                # Time denominator from Total Requests (controls window duration)
                times = v['Total Requests'] / v['Total Requests per second mean']
                total_time = times.sum()
                if c == 'Total Requests per second mean':
                    # Numerator: successful requests only
                    res[c] = v['Successful Requests'].sum() / total_time
                else:
                    res[c] = (v[c] * times).sum() / total_time

                # Inter-run std dev: aggregate each run, then std(ddof=1)
                run_values = []
                for _, run_data in group.groupby('Run'):
                    rv = run_data.dropna(subset=[c, 'Total Requests'])
                    rv = rv[rv[c] > 0]
                    if rv.empty:
                        continue
                    r_times = rv['Total Requests'] / rv['Total Requests per second mean']
                    r_total_time = r_times.sum()
                    if c == 'Total Requests per second mean':
                        val = rv['Successful Requests'].sum() / r_total_time
                    else:
                        val = (rv[c] * r_times).sum() / r_total_time
                    run_values.append(val)

                res[c.replace('mean', 'std dev')] = (
                    np.std(run_values, ddof=1) if len(run_values) > 1 else 0.0
                )
            else:
                res[c] = 0
                res[c.replace('mean', 'std dev')] = 0

        for c in ['Total Requests', 'Successful Requests', 'Errored Requests', 'Incomplete Requests']:
            if c in group.columns:
                res[c] = group[c].mean()
        if 'Name' in group.columns:
            res['Name'] = group['Name'].iloc[0]

        return pd.Series(res)

    return df.groupby(['Strategy', 'window_id']).apply(agg_group).reset_index()

# --- METRICS DATA LOADING (from Usagi per-instance --metrics logs) ---

def load_metrics_for_lbr(root_dir):
    """Per-server request counts from metrics_N/ subdirs, for the LIR computation.

    Returns a DataFrame with columns: Strategy, Run, Server, RequestCount.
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
                for csv_file in glob.glob(os.path.join(metrics_dir, "*.csv")):
                    try:
                        total_rows += len(pd.read_csv(csv_file))
                    except Exception as e:
                        print(f"Warning: Could not load {csv_file}: {e}")
                if total_rows > 0:
                    records.append({'Strategy': strategy, 'Run': run_job,
                                    'Server': server_id, 'RequestCount': total_rows})
    if not records:
        print("Warning: No metrics_N/ directories with CSV data found.")
        return pd.DataFrame()
    return pd.DataFrame(records)


def plot_ecdf_combined(requests_df, color_map, output_path):
    """Side-by-side ECDF plots (TTFT and Latency) in a single figure."""
    strategies = strategy_order(requests_df['Strategy'].unique())
    base_w, _ = plt.rcParams['figure.figsize']
    fig, (ax_ttft, ax_lat) = plt.subplots(1, 2, figsize=(base_w, 1.20), sharey=True)

    for col, xlabel, ax, linthresh in [
        ('ttft_ms',    'TTFT (s)',    ax_ttft, 0.01),
        ('latency_ms', 'Latency (s)', ax_lat,  0.1),
    ]:
        for strat in strategies:
            if col not in requests_df.columns:
                continue
            data = requests_df[requests_df['Strategy'] == strat][col].dropna().values / 1000.0
            if len(data) == 0:
                continue
            x = np.sort(data)
            y = np.arange(1, len(x) + 1) / len(x)
            ax.plot(x, y, color=color_map[strat], label=strat, lw=1.0)
        ax.set_xlabel(xlabel)
        ax.set_xscale('symlog', linthresh=linthresh, linscale=0.25)
        ax.set_xlim(left=0)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f'{value:g}' if value else ''))
        ax.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
        for spine in ax.spines.values():
            spine.set_linewidth(0.65)

    ax_ttft.set(ylabel='CDF', ylim=(0, 1), yticks=[0, 0.5, 1])

    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.015),
               ncol=len(strategies), columnspacing=0.8, frameon=False,
               handlelength=1.15, handletextpad=0.4, borderaxespad=0)
    fig.subplots_adjust(left=0.095, right=0.917, bottom=0.35, top=0.936, wspace=0.10)
    fig.savefig(output_path)
    plt.close()


def compute_lbr(lbr_data):
    """Compute LIR = max_load / mean_load per (Strategy, Run).

    'load' = number of requests served by each instance (per-server request
    count from the Usagi metrics_N/ logs). LIR = 1.0 means perfect balance;
    higher means more skew.
    """
    records = []
    for (strat, run), group in lbr_data.groupby(['Strategy', 'Run']):
        counts = group['RequestCount']
        if counts.empty or counts.mean() == 0:
            continue
        lbr = counts.max() / counts.mean()
        records.append({'Strategy': strat, 'Run': run, 'LBR': lbr})
    return pd.DataFrame(records)


def plot_load_ratio(lbr_df, color_map, output_path):
    """Per-run LIR bar plots (one per run index) + summary plot with mean ± std across runs."""
    strategies = strategy_order(lbr_df['Strategy'].unique())

    runs_by_strategy = {
        strat: sorted(lbr_df[lbr_df['Strategy'] == strat]['Run'].unique())
        for strat in strategies
    }
    n_runs = max(len(v) for v in runs_by_strategy.values())
    base_path = output_path.replace('.pdf', '')
    x = np.arange(len(strategies))
    w = 0.6

    # --- Per-run plots ---
    for run_idx in range(n_runs):
        fig, ax = plt.subplots(figsize=(3.5, 2.8))
        for i, strat in enumerate(strategies):
            runs = runs_by_strategy[strat]
            if run_idx >= len(runs):
                continue
            row = lbr_df[(lbr_df['Strategy'] == strat) & (lbr_df['Run'] == runs[run_idx])]
            if row.empty:
                continue
            ax.bar(i, row['LBR'].values[0], w, color=color_map[strat])

        ax.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6, label='Perfect balance')
        ax.set_xticks(x)
        ax.set_xticklabels(strategies, rotation=20, ha='right')
        ax.set_ylabel('LIR')
        ax.set_title(f'LIR — Run {run_idx + 1}')
        ax.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
        fig.tight_layout(pad=0.3)
        fig.savefig(f'{base_path}_run{run_idx + 1}.pdf')
        plt.close()

    # --- Summary plot: mean ± std(ddof=1) across runs ---
    fig, ax = plt.subplots(figsize=(3.5, 2.8))
    for i, strat in enumerate(strategies):
        vals = lbr_df[lbr_df['Strategy'] == strat]['LBR'].values
        mean = vals.mean()
        err  = vals.std(ddof=1) if len(vals) > 1 else 0.0
        ax.bar(i, mean, w, color=color_map[strat], yerr=err, capsize=3, error_kw={'lw': 0.8})

    ax.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6, label='Perfect balance')
    ax.set_xticks(x)
    ax.set_xticklabels(strategies, rotation=20, ha='right')
    ax.set_ylabel('LIR')
    ax.set_title('LIR — mean ± std across runs')
    ax.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    fig.tight_layout(pad=0.3)
    fig.savefig(f'{base_path}_summary.pdf')
    plt.close()

    # --- Print summary ---
    print("\nLoad Imbalance Ratio (LIR = max_load / mean_load, 1.0 = perfect):")
    for strat in strategies:
        vals = lbr_df[lbr_df['Strategy'] == strat]['LBR'].values
        mean = vals.mean()
        err  = vals.std(ddof=1) if len(vals) > 1 else 0.0
        print(f"  {strat:<30} {mean:.4f} ± {err:.4f}")


# --- PLOTTING ---

def analyze_directory(root_dir, output_prefix="comparison"):
    print(f"Loading and processing data from {root_dir}...")
    df_summary, requests_df = load_guidellm_reports(root_dir)
    df_raw = prepare_data(df_summary)
    df_agg = aggregate_across_runs(df_raw).sort_values(['Strategy', 'window_id'])
    strategies = strategy_order(df_agg['Strategy'].unique())

    tick_info = df_agg[['window_id', 'Name']].drop_duplicates().sort_values('window_id')
    xticks_vals = tick_info['window_id'].values
    xtick_labels = [str(int(x)) for x in xticks_vals]
    color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategies)}

    def style_ax(ax, xl, yl, t):
        ax.set_title(t); ax.set_xlabel(xl); ax.set_ylabel(yl)
        ax.set_xticks(xticks_vals); ax.set_xticklabels(xtick_labels, rotation=45, ha='right')
        ax.grid(True, ls='--', lw=0.5, alpha=0.7)

    # 1. Throughput Combined (Manual Bar Plot for Reliable Error Bars)
    fig, axes = plt.subplots(1, 2, figsize=(3.5, 2.0))
    metrics_cfg = [
        ('Total Requests per second mean', 'Total Requests per second std dev', 'Req/s', 'Throughput (Req)'),
        ('Total Tokens per second mean', 'Total Tokens per second std dev', 'Tok/s', 'Throughput (Tok)')
    ]

    for ax, (m, s, yl, t) in zip(axes, metrics_cfg):
        n_strats = len(strategies)
        w = 0.8 / n_strats
        for i, strat in enumerate(strategies):
            d = df_agg[df_agg['Strategy'] == strat]
            x_pos = [np.where(xticks_vals == val)[0][0] + (i - n_strats/2 + 0.5) * w for val in d['window_id']]
            ax.bar(x_pos, d[m], width=w, color=color_map[strat], yerr=d[s].fillna(0), capsize=1.5, error_kw={'lw':0.8})
        style_ax(ax, 'Turn', yl, t)

    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.02), ncol=min(2, len(strategies)), frameon=False)
    fig.tight_layout(rect=[0, 0.15, 1, 1])
    fig.savefig(f'{output_prefix}_throughput_combined.pdf'); plt.close()

    # 2. Combined LIR + Latency/TTFT/TPOT summary (1x4, seconds)
    print("Loading per-instance Usagi metrics for LIR (metrics_N/)...")
    lbr_data = load_metrics_for_lbr(root_dir)
    metrics_color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategy_order(requests_df['Strategy'].unique()))} if not requests_df.empty else {}
    lbr_df = compute_lbr(lbr_data) if not lbr_data.empty else pd.DataFrame()

    fig = plt.figure(figsize=(3.5, 0.95))
    ax_lb, ax_l, ax_tt, ax_tp = place_row(fig, 0.16, [0.26, 0.11, 0.21], 0.02, 0.06, 0.80)

    # Latency in s; TTFT/TPOT converted ms -> s to match the shared Time (s) label
    plot_cfg = [
        (ax_l,  'Total Request latency mean',          'Total Request latency std dev',          1.0,  'Time (s)', 'Latency'),
        (ax_tt, 'Total Time to first token ms mean',   'Total Time to first token ms std dev',   1e-3, '',         'TTFT'),
        (ax_tp, 'Total Time per output token ms mean', 'Total Time per output token ms std dev', 1e-3, '',         'TPOT')
    ]
    strat_x = np.arange(len(strategies))
    for ax, m, s, scale, yl, t in plot_cfg:
        for i, strat in enumerate(strategies):
            d = df_agg[df_agg['Strategy'] == strat]
            val = d[m].mean() * scale
            err = d[s].fillna(0).mean() * scale
            ax.bar(i, val, 0.6, color=color_map[strat], yerr=err, capsize=1.5, error_kw={'lw': 0.8})
        ax.set_title(t)
        ax.set_ylabel(yl)
        ax.set_xticks(strat_x)
        ax.set_xticklabels([])
        ax.grid(True, ls='--', lw=0.5, alpha=0.7)

    # LIR first: dimensionless, no y label shared with the time panels
    if not lbr_df.empty:
        lbr_x = np.arange(len(strategies))
        for i, strat in enumerate(strategies):
            vals = lbr_df[lbr_df['Strategy'] == strat]['LBR'].values
            mean = vals.mean()
            err  = vals.std(ddof=1) if len(vals) > 1 else 0.0
            ax_lb.bar(i, mean, 0.6, color=color_map[strat], yerr=err, capsize=1.5, error_kw={'lw': 0.8})
        ax_lb.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
        ax_lb.set_xticks(lbr_x)
        ax_lb.set_xticklabels([])
        ax_lb.set_title('LIR')
        ax_lb.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    else:
        ax_lb.axis('off')

    for ax in (ax_lb, ax_l, ax_tt, ax_tp):
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 5, 10]))
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, -0.29),
               ncol=min(4, len(strategies)), columnspacing=0.5, frameon=False)
    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf', bbox_inches='tight'); plt.close()

    # 3. ECDF plots (per-request, from JSON) and per-run load ratio (per-server, from Usagi metrics)
    if not requests_df.empty:
        plot_ecdf_combined(requests_df, metrics_color_map, f'{output_prefix}_ecdf.pdf')
    if not lbr_df.empty:
        plot_load_ratio(lbr_df, metrics_color_map, f'{output_prefix}_load_ratio.pdf')
    if not requests_df.empty or not lbr_df.empty:
        print("  -> ECDF TTFT, ECDF Latency, Load Ratio per-run plots saved.")
    else:
        print("  -> Skipping ECDF/LIR plots (no per-request JSON / metrics_N/ files found).")

    # --- PRINT PER-WINDOW SUMMARIES ---
    print(f"\n{'#'*70}\nPER-WINDOW AGGREGATED METRICS\n{'#'*70}")

    for strategy in strategies:
        print(f"\nStrategy: {strategy}")
        print(f" {'Window':<8} | {'TTFT (ms)':<15} | {'Latency (s)':<15} | {'RPS':<15} | {'TPS':<15}")
        print("-" * 75)

        strat_df = df_agg[df_agg['Strategy'] == strategy]

        for _, row in strat_df.iterrows():
            w_id = int(row['window_id'])
            ttft_str = f"{row.get('Total Time to first token ms mean', 0):.2f} ± {row.get('Total Time to first token ms std dev', 0):.2f}"
            lat_str  = f"{row.get('Total Request latency mean', 0):.2f} ± {row.get('Total Request latency std dev', 0):.2f}"
            rps_str  = f"{row.get('Total Requests per second mean', 0):.2f} ± {row.get('Total Requests per second std dev', 0):.2f}"
            tps_str  = f"{row.get('Total Tokens per second mean', 0):.2f} ± {row.get('Total Tokens per second std dev', 0):.2f}"
            print(f" {w_id:<8} | {ttft_str:<15} | {lat_str:<15} | {rps_str:<15} | {tps_str:<15}")

    # --- PRINT GLOBAL SUMMARIES ---
    print(f"\n{'#'*70}\nGLOBAL AGGREGATED METRICS\n"
          f"  Per-run: weighted mean (latencies) / time-consistent (throughput)\n"
          f"  Across runs: mean ± sample std (ddof=1) — reproducibility estimate\n{'#'*70}")

    for strategy in strategies:
        data = df_raw[df_raw['Strategy'] == strategy]
        run_records = []
        for _, run_data in data.groupby('Run'):
            rec = {}
            # Latency: weighted by Successful Requests
            rec['TTFT'], _    = compute_weighted_stats(run_data, 'Total Time to first token ms mean',   weight_col='Successful Requests', ddof=1)
            rec['Latency'], _ = compute_weighted_stats(run_data, 'Total Request latency mean',          weight_col='Successful Requests', ddof=1)
            rec['ITL'], _     = compute_weighted_stats(run_data, 'Total Inter token latency ms mean',   weight_col='Successful Requests', ddof=1)
            rec['TPOT'], _    = compute_weighted_stats(run_data, 'Total Time per output token ms mean', weight_col='Successful Requests', ddof=1)

            # Throughput: numerator = Successful Requests, denominator = time from Total Requests
            v_rps = run_data[(run_data['Total Requests per second mean'] > 0) & run_data['Total Requests'].notna()]
            if not v_rps.empty:
                t_rps = (v_rps['Total Requests'] / v_rps['Total Requests per second mean']).sum()
                rec['RPS'] = v_rps['Successful Requests'].sum() / t_rps
            else:
                rec['RPS'] = np.nan

            v_tps = run_data[(run_data['Total Tokens per second mean'] > 0) & (run_data['Total Requests per second mean'] > 0)]
            if not v_tps.empty:
                t_tps = v_tps['Total Requests'] / v_tps['Total Requests per second mean']
                rec['TPS'] = (v_tps['Total Tokens per second mean'] * t_tps).sum() / t_tps.sum()
            else:
                rec['TPS'] = np.nan

            rec['Total_Reqs']      = run_data['Total Requests'].sum()
            rec['Successful_Reqs'] = run_data['Successful Requests'].sum()
            rec['Errored_Reqs']    = run_data['Errored Requests'].sum() if 'Errored Requests' in run_data else 0
            rec['Incomplete_Reqs'] = run_data['Incomplete Requests'].sum() if 'Incomplete Requests' in run_data else 0
            run_records.append(rec)

        rdf = pd.DataFrame(run_records)
        def _get_stats(c):
            return rdf[c].mean(), (rdf[c].std(ddof=1) if len(rdf) > 1 else 0.0)

        m_ttft,  s_ttft  = _get_stats('TTFT')
        m_lat,   s_lat   = _get_stats('Latency')
        m_itl,   s_itl   = _get_stats('ITL')
        m_tpot,  s_tpot  = _get_stats('TPOT')
        m_rps,   s_rps   = _get_stats('RPS')
        m_tps,   s_tps   = _get_stats('TPS')

        print(f"\nStrategy: {strategy}")
        print(f"  [Global] TTFT (ms):              {m_ttft:.2f} ± {s_ttft:.2f}")
        print(f"  [Global] Latency (s):            {m_lat:.2f} ± {s_lat:.2f}")
        print(f"  [Global] Inter-token time (ms):  {m_itl:.2f} ± {s_itl:.2f}")
        print(f"  [Global] Time per output token:  {m_tpot:.2f} ± {s_tpot:.2f} ms")
        print(f"  [Global] Requests per second:    {m_rps:.2f} ± {s_rps:.2f}")
        print(f"  [Global] Tokens per second:      {m_tps:.2f} ± {s_tps:.2f}")
        print(f"  [Avg per Run] Total Requests:    {int(rdf['Total_Reqs'].mean())}")
        print(f"  [Avg per Run] Successful:        {int(rdf['Successful_Reqs'].mean())}")
        print(f"  [Avg per Run] Errored:           {int(rdf['Errored_Reqs'].mean())}")
        print(f"  [Avg per Run] Incomplete:        {int(rdf['Incomplete_Reqs'].mean())}")

    # --- PRINT PER-REQUEST PERCENTILES (from guidellm JSON per-request data) ---
    if not requests_df.empty:
        print(f"\n{'#'*70}\nPER-REQUEST PERCENTILES (from guidellm JSON)\n{'#'*70}")
        print(f" {'Strategy':<30} | {'Metric':<10} | {'Min':>8} | {'p50':>8} | {'p90':>8} | {'p99':>8} | {'Max':>8}")
        print("-" * 85)
        for strat in sorted(requests_df['Strategy'].unique()):
            s_df = requests_df[requests_df['Strategy'] == strat]
            for col, label in [('ttft_ms', 'TTFT (ms)'), ('latency_ms', 'Lat (ms)')]:
                if col not in s_df.columns:
                    continue
                v = s_df[col].dropna()
                print(f" {strat:<30} | {label:<10} | {v.min():>8.1f} | {v.quantile(0.50):>8.1f} | {v.quantile(0.90):>8.1f} | {v.quantile(0.99):>8.1f} | {v.max():>8.1f}")

    scheduled_runs = []
    for (strategy, run), windows in df_raw.groupby(['Strategy', 'Run']):
        metrics = {}
        if windows['window_id'].tolist() == [0]:
            metrics = {
                name: windows[name].iat[0] for name in (
                    'scheduled_latency_s', 'dispatch_delay_ms', 'scheduled_ttft_ms',
                    'early_dispatches', 'min_dispatch_delay_ms',
                ) if name in windows
            }
        scheduled_runs.append({'Strategy': strategy, 'Run': run, **metrics})
    print_scheduled_summary(pd.DataFrame(scheduled_runs))


def scheduled_run_metrics(requests, n_success, ttft_count):
    times = pd.DataFrame(requests, columns=['start', 'end', 'target', 'ttft'])
    if times.empty or len(times) != n_success:
        return {}
    valid_ttft = times['ttft'].notna()
    times = times.apply(pd.to_numeric, errors='coerce')
    times = times.where(np.isfinite(times) & times.ge(0))
    delay = (times['start'] - times['target'].where(times['target'].gt(0))) * 1000
    latency = times['end'].where(times['end'].ge(times['start'])) - times['target']
    latency = latency.where(delay.notna() & latency.ge(0))
    ttft = (times['ttft'] + delay)[valid_ttft]
    ttft = ttft.where(ttft.ge(0))
    return {
        'scheduled_latency_s': latency.mean() if latency.notna().all() else np.nan,
        'dispatch_delay_ms': delay.mean() if delay.notna().all() else np.nan,
        'scheduled_ttft_ms': ttft.mean() if len(ttft) == ttft_count and ttft.notna().all() else np.nan,
        'early_dispatches': delay.lt(0).sum(),
        'min_dispatch_delay_ms': delay.min(),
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
    parser = argparse.ArgumentParser()
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)
