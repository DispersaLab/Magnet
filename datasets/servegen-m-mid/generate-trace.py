#!/usr/bin/env python3
"""
Extract windows and arrival rates from ServeGen-generated requests.
"""

from servegen import Category, ClientPool
from servegen.construct import generate_workload
from servegen.utils import get_bounded_rate_fn
import pandas as pd
import argparse
import datetime

def filter_requests_by_length(requests, outlier_percentile=1):
    """
    Filter requests globally to remove outliers based on input and output token lengths.
    """
    if not requests:
        return []

    print(f"Calculating global percentiles to remove {outlier_percentile}% outliers...")
    
    # Extract token data to calculate quantiles
    requests_data = [{'input_tokens': r.data['input_tokens'], 'output_tokens': r.data['output_tokens']} for r in requests]
    df = pd.DataFrame(requests_data)
    
    input_q_low = df['input_tokens'].quantile(outlier_percentile / 100)
    input_q_high = df['input_tokens'].quantile(1 - outlier_percentile / 100)
    output_q_low = df['output_tokens'].quantile(outlier_percentile / 100)
    output_q_high = df['output_tokens'].quantile(1 - outlier_percentile / 100)
    
    print(f"  Allowed input_tokens:  {input_q_low:.0f} to {input_q_high:.0f}")
    print(f"  Allowed output_tokens: {output_q_low:.0f} to {output_q_high:.0f}")

    # Apply filter to the original requests list
    filtered_requests = [
        r for r in requests 
        if (input_q_low <= r.data['input_tokens'] <= input_q_high) and 
           (output_q_low <= r.data['output_tokens'] <= output_q_high)
    ]
    
    print(f"Filtered out {len(requests) - len(filtered_requests)} requests.\n")
    return filtered_requests

def extract_windows_and_rates(requests, window_size_seconds=60):
    """
    Extract time windows and arrival rates from pre-filtered requests.
    """
    
    window_size_seconds = window_size_seconds * 60  # Scale
    
    # Extract request data into a list of dicts
    requests_data = []
    for r in requests:
        requests_data.append({
            'timestamp': r.timestamp,
            'input_tokens': r.data['input_tokens'],
            'output_tokens': r.data['output_tokens']
        })
    
    # Convert to DataFrame
    df = pd.DataFrame(requests_data)
    
    print("DataFrame info (Filtered Workload):")
    print(f"  Rows: {len(df)}")
    print(f"  Columns: {df.columns.tolist()}")
    print(f"  Timestamp range: {df['timestamp'].min():.2f} to {df['timestamp'].max():.2f}")
    print()
    
    # Group into windows
    max_time = df['timestamp'].max()
    windows = []
    
    for window_start in range(0, int(max_time) + window_size_seconds, window_size_seconds):
        window_end = window_start + window_size_seconds
        
        # Filter requests in this window
        window_requests = df[(df['timestamp'] >= window_start) & 
                            (df['timestamp'] < window_end)]
        
        if len(window_requests) == 0:
            continue
        
        # Compute statistics on the already filtered data
        count = len(window_requests)
        rate = count / window_size_seconds
        
        windows.append({
            'window_id': len(windows),
            'start_time': window_start,
            'end_time': window_end,
            'request_count': count,
            'arrival_rate': rate,
            'avg_input_tokens': window_requests['input_tokens'].mean(),
            'avg_output_tokens': window_requests['output_tokens'].mean(),
            'min_input_tokens': window_requests['input_tokens'].min(),
            'min_output_tokens': window_requests['output_tokens'].min(),
            'max_input_tokens': window_requests['input_tokens'].max(),
            'max_output_tokens': window_requests['output_tokens'].max(),
            'std_dev_input_tokens': window_requests['input_tokens'].std(),
            'std_dev_output_tokens': window_requests['output_tokens'].std()
        })
    
    return windows

def main():
    parser = argparse.ArgumentParser(description="Generate a workload trace for a 24-hour period.")
    parser.add_argument("--window-size-seconds", type=int, default=60, help="Size of the time window in seconds.")
    parser.add_argument("--model", type=str, default="m-mid", choices=["m-small", "m-mid", "m-large"], help="Model to use for the client pool.")
    parser.add_argument("--maximum-rate", type=float, default=100.0, help="Maximum request rate in req/s.")
    parser.add_argument("--windows-output", type=str, default="windows_summary.csv", help="Output file for the generated trace.")
    parser.add_argument("--outlier-percentile", type=float, default=1.0, help="Percentile to filter outliers (default: 1%).")
    args = parser.parse_args()

    # Load client data
    print("Loading client pool...")
    pool = ClientPool(Category.LANGUAGE, args.model)
    print(f"Loaded {len(pool.clients)} clients.\n")

    # Create view for a full day
    print("Creating view for entire day...")
    view = pool.span(0, 86400)

    # Generate workload with bounded rate
    print(f"Generating workload with bounded rate (max {args.maximum_rate} req/s)...")
    rate_fn = get_bounded_rate_fn(view, args.maximum_rate)
    raw_requests = generate_workload(view, rate_fn, duration=86400, seed=0)
    print(f"Generated {len(raw_requests)} raw requests.\n")
    
    # ---------------------------------------------------------
    # NEW: Apply filter BEFORE saving workload.csv
    # ---------------------------------------------------------
    requests = filter_requests_by_length(raw_requests, outlier_percentile=args.outlier_percentile)
    print(f"Proceeding with {len(requests)} filtered requests.\n")
    
    # Save raw workload custom format
    output_file = "workload.csv"
    print(f"Saving filtered workload to {output_file}...")
    
    # Base datetime: 2024-05-12 00:00:00 UTC
    base_time = datetime.datetime(2024, 5, 12, 0, 0, 0, tzinfo=datetime.timezone.utc)
    
    with open(output_file, 'w') as f:
        # Write the exact header requested
        f.write("TIMESTAMP,ContextTokens,GeneratedTokens\n")
        for r in requests: # using the filtered requests
            # Add the request timestamp (seconds) to the base time
            req_time = base_time + datetime.timedelta(seconds=r.timestamp)
            # Format time as 'YYYY-MM-DD HH:MM:SS.mmmmmm' and append '+00:00'
            time_str = req_time.strftime('%Y-%m-%d %H:%M:%S.%f') + "+00:00"
            
            # Write the row
            f.write(f"{time_str},{r.data['input_tokens']},{r.data['output_tokens']}\n")
    
    # Extract windows and rates
    print(f"\nExtracting windows and arrival rates (window_size={args.window_size_seconds}s)...")
    windows = extract_windows_and_rates(requests, window_size_seconds=args.window_size_seconds)
    
    # Display results
    print(f"\n{'='*90}")
    print(f"{'Window':<8} {'Time Range':<20} {'Requests':<12} {'Rate (req/s)':<15} {'Avg Input':<12} {'Avg Output':<12}")
    print(f"{'='*90}")
    
    for w in windows:
        time_range = f"{w['start_time']}-{w['end_time']}"
        print(f"{w['window_id']:<8} {time_range:<20} {w['request_count']:<12} "
              f"{w['arrival_rate']:<15.2f} {w['avg_input_tokens']:<12.0f} {w['avg_output_tokens']:<12.0f}")
    
    # Save window summary to CSV
    windows_df = pd.DataFrame(windows)
    windows_df.to_csv(args.windows_output, index=False)
    print(f"\n{'='*90}")
    print(f"Window summary saved to {args.windows_output}\n")
    

if __name__ == "__main__":
    main()