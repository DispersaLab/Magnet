#!/bin/bash

# Configuration
SERVER_URL="http://127.0.0.1:8080/api"
TRACE_PATH="data/trace_conversational.json"
RESULTS_DIR="results/routing_serverless/job_local"
MODEL_NAME="openai/gpt-oss-20b"

# Run the experiment
echo "Waiting for server to start..."
sleep 30

# Check if server is responding (retry up to 10 times)
MAX_RETRIES=10
RETRY_COUNT=0
until curl -sf "${SERVER_URL}/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Server failed to start after ${MAX_RETRIES} attempts"
    exit 1
  fi
  echo "Server not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 10
done

echo "Server is ready!"

mkdir -p "${RESULTS_DIR}"

# Run load generator
echo "Starting load generator..."
load-generator \
  --trace "${TRACE_PATH}" \
  --url "${SERVER_URL}" \
  --model "${MODEL_NAME}" \
  --max-concurrency 4096 \
  --output "${RESULTS_DIR}" || exit $?

echo "Experiment completed!"
