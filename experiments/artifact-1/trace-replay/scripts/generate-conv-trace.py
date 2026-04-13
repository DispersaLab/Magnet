#!/usr/bin/env python3
"""
Generate a trace JSON from an Azure LLM Inference Trace CSV (or other traces with the same format).

Usage:
    python generate-conv-trace.py [OPTIONS]

Examples:
    # Basic usage
    python generate-conv-trace.py --dataset AzureLLMInferenceTrace_conv_1week.csv

    # Filter by time range (e.g., 18:00 to 22:00)
    python generate-conv-trace.py --dataset trace.csv --time-range "18:00-22:00"

    # Every 2nd row, limit 5000 requests, specific time window
    python generate-conv-trace.py --dataset trace.csv --time-range "09:00-12:30" --skip 2 --limit 5000

    # Custom output file
    python generate-conv-trace.py --dataset trace.csv --output my_trace.json
"""

import argparse
import json
import os

import pandas as pd
import requests
from transformers import AutoTokenizer

# --- Dataset URLs and filenames ---

SOURCE_TEXT_URL = "https://www.gutenberg.org/files/11/11-0.txt"
DEFAULT_TOKENIZER = "Qwen/Qwen2.5-1.5B"

def load_csv(csv_path: str, skip: int, limit: int | None, time_range: str | None = None) -> pd.DataFrame:
    print(f"Loading CSV: {csv_path}")
    df = pd.read_csv(csv_path)
    df['TIMESTAMP'] = pd.to_datetime(df['TIMESTAMP'], format='mixed', utc=True)
    
    # Filter by time range if provided
    if time_range:
        try:
            start_time, end_time = [t.strip() for t in time_range.split('-')]
            # between_time requires the index to be a DatetimeIndex
            df = df.set_index('TIMESTAMP')
            df = df.between_time(start_time, end_time).reset_index()
            print(f"  After time filter ({time_range}): {len(df):,} rows")
        except ValueError:
            print(f"  Warning: Invalid time range format '{time_range}'. Please use HH:MM-HH:MM. Ignoring filter.")

    df = df.sort_values('TIMESTAMP').reset_index(drop=True)
    print(f"  Total rows available: {len(df):,}")

    if skip > 1:
        df = df.iloc[::skip].reset_index(drop=True)
        print(f"  After skip=1/{skip}: {len(df):,} rows")

    if limit is not None:
        df = df.iloc[:limit].reset_index(drop=True)
        print(f"  After limit={limit}: {len(df):,} rows")

    return df


def load_tokenizer(model_id: str) -> AutoTokenizer:
    print(f"Loading tokenizer: {model_id} ...")
    return AutoTokenizer.from_pretrained(model_id)


def load_source_tokens(tokenizer: AutoTokenizer) -> list[int]:
    print(f"Downloading source text from {SOURCE_TEXT_URL} ...")
    resp = requests.get(SOURCE_TEXT_URL)
    resp.encoding = 'utf-8'
    print("Tokenizing source text ...")
    ids = tokenizer.encode(resp.text, add_special_tokens=False)
    print(f"  Source material: {len(ids):,} tokens")
    return ids


def generate_prompt(token_count: int, tokenizer: AutoTokenizer, source_ids: list[int]) -> str:
    import random
    if token_count <= 0:
        return ""
    total = len(source_ids)
    if token_count > total:
        repeats = token_count // total + 1
        selected = (source_ids * repeats)[:token_count]
    else:
        start = random.randint(0, total - token_count)
        selected = source_ids[start: start + token_count]
    return tokenizer.decode(selected, skip_special_tokens=True, clean_up_tokenization_spaces=False)


# --- Main ---

def main():
    parser = argparse.ArgumentParser(
        description="Generate a trace JSON from the Azure LLM Inference dataset.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        '--dataset', required=True, metavar='CSV',
        help="Path to the Azure LLM Inference Trace CSV file.",
    )
    parser.add_argument(
        '--time-range', type=str, default=None, metavar='HH:MM-HH:MM',
        help="Filter requests by a specific time window (e.g., '18:00-22:00').",
    )
    parser.add_argument(
        '--skip', type=int, default=1, metavar='N',
        help="Keep 1 out of every N rows (1 = keep all, 2 = every 2nd, etc.).",
    )
    parser.add_argument(
        '--limit', type=int, default=None, metavar='N',
        help="Max number of requests to include (applied after --skip).",
    )
    parser.add_argument(
        '--tokenizer', default=DEFAULT_TOKENIZER,
        help="HuggingFace tokenizer model ID for prompt generation.",
    )
    parser.add_argument(
        '--output', default='trace.json',
        help="Output JSON file path (default: trace.json).",
    )
    parser.add_argument(
        '--seed', type=int, default=42,
        help="Random seed for prompt sampling.",
    )
    args = parser.parse_args()

    import random
    random.seed(args.seed)

    csv_path = args.dataset
    output_path = args.output

    # Load and filter
    df = load_csv(csv_path, skip=args.skip, limit=args.limit, time_range=args.time_range)

    # Check if empty after filtering
    if len(df) == 0:
        print("Error: No data left after applying filters. Exiting.")
        return

    # Tokenizer + source material
    tokenizer = load_tokenizer(args.tokenizer)
    source_ids = load_source_tokens(tokenizer)

    # Generate prompts
    print(f"Generating {len(df):,} prompts ...")
    prompts = []
    for i, n_tokens in enumerate(df['ContextTokens']):
        prompts.append(generate_prompt(int(n_tokens), tokenizer, source_ids))
        if (i + 1) % 500 == 0:
            print(f"  {i + 1:,} / {len(df):,}", end='\r')
    print(f"  {len(df):,} / {len(df):,} done.")

    # Build output
    output = [{"Content-Type": "application/json"}]
    t0 = df['TIMESTAMP'].iloc[0]
    for ts, prompt, gen_tokens in zip(df['TIMESTAMP'], prompts, df['GeneratedTokens']):
        # Use offset from first request so timestamps start near 00:00:00
        offset = ts - t0
        h, rem = divmod(int(offset.total_seconds()), 3600)
        m, s = divmod(rem, 60)
        us = offset.microseconds
        output.append({
            "timestamp": f"{h:02d}:{m:02d}:{s:02d}.{us:06d}",
            "data": {
                "prompt": prompt,
                "generated_tokens": int(gen_tokens),
            }
        })

    print(f"Writing {output_path} ...")
    with open(output_path, 'w') as f:
        json.dump(output, f)
    print(f"Done. {len(output) - 1} requests saved to {output_path}")


if __name__ == '__main__':
    main()