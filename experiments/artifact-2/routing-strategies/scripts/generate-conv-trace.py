#!/usr/bin/env python3
import argparse
import json
import random
import heapq
from datetime import timedelta

import pandas as pd
from transformers import AutoTokenizer

def load_chat_dataset(chat_path: str) -> tuple:
    print(f"Loading Chat Dataset: {chat_path}")
    with open(chat_path, 'r', encoding='utf-8') as f:
        try:
            raw_data = json.load(f)
        except json.JSONDecodeError:
            f.seek(0)
            raw_data = [json.loads(line) for line in f]
            
    conversations = []
    total_turns = 0
    
    for item in raw_data:
        conv_raw = item.get('conversations', [])
        turns = []
        human_text = None
        
        for msg in conv_raw:
            if msg['from'] == 'human':
                human_text = msg['value']
            elif msg['from'] == 'gpt' and human_text is not None:
                turns.append((human_text, msg['value']))
                total_turns += 1
                human_text = None
                
        if turns:
            conversations.append(turns)
            
    print(f"  Loaded {len(conversations):,} unique conversations from the dataset.")
    print(f"  Total human turns to map: {total_turns:,}")
    return conversations, total_turns

def load_csv_timestamps(csv_path: str, required_turns: int, time_range: str | None = None) -> list:
    print(f"Loading CSV Trace: {csv_path}")
    df = pd.read_csv(csv_path)
    df['TIMESTAMP'] = pd.to_datetime(df['TIMESTAMP'], format='mixed', utc=True)
    
    if time_range:
        try:
            start_time, end_time = [t.strip() for t in time_range.split('-')]
            df = df.set_index('TIMESTAMP')
            df = df.between_time(start_time, end_time).reset_index()
            print(f"  Time filter applied ({time_range}): {len(df):,} rows available")
        except ValueError:
            print(f"  Warning: Invalid time range format '{time_range}'. Ignoring filter.")

    df = df.sort_values('TIMESTAMP').reset_index(drop=True)
    
    # EXACT PROBABILISTIC SAMPLING:
    # We extract the exact same number of timestamps from the CSV as there are turns in the JSON.
    original_len = len(df)
    if original_len > required_turns:
        df = df.sample(n=required_turns, random_state=42).sort_index().reset_index(drop=True)
        print(f"  Sampling applied: Kept exactly {required_turns:,} timestamps out of {original_len:,} to match the dataset.")
        print(f"  (The original traffic burstiness/peaks are mathematically preserved!)")
    elif original_len < required_turns:
        print(f"  Warning: The CSV only has {original_len:,} rows, but {required_turns:,} timestamps are needed.")
        print("  Cyclically extending the trace...")
        # Extension if the CSV is too short
        time_span = df['TIMESTAMP'].iloc[-1] - df['TIMESTAMP'].iloc[0] + timedelta(seconds=1)
        extended = list(df['TIMESTAMP'])
        multiplier = 1
        while len(extended) < required_turns:
            for ts in df['TIMESTAMP']:
                extended.append(ts + time_span * multiplier)
            multiplier += 1
        return extended[:required_turns]

    return df['TIMESTAMP'].tolist()

def main():
    parser = argparse.ArgumentParser(description="Generate a realistic conversational trace matching Azure traffic peaks.")
    parser.add_argument('--csv-dataset', required=True, help="Path to the Azure LLM Inference Trace CSV.")
    parser.add_argument('--chat-dataset', required=True, help="Path to the Chat Alpaca dataset (JSON/JSONL).")
    parser.add_argument('--time-range', type=str, default=None, help="Time window filter (e.g., '18:00-22:00').")
    parser.add_argument('--model', default="openai/gpt-oss-20b", help="HF model ID for the chat template.")
    parser.add_argument('--delay-mean', type=float, default=15.0, help="Mean inter-turn delay in seconds.")
    parser.add_argument('--delay-std', type=float, default=5.0, help="Standard dev. of inter-turn delay in seconds.")
    parser.add_argument('--output', default='trace_conversational.json', help="Output JSON file path.")
    parser.add_argument('--seed', type=int, default=42, help="Random seed for reproducibility.")
    
    args = parser.parse_args()
    random.seed(args.seed)

    # 1. Load the dataset first to know exactly how many timestamps we need
    conversations, total_expected_turns = load_chat_dataset(args.chat_dataset)
    
    if not conversations:
        print("Error: The Chat Dataset is empty.")
        return

    # 2. Load the CSV, sampling exactly the required number of timestamps
    csv_timestamps = load_csv_timestamps(args.csv_dataset, total_expected_turns, args.time_range)

    print(f"Loading Tokenizer: {args.model}")
    tokenizer = AutoTokenizer.from_pretrained(args.model)

    # Initialize the pool of conversations (exactly 1 copy of each)
    pending_convs = list(range(len(conversations)))
    random.shuffle(pending_convs) 
    
    active_followups = []
    results = []
    stats = {"new_conversations": 0, "follow_ups": 0}

    print(f"\nPerforming 1:1 Mapping (Every conversation used exactly once)...")
    
    # Iterate through the N exact timestamps we extracted
    for ts in csv_timestamps:
        
        # Is there a mature follow-up ready to go?
        if active_followups and active_followups[0][0] <= ts:
            _, conv_idx, turn_idx = heapq.heappop(active_followups)
        else:
            # Start a new conversation, if there are any left
            if pending_convs:
                conv_idx = pending_convs.pop(0)
                turn_idx = 0
            else:
                # If there are no more new conversations, it means we are just
                # draining the final follow-ups from the queue. Force the closest one.
                _, conv_idx, turn_idx = heapq.heappop(active_followups)

        # Update Statistics
        if turn_idx == 0: stats["new_conversations"] += 1
        else: stats["follow_ups"] += 1

        conv_turns = conversations[conv_idx]
        
        # Reconstruct history using the Chat Template
        history = []
        for j in range(turn_idx):
            history.append({"role": "user", "content": conv_turns[j][0]})
            history.append({"role": "assistant", "content": conv_turns[j][1]})
            
        history.append({"role": "user", "content": conv_turns[turn_idx][0]})
        
        prompt = tokenizer.apply_chat_template(history, tokenize=False, add_generation_prompt=True)
        gpt_response = conv_turns[turn_idx][1]
        gen_tokens = len(tokenizer.encode(gpt_response))
        
        results.append((ts, prompt, gen_tokens))
        
        # If the conversation has more turns, schedule it into the future
        if turn_idx + 1 < len(conv_turns):
            delay = random.gauss(args.delay_mean, args.delay_std)
            delay = max(1.0, delay) # Prevent negative delays
            target_ts = ts + timedelta(seconds=delay)
            heapq.heappush(active_followups, (target_ts, conv_idx, turn_idx + 1))
            
        if len(results) % 500 == 0:
            print(f"  Mapped {len(results):,} / {total_expected_turns:,} turns", end='\r')

    print(f"\n  Mapping Completed!")
    print(f"  Statistics -> Initial requests (Unique Convs): {stats['new_conversations']:,} | Follow-up turns: {stats['follow_ups']:,}")

    # JSON Output Formatting
    print(f"Saving to {args.output} ...")
    output = [{"Content-Type": "application/json"}]
    t0 = results[0][0] 
    
    for ts, prompt, gen_tokens in results:
        offset = ts - t0
        h, rem = divmod(int(offset.total_seconds()), 3600)
        m, s = divmod(rem, 60)
        us = offset.microseconds
        
        output.append({
            "timestamp": f"{h:02d}:{m:02d}:{s:02d}.{us:06d}",
            "data": {
                "prompt": prompt,
                "generated_tokens": gen_tokens,
            }
        })
        
    with open(args.output, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
        
    print(f"Generated exactly {len(results)} payloads. No data lost, no duplication!")

if __name__ == '__main__':
    main()
