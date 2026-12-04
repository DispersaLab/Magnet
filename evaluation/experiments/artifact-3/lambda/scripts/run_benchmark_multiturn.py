#!/usr/bin/env python3
import os
import glob
import pandas as pd
import argparse
import subprocess
import re


def combine_turn_shards(turn_dir, out_path):
    """
    Load all CSV shards in turn_dir and combine them into a single CSV.
    The prompts are already fused by the dataset generator.
    """
    csv_files = sorted(glob.glob(os.path.join(turn_dir, "*.csv")))
    if not csv_files:
        raise FileNotFoundError(f"No CSV shards found in {turn_dir}")
        
    df_list = [pd.read_csv(file) for file in csv_files]
    combined_df = pd.concat(df_list, ignore_index=True)
    combined_df.to_csv(out_path, index=False, encoding='utf-8')
    return len(combined_df)


def run_benchmark(window_id, rate, server, output_path, seed, data_path, profile, use_dataset=True):
    cmd = [
        "guidellm", "benchmark",
        "--target", server,
        "--model", "openai/gpt-oss-20b",
        "--rate-type", profile,
        "--rate", f"{rate:.2f}",
        "--output-path", output_path,
        "--random-seed", str(seed)
    ]

    if use_dataset:
        cmd.append("--data")
        cmd.append(data_path)
        cmd.append("--data-sampler")
        cmd.append("random")
        # Ensure your new dataset columns match these arguments
        cmd.extend(["--data-args", '{"prompt_column": "prompt", "output_tokens_count_column": "output_tokens_count"}'])
    else:
        raise NotImplementedError("Currently only dataset-based benchmark supported")

    print(f"Window {window_id}, Rate {rate:.2f}: Running benchmark with dataset {data_path}", flush=True)
    subprocess.run(cmd, check=True)


def main():
    parser = argparse.ArgumentParser(description="Multiturn benchmark runner for turn-based shards.")
    parser.add_argument("--server", required=True, help="vLLM server URL")
    parser.add_argument("--base-dir", required=True, help="Directory containing the X_turn folders (e.g., dataset_tmp)")
    parser.add_argument("--trace-csv", required=True, help="CSV with columns window_id, arrival_rate")
    parser.add_argument("--seed", type=int, default=42, help="Random seed")
    parser.add_argument("--profile", default="constant", help="Arrival rate type (constant, poisson, etc.)")
    parser.add_argument("--output-dir", required=True, help="Directory to store benchmark outputs")
    parser.add_argument("--output-format", choices=("csv", "json"), default="json")
    args = parser.parse_args()

    os.makedirs(args.output_dir, exist_ok=True)

    # Load workload trace
    trace_df = pd.read_csv(args.trace_csv)
    trace_df = trace_df.sort_values('window_id')

    # Find shard dirs SORTED NUMERICALLY by turns number (1_turn, 2_turn, 3_turn, etc.)
    dir_pattern = re.compile(r'^(\d+)_turn$')
    numbered_dirs = []
    
    if not os.path.exists(args.base_dir):
        raise FileNotFoundError(f"Base directory {args.base_dir} does not exist.")

    for entry in os.listdir(args.base_dir):
        path = os.path.join(args.base_dir, entry)
        if os.path.isdir(path):
            match = dir_pattern.match(entry)
            if match:
                turns_num = int(match.group(1))
                numbered_dirs.append((turns_num, path))
    
    # Sort by turns number (numeric order: 1, 2, 3, ...)
    numbered_dirs.sort(key=lambda x: x[0])
    shard_dirs = [path for _, path in numbered_dirs]
    
    if not shard_dirs:
        raise ValueError(f"No directories matching 'X_turn' found in {args.base_dir}")

    print(f"Found shard directories in numeric order: {[os.path.basename(d) for d in shard_dirs]}", flush=True)

    if len(trace_df) < len(shard_dirs):
        print(f"Warning: Trace dataset has {len(trace_df)} windows, but there are {len(shard_dirs)} turn directories. Some directories will be skipped.")

    # For each run (window), combine shards into a temporary file and run benchmark
    for i, row in enumerate(trace_df.itertuples()):
        if i >= len(shard_dirs):
            print(f"Reached end of available turn directories. Stopping at window {row.window_id}.", flush=True)
            break
            
        window_id = row.window_id
        rate = row.arrival_rate
        turn_dir = shard_dirs[i]
        shard_name = os.path.basename(turn_dir)
        output_path = os.path.join(args.output_dir, f"window_{window_id}.{args.output_format}")

        print(f"\n--- Starting Window {window_id} ({shard_name}) ---", flush=True)
        
        # Combine shards for this specific turn
        temp_combined_path = os.path.join("/tmp", f"temp_combined_window_{window_id}.csv")
        num_samples = combine_turn_shards(turn_dir, temp_combined_path)
        print(f"Combined {num_samples} samples into {temp_combined_path}", flush=True)
        
        # Run Benchmark
        run_benchmark(window_id, rate, args.server, output_path, args.seed, temp_combined_path, args.profile)
        
        # Cleanup
        os.remove(temp_combined_path)

    print("\nAll available benchmarks completed.", flush=True)


if __name__ == "__main__":
    main()