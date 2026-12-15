#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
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

# --- DATA LOADING & PROCESSING ---

def iter_runs(root_dir):
    for strategy in os.listdir(root_dir):
        strategy_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strategy_path):
            continue
        if strategy.startswith("job_"):
            yield os.path.basename(os.path.normpath(root_dir)), strategy, strategy_path
            continue
        for run in os.listdir(strategy_path):
            run_path = os.path.join(strategy_path, run)
            if os.path.isdir(run_path):
                yield strategy, run, run_path


def load_guidellm_window(path, include_scheduled):
    with open(path) as f:
        benchmarks = json.load(f)["benchmarks"]

    rows = []
    for benchmark in benchmarks:
        metrics = benchmark["metrics"]
        counts = benchmark["run_stats"]["requests_made"]
        strategy = benchmark["args"]["strategy"]
        row = {
            "Name": f"{strategy['type_']}@{strategy['rate']:.2f}",
            "Total Requests": counts["total"],
            "Errored Requests": counts["errored"],
            "Incomplete Requests": counts["incomplete"],
        }
        for label, key in (
            ("Requests per second", "requests_per_second"),
            ("Tokens per second", "tokens_per_second"),
            ("Time to first token ms", "time_to_first_token_ms"),
            ("Request latency", "request_latency"),
            ("Inter token latency ms", "inter_token_latency_ms"),
            ("Time per output token ms", "time_per_output_token_ms"),
        ):
            distribution = metrics[key]["total"]
            row[f"Total {label} mean"] = distribution["mean"]
            row[f"Total {label} std dev"] = distribution["std_dev"]
        if include_scheduled:
            times = (
                (r.get("start_time"), r.get("end_time"),
                 (r.get("scheduler_info") or {}).get("targeted_start_time"),
                 r.get("time_to_first_token_ms"))
                for r in benchmark.get("requests", {}).get("successful", [])
            )
            row.update(scheduled_run_metrics(
                times, counts["successful"], metrics["time_to_first_token_ms"]["successful"]["count"],
            ))
        rows.append(row)
    return pd.DataFrame(rows)


def load_all_results(root_dir, include_scheduled=False):
    dataframes = []
    if not os.path.isdir(root_dir):
        raise NotADirectoryError(f"Directory {root_dir} not found.")

    for strategy, run_job, run_path in iter_runs(root_dir):
        # If both reports are present, use the JSON report for that window.
        windows = {
            os.path.splitext(path)[0]: path
            for extension in ("csv", "json")
            for path in glob.glob(os.path.join(run_path, f"window_*.{extension}"))
        }
        for stem, path in sorted(windows.items()):
            try:
                w_id = int(os.path.basename(stem).removeprefix("window_"))
                df = (load_guidellm_window(path, include_scheduled)
                      if path.endswith(".json") else pd.read_csv(path))
                df["window_id"] = w_id
                df["Strategy"] = strategy
                df["Run"] = run_job
                dataframes.append(df)
            except (OSError, ValueError, KeyError, TypeError) as error:
                print(f"Warning: Could not load {path}: {error}")
    if not dataframes:
        raise ValueError(f"No window_*.json or window_*.csv files found in {root_dir}.")
    return pd.concat(dataframes, ignore_index=True)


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

# --- LOAD IMBALANCE (from Usagi per-instance --metrics logs) ---

def load_metrics_for_lbr(root_dir):
    """For each server instance (metrics_N/ subdir) aggregate requests and tokens.

    Returns a DataFrame with columns:
      Strategy, Run, Server, RequestCount, PromptTokens, CompletionTokens,
      CachedTokens, CachePromptTokens, CacheRequests.
    """
    records = []
    for strategy, run_job, run_path in iter_runs(root_dir):
        for server_id in range(1, 5):
            metrics_dir = os.path.join(run_path, f"metrics_{server_id}")
            if not os.path.isdir(metrics_dir):
                continue
            total_rows = 0
            prompt_tokens = 0
            completion_tokens = 0
            cached_tokens = cache_prompt_tokens = cache_requests = 0
            first_arrival, last_completion = np.inf, -np.inf
            workload_requests = timed_requests = 0
            for csv_file in glob.glob(os.path.join(metrics_dir, "*.csv")):
                try:
                    df = pd.read_csv(csv_file)
                    total_rows += len(df)
                    if 'prompt_tokens' in df.columns:
                        prompt_tokens += df['prompt_tokens'].sum()
                    if 'completion_tokens' in df.columns:
                        completion_tokens += df['completion_tokens'].sum()
                    if {'prompt_tokens', 'completion_tokens'}.issubset(df.columns):
                        prompt = pd.to_numeric(df['prompt_tokens'], errors='coerce')
                        completion = pd.to_numeric(df['completion_tokens'], errors='coerce')
                        probe = prompt.eq(2) & completion.eq(1)
                        workload_requests += int((~probe).sum())
                        if 'cached_tokens' in df:
                            cached = pd.to_numeric(df['cached_tokens'], errors='coerce')
                            valid = ~probe & prompt.gt(0) & cached.ge(0) & cached.le(prompt)
                            cached_tokens += cached[valid].sum()
                            cache_prompt_tokens += prompt[valid].sum()
                            cache_requests += valid.sum()
                        if {'timestamp', 'e2e_latency'}.issubset(df.columns):
                            arrival = pd.to_numeric(df['timestamp'], errors='coerce')
                            elapsed = pd.to_numeric(df['e2e_latency'], errors='coerce')
                            finish = arrival + elapsed
                            valid_times = ~probe & arrival.gt(0) & elapsed.ge(0) & np.isfinite(finish)
                            if valid_times.any():
                                first_arrival = min(first_arrival, arrival[valid_times].min())
                                last_completion = max(last_completion, finish[valid_times].max())
                                timed_requests += int(valid_times.sum())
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
                    'CachedTokens': cached_tokens,
                    'CachePromptTokens': cache_prompt_tokens,
                    'CacheRequests': cache_requests,
                    'FirstArrival': first_arrival,
                    'LastCompletion': last_completion,
                    'WorkloadRequests': workload_requests,
                    'TimedRequests': timed_requests,
                })
    if not records:
        print("Warning: No metrics_N/ directories with CSV data found.")
        return pd.DataFrame()
    return pd.DataFrame(records)


def gpu_run_means(run_path, window, run_label):
    first, last = window
    result = []
    for server in range(1, 5):
        for device in range(4):
            name = f"{server}_{device}"
            path = os.path.join(run_path, f"gpu_metrics_{name}.csv")
            if not os.path.isfile(path):
                continue
            try:
                samples = pd.read_csv(path, usecols=["time", "GPU"]).apply(pd.to_numeric, errors="coerce")
            except (OSError, ValueError) as error:
                print(f"Warning: {run_label}: {error}")
                continue
            samples = samples.loc[np.isfinite(samples).all(axis=1)]
            epoch = samples["time"].to_numpy() / 1e9
            gaps = np.diff(epoch)
            within = (epoch[:-1] < last) & (epoch[1:] > first)
            selected = samples.loc[(epoch >= first) & (epoch <= last), "GPU"]
            if (selected.empty or epoch[0] > first + 1.5 or epoch[-1] < last - 1.5
                    or (gaps <= 0).any() or (gaps[within] > 3).any()):
                print(f"Warning: {run_label}: GPU {name} does not cover the Usagi interval")
                continue
            result.append({"GPU": name, "Utilization": selected.mean()})
    return result


def aggregate_gpu_metrics(summary, servers, run_paths):
    server_groups = dict(tuple(servers.groupby(["Strategy", "Run"]))) if not servers.empty else {}
    records = []
    for (strategy, run), windows in summary.groupby(["Strategy", "Run"]):
        run_path = run_paths[strategy, run]
        if not glob.glob(os.path.join(run_path, "gpu_metrics_*.csv")):
            continue
        run_label = f"{strategy}/{run}"
        metrics = server_groups.get((strategy, run), pd.DataFrame())
        if len(metrics) != 4 or windows["window_id"].tolist() != [0]:
            print(f"Warning: {run_label}: GPU coverage needs four Usagi backends and one workload window")
            continue
        expected = windows["Successful Requests"].iat[0]
        valid = metrics["TimedRequests"].sum()
        first, last = metrics["FirstArrival"].min(), metrics["LastCompletion"].max()
        if (valid != expected or valid != metrics["WorkloadRequests"].sum()
                or not np.isfinite(first) or not np.isfinite(last) or first >= last):
            print(f"Warning: {run_label}: invalid Usagi interval ({valid}/{expected} benchmark requests timed)")
            continue
        devices = gpu_run_means(run_path, (first, last), run_label)
        if len(devices) != 16:
            print(f"Warning: {run_label}: GPU coverage {len(devices)}/16")
        records.extend({"Strategy": strategy, **device} for device in devices)
    if not records:
        return pd.DataFrame()
    return (pd.DataFrame(records).groupby(["Strategy", "GPU"])["Utilization"]
            .agg(["mean", "std", "count"]).reset_index())


def plot_gpu_utilization(gpu_stats, color_map, output_prefix):
    gpu_ids = sorted(gpu_stats["GPU"].unique())
    strategies = sorted(gpu_stats["Strategy"].unique())
    fig, ax = plt.subplots(figsize=(6.0, 2.4))
    x = np.arange(len(gpu_ids))
    width = 0.8 / len(strategies)
    for i, strategy in enumerate(strategies):
        device = gpu_stats[gpu_stats["Strategy"] == strategy].set_index("GPU").reindex(gpu_ids)
        pos = x + (i - (len(strategies) - 1) / 2) * width
        ax.bar(pos, device["mean"], width, label=strategy, color=color_map[strategy])
        measured = device["std"].notna().to_numpy()
        ax.errorbar(pos[measured], device["mean"][measured], yerr=device["std"][measured],
                    fmt="none", ecolor="black", capsize=2)
    ax.set_xticks(x, [gpu_id.replace("_", "/") for gpu_id in gpu_ids])
    ax.set_xlabel("Backend / GPU")
    ax.set_ylabel("GPU utilization (%)")
    ax.set_ylim(0, 100)
    ax.legend()
    fig.tight_layout()
    fig.savefig(f"{output_prefix}_gpu_aggregates.pdf", bbox_inches="tight")
    plt.close(fig)


def compute_lbr(lbr_data):
    """LIR = max_load / mean_load across servers per (Strategy, Run).

    Computes LIR for requests, prompt tokens, completion tokens, and total tokens.
    LIR = 1.0 means perfect balance; higher means more skew.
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
        ax.set_ylabel('LIR')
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

# --- PLOTTING ---

def analyze_directory(root_dir, output_prefix="comparison"):
    print(f"Loading and processing data from {root_dir}...")
    df_raw = prepare_data(load_all_results(root_dir, include_scheduled=True))
    run_paths = {(strategy, run): path for strategy, run, path in iter_runs(root_dir)}
    df_agg = aggregate_across_runs(df_raw).sort_values(['Strategy', 'window_id'])
    strategies = sorted(df_agg['Strategy'].unique())
    
    tick_info = df_agg[['window_id', 'Name']].drop_duplicates().sort_values('window_id')
    xticks_vals = tick_info['window_id'].values
    xtick_labels = [str(int(x)) for x in xticks_vals]
    color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategies)}

    print("Loading per-server metrics for LIR...")
    lbr_data = load_metrics_for_lbr(root_dir)
    gpu_stats = aggregate_gpu_metrics(df_raw, lbr_data, run_paths)
    if not gpu_stats.empty:
        plot_gpu_utilization(gpu_stats, color_map, output_prefix)
    lbr_df = compute_lbr(lbr_data) if not lbr_data.empty else pd.DataFrame()
    cache_totals = {}
    if not lbr_data.empty:
        cache_cols = ['CachedTokens', 'CachePromptTokens', 'CacheRequests']
        cache_totals = lbr_data.groupby(['Strategy', 'Run'])[cache_cols].sum().to_dict('index')

    def style_ax(ax, xl, yl, t):
        ax.set_title(t); ax.set_xlabel(xl); ax.set_ylabel(yl)
        ax.set_xticks(np.arange(len(xticks_vals)))
        ax.set_xticklabels(xtick_labels, rotation=45, ha='right')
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
            ax.bar(x_pos, d[m], width=w, color=color_map[strat], yerr=d[s].fillna(0), capsize=2, error_kw={'lw':0.8})
        style_ax(ax, 'Turn', yl, t)

    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, 0.02),
               ncol=(len(strategies) + 1) // 2, frameon=False)
    fig.tight_layout(rect=[0, 0.15, 1, 1])
    fig.savefig(f'{output_prefix}_throughput_combined.pdf', bbox_inches='tight'); plt.close()

    # 2. Combined LIR + Latency/TTFT/TPOT, matching the Chatalpaca layout.
    def place_row(fig, left_in, gaps_in, right_in, bottom, top):
        W, _ = fig.get_size_inches()
        n = len(gaps_in) + 1
        w = (W - left_in - right_in - sum(gaps_in)) / n
        xs = [left_in]
        for g in gaps_in:
            xs.append(xs[-1] + w + g)
        return [fig.add_axes([x / W, bottom, w / W, top - bottom]) for x in xs]

    figure_width = 3.5
    if lbr_df.empty:
        # Remove the LIR panel and its gap, preserving each subplot's width.
        panel_width = (figure_width - 0.16 - 0.02 - sum([0.24, 0.18, 0.24])) / 4
        figure_width -= panel_width + 0.24
    fig = plt.figure(figsize=(figure_width, 0.95))
    if not lbr_df.empty:
        ax_lb, ax_l, ax_tt, ax_tp = place_row(fig, 0.16, [0.24, 0.18, 0.24], 0.02, 0.06, 0.80)
    else:
        ax_l, ax_tt, ax_tp = place_row(fig, 0.16, [0.18, 0.24], 0.02, 0.06, 0.80)

    # Mooncake latency is already in seconds; TTFT and TPOT are in ms.
    plot_cfg = [
        (ax_l,  'Total Request latency mean',          'Total Request latency std dev',          1.0,  'Time (s)', 'Latency'),
        (ax_tt, 'Total Time to first token ms mean',   'Total Time to first token ms std dev',   1e-3, '',         'TTFT'),
        (ax_tp, 'Total Time per output token ms mean', 'Total Time per output token ms std dev', 1e-3, '',         'TPOT'),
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

    if not lbr_df.empty:
        lbr_strategies = sorted(lbr_df['Strategy'].unique())
        for i, strat in enumerate(lbr_strategies):
            vals = lbr_df[lbr_df['Strategy'] == strat]['LBR_total'].dropna().values
            if len(vals) == 0:
                continue
            err = vals.std(ddof=1) if len(vals) > 1 else 0.0
            ax_lb.bar(i, vals.mean(), 0.6, color=color_map[strat],
                      yerr=err, capsize=1.5, error_kw={'lw': 0.8})
        ax_lb.axhline(1.0, color='black', lw=0.8, ls='--', alpha=0.6)
        ax_lb.set_title('LIR')
        ax_lb.set_xticks(np.arange(len(lbr_strategies)))
        ax_lb.set_xticklabels([])
        ax_lb.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)

    for ax in fig.axes:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 5, 10]))

    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, -0.45),
               ncol=(len(strategies) + 1) // 2, frameon=False)
    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf', bbox_inches='tight'); plt.close()

    # 4. Load Imbalance Ratio (LIR) from per-server Usagi metrics (metrics_N/)
    if not lbr_df.empty:
        plot_load_ratio(lbr_df, color_map, f'{output_prefix}_load_ratio.pdf')
        print("  -> LIR per-run + summary plots saved.")
    else:
        print("  -> Skipping LIR plots (no metrics_N/ files found).")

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
        for run, run_data in data.groupby('Run'):
            rec = {'CacheHitRatio': np.nan}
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
            cache = cache_totals.get((strategy, run))
            if cache and cache['CacheRequests'] == rec['Successful_Reqs'] and cache['CachePromptTokens'] > 0:
                rec['CacheHitRatio'] = cache['CachedTokens'] / cache['CachePromptTokens']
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
        cache_runs = rdf.dropna(subset=['CacheHitRatio'])
        if cache_runs.empty:
            print("  [Global] KV-cache hit ratio:    N/A")
        else:
            cache_mean = cache_runs['CacheHitRatio'].mean()
            cache_sd = cache_runs['CacheHitRatio'].std(ddof=1)
            sd_text = f" ± {100 * cache_sd:.2f}" if pd.notna(cache_sd) else " (SD N/A)"
            print(f"  [Global] KV-cache hit ratio:    {cache_mean:.2%}{sd_text}")
        print(f"  [Avg per Run] Total Requests:    {int(rdf['Total_Reqs'].mean())}")
        print(f"  [Avg per Run] Successful:        {int(rdf['Successful_Reqs'].mean())}")
        print(f"  [Avg per Run] Errored:           {int(rdf['Errored_Reqs'].mean())}")
        print(f"  [Avg per Run] Incomplete:        {int(rdf['Incomplete_Reqs'].mean())}")

    scheduled_runs = []
    for (strategy, run), windows in df_raw.groupby(['Strategy', 'Run']):
        metrics = {}
        if windows['window_id'].tolist() == [0]:
            metrics = windows.iloc[0].reindex([
                "scheduled_latency_s", "dispatch_delay_ms", "scheduled_ttft_ms",
            ]).to_dict()
        scheduled_runs.append({'Strategy': strategy, 'Run': run, **metrics})
    print_scheduled_summary(pd.DataFrame(scheduled_runs))
    print("\nGPU utilization in the Usagi request interval (mean / sample SD / n)")
    print("N/A" if gpu_stats.empty else gpu_stats.to_string(index=False, float_format="{:.2f}".format))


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
    parser.add_argument("root_dir", help="Directory containing strategy subfolders or job directories")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)
