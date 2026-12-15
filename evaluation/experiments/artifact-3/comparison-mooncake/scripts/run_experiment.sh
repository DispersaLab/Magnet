#!/bin/bash

# Local (non-SLURM) driver for the magnet mooncake experiment.
#
# Assumes the 4 Usagi servers and the magnet router are already
# running on this host (router on 8080, usagi servers on 8000). This script
# resolves the tokenizer paths, waits for the router health endpoint, and
# drives the GuideLLM benchmark against the router.
#
# Requires magnet-bin, usagi, guidellm, python3 (with huggingface_hub) on PATH.

SERVER_IP="127.0.0.1"
ROUTER_PORT=8080
ROUTER_URL="http://${SERVER_IP}:${ROUTER_PORT}/api"
DATASET_PATH="../../../datasets/mooncake/processed_toolagent_trace.csv"
RESULTS_DIR="results/magnet/job"
MODEL_NAME="openai/gpt-oss-20b"
LOAD_PENALTY="0.01"
RATE=50
RANDOM_SEED=42
CONFIG_OUT="/tmp/magnet-config-local.yaml"

# Prepare resolved config (locates the HF tokenizer and substitutes ${...} vars).
python3 scripts/prepare_config.py \
    --model "${MODEL_NAME}" \
    --config config/magnet.yaml \
    --out "${CONFIG_OUT}" \
    --load-penalty "${LOAD_PENALTY}"

echo "Waiting for router to start..."
sleep 60

# Wait for the magnet router health endpoint.
MAX_RETRIES=10
RETRY_COUNT=0
until curl -sf "http://${SERVER_IP}:${ROUTER_PORT}/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Router failed to start after ${MAX_RETRIES} attempts"
    exit 1
  fi
  echo "Router not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 10
done

echo "Router is ready!"
mkdir -p "${RESULTS_DIR}"

# Run the benchmark (rate 50, constant, on the mooncake Tool&Agent trace).
echo "Starting benchmark..."
guidellm benchmark \
  --target "${ROUTER_URL}" \
  --model "${MODEL_NAME}" \
  --rate-type constant \
  --rate "${RATE}" \
  --output-path "${RESULTS_DIR}/window_0.json" \
  --random-seed "${RANDOM_SEED}" \
  --data "${DATASET_PATH}" \
  --data-sampler random \
  --data-args '{"prompt_column": "prompt", "output_tokens_count_column": "output_tokens_count"}'

echo "Experiment completed!"
