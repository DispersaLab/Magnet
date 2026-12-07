#!/usr/bin/env python3
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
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

# --- HOTPATH REPORT ---

def _parse_duration_ms(s):
    """Parse hotpath duration strings ('1.23 ms', '920 µs', '2.31 s') to milliseconds."""
    s = s.strip()
    for suffix, factor in [(' ms', 1.0), (' µs', 1e-3), (' μs', 1e-3),
                            (' ns', 1e-6), (' s', 1e3)]:
        if s.endswith(suffix):
            return float(s[:-len(suffix)]) * factor
    raise ValueError(f"Unknown duration format: {s!r}")

def _parse_rss_gb(s):
    """Parse RSS strings ('49.3 GB', '12.3 MB') to GB."""
    if isinstance(s, (int, float)):
        return s / 1e9
    s = str(s).strip()
    for suffix, factor in [(' GB', 1.0), (' MB', 1/1024), (' KB', 1/1024**2), (' B', 1/1e9)]:
        if s.endswith(suffix):
            return float(s[:-len(suffix)]) * factor
    return float(s) / 1e9

_HOTPATH_FUNCS = {
    'magnet::affinity::wasm::WasmAffinityStrategy::score_instances': 'score_instances',
    'magnet::affinity::wasm::WasmAffinityStrategy::on_backend_event': 'on_backend_event',
    'magnet::routing::state::AppState::select_backend': 'select_backend',
}
_STARTUP_FUNC = 'magnet::affinity::wasm::WasmAffinityStrategy::new'

def load_hotpath_reports(root_dir):
    """Load hotpath_report.json from each run directory.

    Returns a DataFrame with columns:
      Strategy, Run, rss_gb,
      score_instances_avg_ms, score_instances_calls,
      on_backend_event_avg_ms, on_backend_event_calls.
    """
    import json
    records = []
    for strategy in os.listdir(root_dir):
        strat_path = os.path.join(root_dir, strategy)
        if not os.path.isdir(strat_path):
            continue
        for run_job in os.listdir(strat_path):
            run_path = os.path.join(strat_path, run_job)
            hp_file = os.path.join(run_path, 'hotpath_report.json')
            if not os.path.isfile(hp_file):
                continue
            try:
                with open(hp_file) as f:
                    report = json.load(f)
                row = {'Strategy': strategy, 'Run': run_job}
                row['rss_gb'] = _parse_rss_gb(
                    report.get('threads', {}).get('rss_bytes', float('nan'))
                )
                for entry in report.get('functions_timing', {}).get('data', []):
                    key = _HOTPATH_FUNCS.get(entry['name'])
                    if key:
                        row[f'{key}_avg_ms'] = _parse_duration_ms(entry['avg'])
                        row[f'{key}_calls']  = entry.get('calls', 0)
                    if entry['name'] == _STARTUP_FUNC:
                        row['startup_s'] = _parse_duration_ms(entry['avg']) / 1e3
                records.append(row)
            except Exception as e:
                print(f"Warning: could not load {hp_file}: {e}")
    return pd.DataFrame(records) if records else pd.DataFrame()


def compute_hotpath_agg(hp_df):
    """Weighted-average latency across runs (sum(avg*calls)/sum(calls)), mean RSS."""
    rows = []
    for strat, grp in hp_df.groupby('Strategy'):
        row = {'Strategy': strat}
        for func in ('score_instances', 'on_backend_event', 'select_backend'):
            ac, cc = f'{func}_avg_ms', f'{func}_calls'
            if ac in grp and cc in grp:
                w = grp[cc].sum()
                row[f'{func}_wavg_ms'] = (grp[ac] * grp[cc]).sum() / w if w > 0 else float('nan')
                row[f'{func}_std_ms']  = grp[ac].std(ddof=1) if len(grp) > 1 else 0.0
        rss = pd.to_numeric(grp['rss_gb'], errors='coerce').dropna()
        row['rss_gb_mean'] = rss.mean() if len(rss) else float('nan')
        row['rss_gb_std']  = rss.std(ddof=1) if len(rss) > 1 else 0.0
        startup = pd.to_numeric(grp.get('startup_s', pd.Series(dtype=float)), errors='coerce').dropna()
        row['startup_s_mean'] = startup.mean() if len(startup) else float('nan')
        row['startup_s_std']  = startup.std(ddof=1) if len(startup) > 1 else 0.0
        # Contention = select_backend − score_instances (semaphore wait + overhead)
        if 'select_backend_avg_ms' in grp and 'score_instances_avg_ms' in grp:
            contention = grp['select_backend_avg_ms'] - grp['score_instances_avg_ms']
            row['contention_mean_ms'] = contention.mean()
            row['contention_std_ms']  = contention.std(ddof=1) if len(contention) > 1 else 0.0
        rows.append(row)
    return pd.DataFrame(rows)


def plot_hotpath_summary(hp_agg, color_map, output_prefix):
    """1×3 figure: RSS | startup time | WASM function latencies."""
    strategies = sorted(hp_agg['Strategy'].unique())
    x = np.arange(len(strategies))
    w = 0.6

    fig, (ax_rss, ax_start, ax_lat) = plt.subplots(1, 3, figsize=(7.0, 2.5))

    def _set_xlabels(ax):
        ax.set_xticks(x)
        ax.set_xticklabels(strategies, rotation=45, ha='right', fontsize=5)

    # ── Left: RSS ─────────────────────────────────────────────────────────────
    for i, strat in enumerate(strategies):
        r = hp_agg[hp_agg['Strategy'] == strat].iloc[0]
        if not np.isnan(r['rss_gb_mean']):
            ax_rss.bar(i, r['rss_gb_mean'], w,
                       color=color_map.get(strat, COLORBLIND_COLORS[i]),
                       yerr=r['rss_gb_std'], capsize=3, error_kw={'lw': 0.8})
    _set_xlabels(ax_rss)
    ax_rss.set_ylabel('RSS (GB)')
    ax_rss.set_title('Memory (RSS)')
    ax_rss.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)

    # ── Centre: startup time ──────────────────────────────────────────────────
    for i, strat in enumerate(strategies):
        r = hp_agg[hp_agg['Strategy'] == strat].iloc[0]
        val = r.get('startup_s_mean', float('nan'))
        std = r.get('startup_s_std', 0.0)
        if not np.isnan(val):
            ax_start.bar(i, val, w,
                         color=color_map.get(strat, COLORBLIND_COLORS[i]),
                         yerr=std, capsize=3, error_kw={'lw': 0.8})
    _set_xlabels(ax_start)
    ax_start.set_ylabel('Time (s)')
    ax_start.set_title('Startup time')
    ax_start.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)

    # ── Right: WASM latencies (grouped bars per function) ────────────────────
    funcs = [('score_instances', 'score_instances'),
             ('on_backend_event', 'on_backend_event')]
    bar_w = w / len(funcs)
    for j, (fkey, flabel) in enumerate(funcs):
        offset = (j - len(funcs) / 2 + 0.5) * bar_w
        for i, strat in enumerate(strategies):
            r = hp_agg[hp_agg['Strategy'] == strat].iloc[0]
            avg = r.get(f'{fkey}_wavg_ms', float('nan'))
            std = r.get(f'{fkey}_std_ms', 0.0)
            if not np.isnan(avg):
                ax_lat.bar(i + offset, avg, bar_w,
                           color=COLORBLIND_COLORS[j],
                           yerr=std, capsize=2, error_kw={'lw': 0.8},
                           label=flabel if i == 0 else '')
    _set_xlabels(ax_lat)
    ax_lat.set_ylabel('Avg latency (ms)')
    ax_lat.set_title('WASM function latency')
    ax_lat.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    ax_lat.legend(loc='upper right', frameon=False, fontsize=5)

    fig.tight_layout()
    fig.savefig(f'{output_prefix}_hotpath.pdf', bbox_inches='tight')
    plt.close()
    print("  -> Hotpath plot saved.")


# --- LOAD BALANCE RATIO ---

def load_metrics_for_lbr(root_dir):
    """For each server instance (metrics_N/ subdir) aggregate requests and tokens.

    Returns a DataFrame with columns:
      Strategy, Run, Server, RequestCount, PromptTokens, CompletionTokens,
      CachedTokens, CachePromptTokens, CacheRequests.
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
                        'TimedRequests': timed_requests,
                    })
    if not records:
        print("Warning: No metrics_N/ directories with CSV data found.")
        return pd.DataFrame()
    return pd.DataFrame(records)



GPU_METRICS = ["GPU", "memUsed", "memReserved"]
RUN_KEYS = ["Strategy", "Run"]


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


def aggregate_gpu_metrics(summary, samples, servers):
    gpu_groups = dict(tuple(samples.groupby(RUN_KEYS))) if not samples.empty else {}
    server_groups = dict(tuple(servers.groupby(RUN_KEYS))) if not servers.empty else {}
    records = []
    for _, row in summary.iterrows():
        key = tuple(row[name] for name in RUN_KEYS)
        label = "/".join(key)
        expected = row.get("cache_metrics_requests", np.nan)
        if pd.isna(expected):
            expected = row["n_success"]
        try:
            window = usagi_window(server_groups.get(key, pd.DataFrame()), expected, 4)
        except ValueError as error:
            print(f"Warning: {label}: {error}")
            continue
        devices = gpu_run_means(gpu_groups.get(key, pd.DataFrame()), window, label)
        if len(devices) != 4:
            print(f"Warning: {label}: GPU coverage {len(devices)}/4")
        records.extend({**dict(zip(RUN_KEYS, key)), **device} for device in devices)
    runs = pd.DataFrame(records, columns=[*RUN_KEYS, "GPU_ID", "Samples", *GPU_METRICS])
    agg = runs.groupby(["Strategy", "GPU_ID"])[GPU_METRICS].agg(["mean", "std", "count"])
    agg.columns = [f"{metric}_{stat}" for metric, stat in agg.columns]
    return agg.reset_index()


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


# --- PLOTTING ---
def analyze_directory(root_dir, output_prefix):
    print(f"Loading and processing data from {root_dir}...")
    df_summary, df_gpu = load_all_results(root_dir)

    # Sort by strategy
    df_summary = df_summary.sort_values('Strategy').reset_index(drop=True)
    strategies = df_summary['Strategy'].unique()

    # Color mapping for strategies (used in summary plots)
    color_map = {s: COLORBLIND_COLORS[i % len(COLORBLIND_COLORS)] for i, s in enumerate(strategies)}

    # Load and plot hotpath reports
    print("Loading hotpath reports...")
    hp_df = load_hotpath_reports(root_dir)
    if not hp_df.empty:
        hp_agg = compute_hotpath_agg(hp_df)
        plot_hotpath_summary(hp_agg, color_map, output_prefix)
    else:
        print("  -> No hotpath_report.json files found, skipping.")

    # Load LBR data
    print("Loading per-server metrics for LBR...")
    lbr_data = load_metrics_for_lbr(root_dir)
    lbr_df = compute_lbr(lbr_data) if not lbr_data.empty else pd.DataFrame()
    x_positions = np.arange(len(strategies))

    cache_stats = {}
    if not lbr_data.empty:
        cache_cols = ['CachedTokens', 'CachePromptTokens', 'CacheRequests']
        cache_runs = lbr_data.groupby(['Strategy', 'Run'])[cache_cols].sum()
        runs = df_summary.set_index(['Strategy', 'Run'])
        expected = runs.get('cache_metrics_requests', runs['n_success']).fillna(runs['n_success'])
        valid = (cache_runs['CacheRequests'].eq(expected.reindex(cache_runs.index))
                 & cache_runs['CachePromptTokens'].gt(0))
        ratios = cache_runs.loc[valid, 'CachedTokens'] / cache_runs.loc[valid, 'CachePromptTokens']
        cache_stats = ratios.groupby(level='Strategy').agg(['mean', 'std']).to_dict('index')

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
    # 2. Combined LIR + Latency/TTFT/TPOT (1x4, seconds)
    # ---------------------------------------------------------
    def place_row(fig, left_in, gaps_in, right_in, bottom, top):
        W, _ = fig.get_size_inches()
        n = len(gaps_in) + 1
        w = (W - left_in - right_in - sum(gaps_in)) / n
        xs = [left_in]
        for g in gaps_in:
            xs.append(xs[-1] + w + g)
        return [fig.add_axes([x / W, bottom, w / W, top - bottom]) for x in xs]

    fig = plt.figure(figsize=(3.5, 0.95))
    ax_lb, ax_l, ax_tt, ax_tp = place_row(fig, 0.16, [0.24, 0.18, 0.24], 0.02, 0.06, 0.80)

    # ms -> s, shared Time (s) label on the Latency panel
    plot_cfg_latency = [
        (ax_l,  'latency_mean_ms', 1e-3, 'Time (s)', 'Latency'),
        (ax_tt, 'ttft_mean_ms',    1e-3, '',         'TTFT'),
        (ax_tp, 'tpot_mean_ms',    1e-3, '',         'TPOT'),
    ]

    for ax, m, scale, yl, t in plot_cfg_latency:
        for i, strat in enumerate(strategies):
            row = summary_agg[summary_agg['Strategy'] == strat].iloc[0]
            ax.bar(i, row[f'{m}_mean'] * scale, width=0.6, color=color_map[strat],
                   yerr=row[f'{m}_std'] * scale, capsize=1.5, error_kw={'lw': 0.8})
        style_ax(ax, x_positions, strategies, yl, t)

    # LIR panel first: dimensionless, no y label shared with the time panels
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
        style_ax(ax_lb, np.arange(len(lbr_strategies)), lbr_strategies, '', 'LIR')
        ax_lb.grid(True, axis='y', ls='--', lw=0.5, alpha=0.7)
    else:
        ax_lb.axis('off')

    for ax in (ax_lb, ax_l, ax_tt, ax_tp):
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 5, 10]))

    # Two-row legend below the figure, same top-edge gap as the ablation figure
    handles = [Line2D([0], [0], color=color_map[s], lw=1.5) for s in strategies]
    fig.legend(handles, strategies, loc='lower center', bbox_to_anchor=(0.5, -0.45),
               ncol=(len(strategies) + 1) // 2, frameon=False)

    fig.savefig(f'{output_prefix}_latency_ttft_tpot.pdf', bbox_inches='tight')
    plt.close()

    # ---------------------------------------------------------
    # 3. GPU Metrics Processing & Plotting (Grouped Bar Chart)
    # ---------------------------------------------------------
    gpu_agg = aggregate_gpu_metrics(df_summary, df_gpu, lbr_data)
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
        print("Warning: No GPU monitors cover a complete Usagi interval.")

    # ---------------------------------------------------------
    # 4. Load Imbalance Ratio — per-run and summary plots
    # ---------------------------------------------------------
    if not lbr_df.empty:
        plot_load_ratio(lbr_df, color_map, f'{output_prefix}_load_ratio.pdf')
        print("  -> Load ratio per-run and summary plots saved.")
    else:
        print("  -> Skipping LIR plots (no metrics_N/ data found).")

    # --- PRINT GLOBAL SUMMARIES ---
    print(f"\n{'#'*105}\nTEST SUMMARY METRICS\n{'#'*105}")
    print(f"{'Strategy':<15} | {'RPS (mean±std)':<14} | {'TTFT ms (mean±std)':<14} | {'Latency ms (mean±std)':<16} | {'Success Ratio':<20} | {'GPU Util (Per Device)':<25} | {'KV-cache hit ratio'}")
    print("-" * 105)
    
    # Prepare a dictionary to print the average utilization for each GPU to the screen
    gpu_stats = {}
    if not gpu_agg.empty:
        for strat, strat_data in gpu_agg.groupby('Strategy'):
            utils = [f"GPU {row['GPU_ID']}: {row['GPU_mean']:.1f}% (n={row['GPU_count']})"
                     for _, row in strat_data.sort_values('GPU_ID').iterrows()]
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
        cache = cache_stats.get(strat)
        cache_text = "N/A"
        if cache:
            cache_sd = cache['std']
            sd_text = f" ± {100 * cache_sd:.2f}" if pd.notna(cache_sd) else " (SD N/A)"
            cache_text = f"{cache['mean']:.2%}{sd_text}"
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
        # Aggregate LIR table (already printed by plot_load_ratio — skip duplicate)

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
    parser = argparse.ArgumentParser(description="Analyze summary logs and multi-GPU metrics")
    parser.add_argument("root_dir", help="Directory containing strategy subfolders")
    parser.add_argument("--output", default="comparison", help="Output filename prefix")
    args = parser.parse_args()
    
    apply_publication_style()
    analyze_directory(args.root_dir, args.output)
