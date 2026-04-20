#!/bin/sh
python3 -m venv venv
. venv/bin/activate
pip install -r requirements.txt
python -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='openai/gpt-oss-20b', local_dir='models/openai/gpt-oss-20b', allow_patterns=['*token*', '*vocab*', '*merges*', '*config.json', '*chat_template*'])"
python process_dataset.py --model_path ./models/openai/gpt-oss-20b  --origin_dataset_file ./toolagent_trace.jsonl --processed_dataset_file ./processed_toolagent_trace.csv
