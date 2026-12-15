#!/bin/bash

# Assumes load-generator is on PATH.

SERVER_URL="http://127.0.0.1:8080/api"
TRACE_PATH="data/trace_conversational.json"
RESULTS_DIR="results/magnet_lp_0.01/job_local"
MODEL_NAME="openai/gpt-oss-20b"

echo "Waiting for server to start..."
sleep 30

MAX_RETRIES=10
RETRY_COUNT=0
until curl -sf "${SERVER_URL%/api}/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Server failed to start after ${MAX_RETRIES} attempts"
    exit 1
  fi
  echo "Server not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 30
done

echo "Server is ready!"
mkdir -p "${RESULTS_DIR}"

echo "Starting load generator..."
load-generator \
  --trace "${TRACE_PATH}" \
  --url "${SERVER_URL}" \
  --model "${MODEL_NAME}" \
  --max-concurrency 4096 \
  --output "${RESULTS_DIR}" || exit $?

echo "Experiment completed!"
