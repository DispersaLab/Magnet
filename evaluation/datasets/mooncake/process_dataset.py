import json
import os
import argparse
import csv
import statistics
from threading import Lock 
from datetime import datetime
from transformers import AutoTokenizer
from itertools import count

request_id_counter = count()

def remove_prefix(text: str, prefix: str) -> str:
    if text.startswith(prefix):
        return text[len(prefix):]
    return text

class RequestGenerator:
    def __init__(self, model_path, origin_dataset_file, processed_dataset_file):
        self._model_path = model_path
        self._origin_dataset_file = origin_dataset_file
        self._processed_dataset_file = processed_dataset_file
        self.block_size = 512
        self.hash_session_id_map = {}
        self.session_id_map_lock = Lock()
        
        self.tokenizer = AutoTokenizer.from_pretrained(
            self._model_path,
            trust_remote_code=True,
            local_files_only=False 
        )
        
        # FORCE LOAD THE CHAT TEMPLATE IF IT EXISTS AS A SEPARATE FILE
        jinja_path = os.path.join(self._model_path, "chat_template.jinja")
        if os.path.exists(jinja_path):
            with open(jinja_path, "r", encoding="utf-8") as f:
                self.tokenizer.chat_template = f.read()
            print(f"[INFO] Manual chat template loaded from: {jinja_path}")
        elif not getattr(self.tokenizer, "chat_template", None):
            print("[WARNING] No chat_template found in tokenizer_config.json or as a separate .jinja file.")

        self.stable_tokens = self._build_stable_token_mapping()

    def _build_stable_token_mapping(self) -> dict:
        stable_mapping = {}
        for token_id in range(1000, min(50000, self.tokenizer.vocab_size)):
            if token_id in self.tokenizer.all_special_ids:
                continue
                
            text = self.tokenizer.decode([token_id])
            reencoded = self.tokenizer.encode(text, add_special_tokens=False)
            if len(reencoded) == 1 and reencoded[0] == token_id:
                stable_mapping[len(stable_mapping)] = token_id 
                if len(stable_mapping) >= 5000:
                    break
                    
        if not stable_mapping:
            raise ValueError("failed to build stable token mapping")
        
        return stable_mapping

    def _get_tokens_for_hash(self, hash_id: int) -> int:
        sample_token_ids = []
        for i in range(32):
            sample_token_ids.append((hash_id + i) % len(self.stable_tokens))
        return sample_token_ids

    def _get_token_for_hash(self, hash_id: int) -> int:
        return self.stable_tokens[hash_id % len(self.stable_tokens)]

    def generate_request(self, record: dict, more_tokens: bool) -> tuple:
        token_ids = []
        remaining = record["input_length"]
        hash_ids = record["hash_ids"]
        request_id = next(request_id_counter)

        if more_tokens:
            for hid in record["hash_ids"][:-1]:
                block_size = min(self.block_size, remaining)
                sample_token_ids = self._get_tokens_for_hash(hid)
                for token_id in sample_token_ids:
                    token_ids.extend([token_id] * int(block_size/len(sample_token_ids)))
                
            if remaining > 0:
                sample_token_ids = self._get_tokens_for_hash(record["hash_ids"][-1])
                same_tokens_len = int(block_size/len(sample_token_ids))
                for token_id in sample_token_ids:
                    if remaining > same_tokens_len:
                        token_ids.extend([token_id] * same_tokens_len) 
                        remaining -= same_tokens_len
                    else:
                        token_ids.extend([token_id] * max(remaining,1))
                        break         
        else:
            for hid in record["hash_ids"][:-1]:
                block_size = min(self.block_size, remaining)
                token_id = self._get_token_for_hash(hid)
                token_ids.extend([token_id] * block_size)
                remaining -= block_size
            
            if remaining > 0:
                token_id = self._get_token_for_hash(record["hash_ids"][-1])
                token_ids.extend([token_id] * remaining)            

        prompts = self.tokenizer.decode(token_ids)
        output_len = record["output_length"]

        # Return the prompt string, output length, AND the exact raw ID count
        return prompts, output_len, len(token_ids)

    def valid_record(self, record):
        valid = True
        if record["timestamp"] < 0 or record["input_length"] <= 0 \
        or record["output_length"] <= 1 or len(record["hash_ids"]) < 1:
            valid = False
        return valid

    def print_statistics(self, pre_input_lengths, post_input_lengths, output_lengths, total_req, unique_req, repeated_req):
        if not post_input_lengths:
            print("No valid records found to compute statistics.")
            return
        
        print("\n" + "="*50)
        print("📊 TOKEN DISTRIBUTION & REQUEST STATISTICS")
        print("="*50)
        print(f"Total processed prompts: {len(post_input_lengths)}\n")
        
        print("--- Pre-Template Input Length Distribution (Raw IDs) ---")
        print(f"  Min:    {min(pre_input_lengths)}")
        print(f"  Max:    {max(pre_input_lengths)}")
        print(f"  Mean:   {statistics.mean(pre_input_lengths):.2f}")
        print(f"  Median: {statistics.median(pre_input_lengths)}")

        print("\n--- Post-Template Input Length Distribution (Tokens) ---")
        print(f"  Min:    {min(post_input_lengths)}")
        print(f"  Max:    {max(post_input_lengths)}")
        print(f"  Mean:   {statistics.mean(post_input_lengths):.2f}")
        print(f"  Median: {statistics.median(post_input_lengths)}")
        
        print("\n--- Output Length Distribution (Tokens) ---")
        print(f"  Min:    {min(output_lengths)}")
        print(f"  Max:    {max(output_lengths)}")
        print(f"  Mean:   {statistics.mean(output_lengths):.2f}")
        print(f"  Median: {statistics.median(output_lengths)}")
        
        print("\n--- Request Uniqueness ---")
        print(f"  Total Requests:    {total_req}")
        print(f"  Unique Requests:   {unique_req}")
        print(f"  Repeated Requests: {repeated_req}")
        print("="*50 + "\n")

    def generate_from_file(self, more_tokens):
        dataset_records = []
        pre_input_lengths = []
        post_input_lengths = []
        output_lengths = []
        
        # New variables to track request uniqueness
        total_requests = 0
        unique_prompts = set()

        with open(self._origin_dataset_file, 'r') as f:
            for line in f:
                record = json.loads(line)
                if not self.valid_record(record):
                    continue
                
                # Unpack the exact raw ID count from generate_request
                raw_prompt, output_len, raw_id_count = self.generate_request(record, more_tokens)
                
                # Track uniqueness
                total_requests += 1
                unique_prompts.add(raw_prompt)

                # 1. Use the exact array length of the generated token IDs
                pre_input_lengths.append(raw_id_count)

                # 2. Apply the chat template
                messages = [{"role": "user", "content": raw_prompt}]
                try:
                    templated_prompt = self.tokenizer.apply_chat_template(
                        messages, tokenize=False, add_generation_prompt=True
                    )
                except Exception as e:
                    print(f"[ERROR] Failed to apply chat template: {e}. Falling back to raw prompt.")
                    templated_prompt = raw_prompt
                
                # 3. Calculate length AFTER applying the chat template
                templated_token_ids = self.tokenizer.encode(templated_prompt)
                input_tok_len = len(templated_token_ids)

                dataset_records.append({
                    "prompt": templated_prompt,
                    "raw_prompt": raw_prompt,  # <-- AGGIUNTO: salviamo il prompt senza template
                    "output_tokens_count": output_len,
                    "input_length": input_tok_len
                })

                post_input_lengths.append(input_tok_len)
                output_lengths.append(output_len)

        # Sort prompts in crescent (ascending) order based on final input token length
        dataset_records.sort(key=lambda x: x["input_length"])

        output_dir = os.path.dirname(self._processed_dataset_file)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        # --- SALVATAGGIO TEMPLATED PROMPTS ---
        with open(self._processed_dataset_file, "w", newline='', encoding='utf-8') as f:
            writer = csv.writer(f, quoting=csv.QUOTE_NONNUMERIC)
            writer.writerow(["prompt", "output_tokens_count"])
            for record in dataset_records:
                writer.writerow([record["prompt"], record["output_tokens_count"]])
                
        print(f"\nSuccessfully saved sorted CSV (templated) to {self._processed_dataset_file}")

        raw_dataset_file = os.path.join(output_dir, "raw_prompts.csv") if output_dir else "raw_prompts.csv"
        
        with open(raw_dataset_file, "w", newline='', encoding='utf-8') as f:
            writer = csv.writer(f, quoting=csv.QUOTE_NONNUMERIC)
            writer.writerow(["prompt", "output_tokens_count"])
            for record in dataset_records:
                writer.writerow([record["raw_prompt"], record["output_tokens_count"]])
                
        print(f"Successfully saved raw prompts CSV to {raw_dataset_file}")
        
        # Calculate repetitions
        unique_requests = len(unique_prompts)
        repeated_requests = total_requests - unique_requests
        
        # Pass the extended lists and values to print_statistics
        self.print_statistics(
            pre_input_lengths, 
            post_input_lengths, 
            output_lengths, 
            total_requests, 
            unique_requests, 
            repeated_requests
        )

def main():
    parser = argparse.ArgumentParser(description="Process dataset for DualMap experiments")
    parser.add_argument('--model_path', type=str, required=True, help='Model path')
    parser.add_argument('--origin_dataset_file', type=str, required=True, help='Dataset type')
    parser.add_argument('--processed_dataset_file', type=str, required=True, help='Processed dataset file')
    args = parser.parse_args()

    model_path = args.model_path
    more_tokens = False
    origin_dataset_file = args.origin_dataset_file
    processed_dataset_file = args.processed_dataset_file
    
    request_generator1 = RequestGenerator(model_path, origin_dataset_file, processed_dataset_file)
    request_generator1.generate_from_file(more_tokens)

if __name__ == "__main__":
    main()