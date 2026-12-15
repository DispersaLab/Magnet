# Mooncake Tool&Agent Trace Dataset

This directory contains the tooling to generate a processed request trace dataset from the Mooncake Tool&Agent workload, suitable for LLM serving benchmarks.

## Overview

The pipeline takes a raw JSONL trace file (`toolagent_trace.jsonl`) containing Tool&Agent request records (with hash-based token representations, input/output lengths, and timestamps), reconstructs synthetic prompts using a tokenizer, applies a chat template, and outputs a CSV file ready for use in benchmarks.

The source trace is from the [DualMap evaluation dataset](https://github.com/ASISys/DualMap/blob/main/evaluation/dataset/toolagent_trace.jsonl) and is already provided in this directory. The generator reconstructs prompts from 512-token source blocks and filters out requests with an output budget of one token or less. The [Tool&Agent comparison](../../experiments/artifact-3/comparison-mooncake/README.md) replays the resulting workload at 50 req/s.

## Prerequisites

- Python 3.8+
- Internet access (first run only, to download the tokenizer files from Hugging Face)
- Hugging Face access to `openai/gpt-oss-20b` (tokenizer/vocab files only — no weights are downloaded)

## Generate the Dataset

Run the generation script from this directory:

```bash
bash gen_dataset.sh
```

The script will:

1. Create a Python virtual environment (`venv/`) and install dependencies from `requirements.txt`
2. Download the tokenizer and vocabulary files for `openai/gpt-oss-20b` into `models/openai/gpt-oss-20b/` (only config, tokenizer, and vocab files — no model weights)
3. Process `toolagent_trace.jsonl` through `process_dataset.py`, producing the output CSV files

## Output Files

Both output files share the same columns: `prompt`, `output_tokens_count`.

| File                              | Description                                                            |
|-----------------------------------|------------------------------------------------------------------------|
| `./processed_toolagent_trace.csv` | Chat-template applied prompts, sorted by ascending input token length. |
| `./raw_prompts.csv`               | Same records, without applying the chat template.                      |

At the end of processing, the script prints token distribution statistics (input/output lengths, pre/post chat-template sizes) and request uniqueness counts.

## Processing Details

`process_dataset.py` reads each record from `toolagent_trace.jsonl`. Each record contains:

- `timestamp` — request arrival time
- `input_length` — number of input tokens
- `output_length` — number of output tokens to generate
- `hash_ids` — list of hash identifiers used to deterministically reconstruct a synthetic token sequence

The script reconstructs a token sequence from `hash_ids` using a stable token mapping derived from the tokenizer vocabulary, decodes it to a string, wraps it in a user chat message, applies the `openai/gpt-oss-20b` chat template, and records the final token count. Records are sorted by final input token length before writing.

## Dependencies

```text
transformers==5.2.0
jinja2==3.1.6
```
