#!/bin/bash

# Configuration
SERVER_IP="127.0.0.1"
TRACE_PATH="../../../datasets/<trace-file>.json"
RESULTS_DIR="${EXP_DIR}/results/trace_replay/job"
MODEL_NAME="Qwen/Qwen2.5-1.5B"

# Run the experiment
echo "Waiting for server to start..."
sleep 60  # Initial wait

# Check if server is responding (retry up to 10 times)
MAX_RETRIES=10
RETRY_COUNT=0
until curl -s "http://${SERVER_IP}:8000/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Server failed to start after ${MAX_RETRIES} attempts"
    kill $SERVER_PID 2>/dev/null
    exit 1
  fi
  echo "Server not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 60
done

echo "Server is ready!"

mkdir -p "${RESULTS_DIR}"

# Run load generator
echo "Starting load generator..."
load-generator \
  --trace "${TRACE_PATH}" \
  --url "http://${SERVER_IP}:8000/api" \
  --model "${MODEL_NAME}" \
  --max-concurrency 512 \
  --output "${RESULTS_DIR}"

echo "Experiment completed!"
