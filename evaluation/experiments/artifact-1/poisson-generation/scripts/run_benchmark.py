#!/usr/bin/env python3

from time import sleep
import pandas as pd
import subprocess
import json
import argparse
import numpy as np

def run_benchmark(window_id, rate, type, data, server, output_dir, seed, max_seconds, backend="text_completions", dataset=False):
    """Run a single GuideLLM benchmark"""
    output_path = f"{output_dir}/window_{window_id}.json"
    
    cmd = [
        "guidellm", "benchmark",
        "--target", server,
        "--model", "Qwen/Qwen2.5-1.5B",
        "--profile", type,
        "--request-type", backend,
        "--rate", f"{rate:.2f}",
        "--max-seconds", f"{max_seconds}",
        "--warmup-percent", "0.1", 
        "--cooldown-percent", "0.1", 
        "--output-path", output_path,
        "--random-seed", f"{seed}"
    ]

    if dataset:
        cmd.extend(["--data", data])
        cmd.extend(["--data-sampler", "random"])
        cmd.extend(["--data-args", '{"prompt_column": "prompt", "output_tokens_count_column": "output_tokens_count"}'])
    else:
        cmd.extend(["--data", json.dumps(data)])
        cmd.extend(["--data-samples", "100000"])
    
    print(f"Window {window_id}: rate={rate:.2f} req/s", flush=True)
    subprocess.run(cmd)


def realistic_workload(server, output_dir, seed, max_seconds, backend="text_completions", trace_path="windows_summary.csv", max_window=None):
    """Run benchmarks based on realistic workload trace"""
    print("Running realistic workload from dataset...", flush=True)
    if max_window is not None:
        print(f"Stopping after window {max_window}", flush=True)

    df = pd.read_csv(trace_path)
    
    for _, row in df.iterrows():
        window_id = int(row['window_id'])
        if max_window is not None and window_id > max_window:
            print(f"Reached max window {max_window}, stopping.", flush=True)
            break
        rate = row['arrival_rate']
        
        # Ensure min_input_tokens and min_output_tokens are not zero
        min_input_tokens = int(row['min_input_tokens'])
        if min_input_tokens == 0:
            min_input_tokens = 5
            
        min_output_tokens = int(row['min_output_tokens'])
        if min_output_tokens == 0:
            min_output_tokens = 5

        data = {
            "prompt_tokens": int(row['avg_input_tokens']),
            "prompt_tokens_min": min_input_tokens,
            "prompt_tokens_max": int(row['max_input_tokens']),
            "prompt_tokens_stdev": int(row['std_dev_input_tokens']),
            "output_tokens": int(row['avg_output_tokens']),
            "output_tokens_stdev": int(row['std_dev_output_tokens']),
            "output_tokens_min": min_output_tokens,
            "output_tokens_max": int(row['max_output_tokens']),
        }

        run_benchmark(window_id, rate, "poisson", data, server, output_dir, seed, max_seconds, backend)
        sleep(30)  # Brief pause between benchmarks


def constant_workload(server, output_dir, min_rate, max_rate, seed, max_seconds, backend="text_completions", num_steps=10, dataset=None):
    """Run benchmarks with constant arrival rates from min to max"""
    print(f"Running constant workload sweep: {min_rate} to {max_rate} req/s ({num_steps} steps)", flush=True)
    
    # Generate linearly spaced rates
    rates = np.linspace(min_rate, max_rate, num_steps)
    
    data = ""
    with_dataset = False
    if dataset is not None:
        data = dataset
        with_dataset = True
    else :   
        # Default token distribution (can be parameterized if needed)
        data = {
            "prompt_tokens": 600,
            "prompt_tokens_min": 200,
            "prompt_tokens_max": 1000,
            "prompt_tokens_stdev": 100,
            "output_tokens": 300,
            "output_tokens_stdev": 100,
            "output_tokens_min": 50,
            "output_tokens_max": 500,
        }
    
    for window_id, rate in enumerate(rates):
        run_benchmark(window_id, rate, "constant", data, server, output_dir, seed, max_seconds, backend, with_dataset)
        sleep(30)  # Brief pause between benchmarks


def warmup(server, output_dir, seed, backend="text_completions", dataset=None):
    """Run a warmup benchmark to stabilize the server"""
    print("Running warmup benchmark...", flush=True)
    
    data = ""
    if dataset is not None:
        data = dataset
    else :   
        # Default token distribution (can be parameterized if needed)
        data = {
            "prompt_tokens": 600,
            "prompt_tokens_min": 200,
            "prompt_tokens_max": 1000,
            "prompt_tokens_stdev": 100,
            "output_tokens": 300,
            "output_tokens_stdev": 100,
            "output_tokens_min": 50,
            "output_tokens_max": 500,
        }

    output_path = f"{output_dir}/warmup.csv"
    cmd = [
        "guidellm", "benchmark",
        "--target", server,
        "--model", "Qwen/Qwen2.5-1.5B",
        "--profile", "sweep",
        "--request-type", backend,
        "--rate", "2",
        "--max-seconds", "60",
        "--warmup-percent", "0.25", 
        "--cooldown-percent", "0.25",
        "--output-path", output_path,
        "--random-seed", f"{seed}"
    ]

    if dataset is not None:
        cmd.extend(["--data", data])
        cmd.extend(["--data-args", '{"prompt_column": "prompt", "output_tokens_count_column": "output_tokens_count"}'])
        cmd.extend(["--data-sampler", "random"])
        cmd.extend(["--data-samples", "10000"])
    else:
        cmd.extend(["--data", json.dumps(data)])
        cmd.extend(["--data-samples", "100000"])

    subprocess.run(cmd)


def main():
    parser = argparse.ArgumentParser(description="Run GuideLLM benchmarks")
    parser.add_argument("--server", required=True, help="vLLM server URL")
    parser.add_argument("--output-dir", required=True, help="Output directory for results")
    parser.add_argument("--type", required=True, choices=["realistic", "constant"], 
                       help="Workload type: realistic (from dataset) or constant (sweep)")
    parser.add_argument("--min-rate", type=float, help="Minimum arrival rate (for constant mode)")
    parser.add_argument("--max-rate", type=float, help="Maximum arrival rate (for constant mode)")
    parser.add_argument("--num-steps", type=int, default=10, 
                       help="Number of rate steps (for constant mode, default: 10)")
    parser.add_argument("--dataset", default="windows_summary.csv", 
                       help="Dataset path (for realistic mode, default: windows_summary.csv)")
    parser.add_argument("--warmup", help="Run warmup benchmark before main benchmarks", action="store_true")
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    parser.add_argument("--prompt-dataset", type=str, required=False, help="Use a dataset with real prompts (Valid only for constant mode)")
    parser.add_argument("--backend", type=str, default="text_completions",
                        choices=["text_completions", "chat_completions"],
                        help="Request type backend to use (default: text_completions)")
    parser.add_argument("--max-window", type=int, default=None,
                        help="Stop after this window ID (inclusive, for realistic mode)")
    parser.add_argument("--max-seconds", type=int, default=300,
                        help="Maximum duration in seconds for each benchmark run (default: 300)")
    
    args = parser.parse_args()

    if args.warmup:
        print("Starting warmup benchmark...", flush=True)
        if args.prompt_dataset:
            warmup(args.server, args.output_dir, args.seed, args.backend, args.prompt_dataset)
        else:
            warmup(args.server, args.output_dir, args.seed, args.backend)
        print("Warmup benchmark completed.", flush=True)
        sleep(30)  # Brief pause before main benchmarks

    print("\nStarting main benchmarks...", flush=True)
    
    if args.type == "realistic":
        realistic_workload(args.server, args.output_dir, args.seed, args.max_seconds, args.backend, args.dataset, args.max_window)
    
    elif args.type == "constant":
        if args.min_rate is None or args.max_rate is None:
            parser.error("--type constant requires --min-rate and --max-rate")
        if args.prompt_dataset:
            constant_workload(args.server, args.output_dir, args.min_rate, args.max_rate, args.seed, args.max_seconds, args.backend, args.num_steps, args.prompt_dataset)
        else:
            constant_workload(args.server, args.output_dir, args.min_rate, args.max_rate, args.seed, args.max_seconds, args.backend)
    
    print("\n✓ All benchmarks completed!", flush=True)


if __name__ == "__main__":
    main()


# TODO: Enable the possibility to change output token distribution from the cli args