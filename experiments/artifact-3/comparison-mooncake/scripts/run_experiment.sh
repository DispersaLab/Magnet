#!/bin/bash

# Configuration
SERVER_IP="127.0.0.1"
ROUTER_URL="http://${SERVER_IP}:8000"
RESULTS_DIR="results/comparison-mooncake/job"
DATASET_PATH="../../../datasets/mooncake/processed_toolagent_trace.csv"
RATE=50
RANDOM_SEED=42

# Run the experiment
echo "Waiting for router to start..."
sleep 60  # Initial wait

# Check if router is responding (retry up to 10 times)
MAX_RETRIES=10
RETRY_COUNT=0
until curl -sf "${ROUTER_URL}/health" > /dev/null 2>&1; do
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

# Run benchmark
echo "Starting benchmark..."
guidellm benchmark \
  --target "${ROUTER_URL}" \
  --rate-type constant \
  --rate "${RATE}" \
  --output-path "${RESULTS_DIR}/window_0.csv" \
  --random-seed "${RANDOM_SEED}" \
  --data "${DATASET_PATH}" \
  --data-sampler random \
  --data-args '{"prompt_column": "prompt", "output_tokens_count_column": "output_tokens_count"}'

echo "Experiment completed!"
