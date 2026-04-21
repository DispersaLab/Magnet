#!/bin/bash

# Configuration
SERVER_IP="127.0.0.1" # If running Continous Batching across multiple machines, set this to the IP of the machine running the router
SERVER_URL="http://${SERVER_IP}:8000/api"
OUTPUT_DIR="results/scaling/job"
DATASET_PATH="../../../datasets/servegen/windows_summary.csv"
GUIDELLM__MAX_CONCURRENCY="512"

# Run the experiment
echo "Waiting for server to start..."
sleep 60  # Initial wait


# Check if server is responding (retry up to 10 times)
MAX_RETRIES=10
RETRY_COUNT=0
until curl -s ${SERVER_URL}/v1/health > /dev/null 2>&1; do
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

export GUIDELLM__MAX_CONCURRENCY="${GUIDELLM__MAX_CONCURRENCY}"

python3 ${EXP_DIR}/scripts/run_benchmark.py \
    --server "${SERVER_URL}" \
    --output-dir "${OUTPUT_DIR}" \
    --type realistic \
    --dataset "${DATASET_PATH}" \
    --warmup

echo "Experiment completed!"