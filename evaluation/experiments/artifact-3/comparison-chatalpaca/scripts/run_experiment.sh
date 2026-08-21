#!/bin/bash

# Assumes magnet-bin, usagi, and load-generator are on PATH.

SERVER_IP="127.0.0.1"
TRACE_PATH="../../../datasets/chatalpaca/trace_conversational.json"
RESULTS_DIR="results/magnet/job"
MODEL_NAME="openai/gpt-oss-20b"
LOAD_PENALTY="0.01"
CONFIG_OUT="/tmp/magnet-config-local.yaml"

# Prepare resolved config
python3 scripts/prepare_config.py \
    --model "${MODEL_NAME}" \
    --config config/magnet.yaml \
    --out "${CONFIG_OUT}" \
    --load-penalty "${LOAD_PENALTY}"

echo "Waiting for server to start..."
sleep 60

MAX_RETRIES=10
RETRY_COUNT=0
until curl -s "http://${SERVER_IP}:8080/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Server failed to start after ${MAX_RETRIES} attempts"
    exit 1
  fi
  echo "Server not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 60
done

echo "Server is ready!"
mkdir -p "${RESULTS_DIR}"

echo "Starting load generator..."
load-generator \
  --trace "${TRACE_PATH}" \
  --url "http://${SERVER_IP}:8080/api" \
  --model "${MODEL_NAME}" \
  --max-concurrency 1024 \
  --output "${RESULTS_DIR}"

echo "Experiment completed!"
