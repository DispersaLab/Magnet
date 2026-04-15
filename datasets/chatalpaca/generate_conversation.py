#!/usr/bin/env python3
"""
Extract conversations from the alpaca dataset and apply chat template.
Handles both user and assistant (gpt) roles for multi-turn conversations.
Creates a turn-based directory structure with sharded CSVs, generates a combined
publication-style plot, and prints detailed token statistics.
"""
import os
import json
import csv
import uuid
import argparse
import random
import numpy as np
import matplotlib.pyplot as plt
from transformers import AutoTokenizer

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
    """Configure matplotlib for academic papers (double column width for two subplots)"""
    FIG_WIDTH = 3.5
    FIG_HEIGHT = 2.0 

    plt.rcParams.update({
        'figure.figsize': (FIG_WIDTH, FIG_HEIGHT),
        'figure.dpi': 300,
        'font.size': 8,
        'axes.labelsize': 8,
        'axes.titlesize': 8,
        'xtick.labelsize': 7,
        'ytick.labelsize': 7,
        'legend.fontsize': 7,
        'lines.linewidth': 1.0,
        'lines.markersize': 3.0,
        'axes.linewidth': 0.6,
        'xtick.direction': 'in',
        'ytick.direction': 'in',
        'legend.frameon': False,
    })


def apply_chat_template(tokenizer, messages):
    """
    Apply the chat template to messages and return the formatted prompt.
    """
    prompt = tokenizer.apply_chat_template(
        messages,
        tokenize=False,
        add_generation_prompt=True
    )
    return prompt


def process_jsonl_to_csv(input_file, output_file, tokenizer, sample_size=None, seed=42):
    """
    Reads a JSONL file containing conversation data and creates a CSV.
    """
    conversations_data = []
    
    with open(input_file, 'r', encoding='utf-8') as f:
        for line in f:
            if not line.strip():
                continue
            record = json.loads(line)
            conversations_data.append(record)
    
    print(f"Loaded {len(conversations_data)} conversations from {input_file}")
    
    if sample_size is not None:
        if sample_size > len(conversations_data):
            print(f"Warning: Requested sample size ({sample_size}) is larger than available conversations ({len(conversations_data)})")
            sample_size = len(conversations_data)
        
        random.seed(seed)
        conversations_data = random.sample(conversations_data, sample_size)
        print(f"Sampled {sample_size} conversations (seed: {seed})")
    
    csv_data = []
    
    for record in conversations_data:
        record_id = record['id']
        conversation_uuid = str(uuid.uuid4())
        
        for turn in record['conversations']:
            role = turn['from']
            raw_prompt = turn['value']
                
            raw_prompt = raw_prompt.replace('\n', ' ')
            raw_prompt = raw_prompt.replace('\r', ' ')
            raw_prompt = raw_prompt.replace('\t', ' ')
            raw_prompt = ' '.join(raw_prompt.split())

            if not raw_prompt:
                continue
                
            csv_data.append({
                'id': record_id,
                'uuid': conversation_uuid,
                'role': role,
                'prompt': raw_prompt,
                'output_tokens_count': len(tokenizer.tokenize(raw_prompt))
            })
    
    with open(output_file, 'w', newline='', encoding='utf-8') as csvfile:
        fieldnames = ['id', 'uuid', 'role', 'prompt', 'output_tokens_count']
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        for row in csv_data:
            writer.writerow(row)
    
    print(f"Successfully processed {len(csv_data)} turns from {len(conversations_data)} conversations")
    return len(conversations_data), len(csv_data)


def create_turn_based_datasets(input_file, num_shards, tokenizer, min_output_tokens=10):
    """
    Creates the dataset_tmp folder structure, calculates metrics, generates a combined plot,
    and prints detailed statistics including min, max, and percentiles.
    """
    with open(input_file, 'r', encoding='utf-8') as csvfile:
        reader = csv.DictReader(csvfile)
        rows = list(reader)
            
    # Group by conversation UUID
    conversations = {}
    for row in rows:
        conv_uuid = row['uuid']
        if conv_uuid not in conversations:
            conversations[conv_uuid] = []
        conversations[conv_uuid].append(row)
    
    # Global statistics
    total_convs = len(conversations)
    total_user_turns_dataset = 0
    total_input_tokens = 0
    total_output_tokens = 0
    total_generated_samples = 0
    
    # Calculate the maximum number of user turns
    max_user_turns = 0
    for conv in conversations.values():
        user_turns = sum(1 for r in conv if r['role'] in ('human', 'user'))
        total_user_turns_dataset += user_turns
        if user_turns > max_user_turns:
            max_user_turns = user_turns

    base_dir = "dataset_tmp"
    os.makedirs(base_dir, exist_ok=True)
    
    # Tracking variables for plots and metrics
    turn_stats = []
    
    for k in range(1, max_user_turns + 1):
        turn_dir = os.path.join(base_dir, f"{k}_turn")
        os.makedirs(turn_dir, exist_ok=True)
        
        samples_for_k = []
        for conv_uuid, conv_rows in conversations.items():
            user_count = sum(1 for r in conv_rows if r['role'] in ('human', 'user'))
            
            # If the conversation has enough turns, extract up to the k-th user turn
            if user_count >= k:
                messages = []
                current_u_count = 0
                msg_idx = 0
                
                for row in conv_rows:
                    role = 'user' if row['role'] in ('human', 'user') else 'assistant'
                    messages.append({"role": role, "content": row['prompt']})
                    
                    if role == 'user':
                        current_u_count += 1
                    
                    msg_idx += 1
                    
                    if current_u_count == k:
                        break
                
                # Target output tokens
                target_output_tokens = min_output_tokens
                if msg_idx < len(conv_rows) and conv_rows[msg_idx]['role'] in ('gpt', 'assistant'):
                    target_output_tokens = max(min_output_tokens, int(conv_rows[msg_idx]['output_tokens_count']))
                
                fused_prompt = apply_chat_template(tokenizer, messages)
                input_tokens = len(tokenizer.tokenize(fused_prompt))
                
                samples_for_k.append({
                    'id': conv_rows[0]['id'],
                    'uuid': conv_uuid,
                    'prompt': fused_prompt,
                    'output_tokens_count': target_output_tokens,
                    'input_tokens_count': input_tokens
                })
                
                # Update global stats
                total_input_tokens += input_tokens
                total_output_tokens += target_output_tokens
                total_generated_samples += 1
        
        if not samples_for_k:
            continue
            
        n_samples = len(samples_for_k)
        
        # Calculate percentiles and stats using NumPy
        inputs_k = [s['input_tokens_count'] for s in samples_for_k]
        turn_stats.append({
            'turn': k,
            'count': n_samples,
            'avg': np.mean(inputs_k),
            'min': np.min(inputs_k),
            'max': np.max(inputs_k),
            'p25': np.percentile(inputs_k, 25),
            'p50': np.percentile(inputs_k, 50),
            'p75': np.percentile(inputs_k, 75),
            'p90': np.percentile(inputs_k, 90),
            'p99': np.percentile(inputs_k, 99)
        })
            
        # Sharding logic
        n_chunks = n_samples // num_shards if num_shards > 0 else n_samples
        if n_chunks == 0: 
            n_chunks = 1
        
        for i in range(num_shards):
            shard_file = os.path.join(turn_dir, f"shard_{i+1}.csv")
            start_index = i * n_chunks
            end_index = (i + 1) * n_chunks if i < num_shards - 1 else n_samples
            
            shard_data = samples_for_k[start_index:end_index]
            if not shard_data:
                continue
            
            with open(shard_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=['id', 'uuid', 'prompt', 'output_tokens_count'])
                writer.writeheader()
                for row in shard_data:
                    writer.writerow({
                        'id': row['id'],
                        'uuid': row['uuid'],
                        'prompt': row['prompt'],
                        'output_tokens_count': row['output_tokens_count']
                    })
        
        print(f"Generated {n_samples} samples in {turn_dir}/ (distributed across {num_shards} shards)")

    # --- Generate Combined Plot ---
    if turn_stats:
        apply_publication_style()
        
        turns = [s['turn'] for s in turn_stats]
        counts = [s['count'] for s in turn_stats]
        avgs = [s['avg'] for s in turn_stats]
        p25s = [s['p25'] for s in turn_stats]
        p75s = [s['p75'] for s in turn_stats]

        # Use colors from the palette
        c_bar = COLORBLIND_COLORS[5]   # sky blue
        c_line = COLORBLIND_COLORS[1]  # vermillion

        fig, (ax_req, ax_tok) = plt.subplots(1, 2)

        # 1. Subplot: Number of requests per turn (Bar)
        ax_req.bar(turns, counts, color=c_bar)
        ax_req.set_xlabel('Turn Number')
        ax_req.set_ylabel('Number of Requests')
        ax_req.set_title('Requests per Turn')
        ax_req.set_xticks(turns)
        ax_req.grid(True, linestyle='--', linewidth=0.5, alpha=0.7)

        # 2. Subplot: Average Input Tokens per turn (Line + Area)
        ax_tok.plot(turns, avgs, marker='o', linestyle='-', color=c_line, label='Mean')
        ax_tok.fill_between(turns, p25s, p75s, color=c_line, alpha=0.2, linewidth=0, label='25th-75th Pct')
        ax_tok.set_xlabel('Turn Number')
        ax_tok.set_ylabel('Input Tokens')
        ax_tok.set_title('Input Tokens Distribution')
        ax_tok.set_xticks(turns)
        ax_tok.legend(loc='upper left')
        ax_tok.grid(True, linestyle='--', linewidth=0.5, alpha=0.7)

        fig.tight_layout()
        output_name = 'dataset_turn_statistics.pdf'
        fig.savefig(output_name, format='pdf', bbox_inches='tight', dpi=300)
        plt.close(fig)
        print(f"\nPlots combined and saved successfully as '{output_name}'.")

    # --- Print Overview ---
    avg_turns_per_conv = total_user_turns_dataset / total_convs if total_convs > 0 else 0
    avg_input = total_input_tokens / total_generated_samples if total_generated_samples > 0 else 0
    avg_output = total_output_tokens / total_generated_samples if total_generated_samples > 0 else 0

    print("\n" + "="*50)
    print("📊 DATASET GENERATION OVERVIEW")
    print("="*50)
    print(f"Total Conversations: {total_convs}")
    print(f"Avg Conversation Turns (User prompts): {avg_turns_per_conv:.2f}")
    print(f"Global Avg Input Tokens (per turn): {avg_input:.2f}")
    print(f"Global Avg Output Tokens (per turn): {avg_output:.2f}")
    print("="*50 + "\n")
    
    # Detailed turn-by-turn input tokens report
    print("📈 DETAILED INPUT TOKENS STATISTICS BY TURN:")
    for stat in turn_stats:
        print(f"  Turn {stat['turn']} (N={stat['count']}):")
        print(f"    Avg: {stat['avg']:>6.1f} | Min: {stat['min']:>4} | Max: {stat['max']:>4}")
        print(f"    P25: {stat['p25']:>6.1f} | P50 (Med): {stat['p50']:>6.1f} | P75: {stat['p75']:>6.1f} | P90: {stat['p90']:>6.1f} | P99: {stat['p99']:>6.1f}")
        print("    " + "-"*40)
    print("="*50 + "\n")


def main():
    parser = argparse.ArgumentParser(description="Process ChatAlpaca dataset with chat template and turn-based sharding.")
    parser.add_argument("--input-file", type=str, default='chatalpaca-20k.json', help="Path to the input JSONL file.")
    parser.add_argument("--output-file", type=str, default="output.csv", help="Path to the intermediate CSV file.")
    parser.add_argument("--model", type=str, required=True, help="HuggingFace model ID for chat template (e.g., 'meta-llama/Llama-2-7b-chat-hf')")
    parser.add_argument("--sample-size", type=int, help="Number of conversations to sample from the dataset.")
    parser.add_argument("--shards", type=int, default=1, help="Number of shards to split the output into for each turn directory.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for sampling reproducibility (default: 42).")
    parser.add_argument("--min-output-tokens", type=int, default=10, help="Min output tokens per assistant response (default: 10).")

    args = parser.parse_args()
    
    print(f"Loading tokenizer for model: {args.model}")
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    
    # 1. Process from JSONL to flat CSV
    process_jsonl_to_csv(args.input_file, args.output_file, tokenizer, args.sample_size, args.seed)

    # 2. Re-organize into turn-based folders, calculate stats, and generate plots
    create_turn_based_datasets(
        input_file=args.output_file, 
        num_shards=args.shards, 
        tokenizer=tokenizer,
        min_output_tokens=args.min_output_tokens
    )


if __name__ == "__main__":
    main()