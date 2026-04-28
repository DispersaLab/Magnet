#!/bin/bash
#SBATCH --job-name=replay-trace-sb
#SBATCH --nodes=2
#SBATCH --ntasks=2
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=288
#SBATCH --gpus-per-task=1
#SBATCH --time=05:30:00
#SBATCH --account=a-g200
#SBATCH --partition=normal
#SBATCH --output=logs/t125_bs131072_%j.out
#SBATCH --error=logs/t125_bs131072_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"



mkdir -p logs

NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))
SERVER_NODE=${NODES[0]}
CLIENT_NODE=${NODES[1]}

SERVER_IP=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} hostname -I | awk '{print $1}')

RESULTS_DIR="${EXP_DIR}/results/trace_replay_t125_bs131072/job_${SLURM_JOB_ID}"
TRACE_PATH="${EXP_DIR}/data/trace.json"

echo "=========================================="
echo "Job ID:       $SLURM_JOB_ID"
echo "Config:       timeout=125ms max-tokens=131072 dispatch-delay=15ms"
echo "Server Node:  ${SERVER_NODE}"
echo "Client Node:  ${CLIENT_NODE}"
echo "Results dir:  ${RESULTS_DIR}"
echo "=========================================="

mkdir -p "${RESULTS_DIR}"


# Step 1: Check trace exists
if [ ! -f "${TRACE_PATH}" ]; then
  echo "ERROR: Trace not found at ${TRACE_PATH}"
  exit 1
fi


# Step 2: Launch Usagi server on the first node
echo "Starting Usagi server on ${SERVER_NODE}..."
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} \
  --output=logs/t125_bs131072_usagi_server_%j.out \
  --error=logs/t125_bs131072_usagi_server_%j.err \
  --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc-batch.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-batched-tokens 131072 \
    --max-num-seqs 512 \
    --metrics \
    --metrics-dir "${RESULTS_DIR}/" \
    --max-seqs 512 \
    --max-timeout 0.125 \
    --max-tokens 131072 \
    --dispatch-delay 0.015 &

SERVER_PID=$!
echo "Usagi server started with PID: $SERVER_PID"


# Step 2b: Launch GPU monitor on the server node
echo "Starting GPU monitor on ${SERVER_NODE}..."
GPU_METRICS_FILE="${RESULTS_DIR}/gpu_metrics.csv"
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} \
  --error=logs/t125_bs131072_gpu_monitor_%j.err \
  --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc-batch.toml \
  gpu-monitor 0 > "${GPU_METRICS_FILE}" &

GPU_MONITOR_PID=$!
echo "GPU monitor started with PID: $GPU_MONITOR_PID"


# Step 3: Wait for the server to be ready
echo "Waiting for server to start..."
sleep 60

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


# Step 4: Run load generator on the client node
echo "Starting load generator on ${CLIENT_NODE}..."
srun --nodes=1 --ntasks=1 -w ${CLIENT_NODE} \
  --output=logs/t125_bs131072_benchmark_%j.out \
  --error=logs/t125_bs131072_benchmark_%j.err \
  --environment=${MAGNET_ROOT}/evaluation/code/load-generator/docker/rust.toml \
  load-generator \
    --trace "${TRACE_PATH}" \
    --url "http://${SERVER_IP}:8000/api" \
    --model "Qwen/Qwen2.5-1.5B" \
    --max-concurrency 512 \
    --output "${RESULTS_DIR}"

BENCHMARK_EXIT=$?


# Step 5: Cleanup
echo "Benchmark completed. Stopping Usagi server and GPU monitor..."
kill $SERVER_PID 2>/dev/null
wait $SERVER_PID 2>/dev/null
kill $GPU_MONITOR_PID 2>/dev/null
wait $GPU_MONITOR_PID 2>/dev/null


echo "=========================================="
echo "Job completed!"
echo "Server logs:    logs/t125_bs131072_usagi_server_${SLURM_JOB_ID}.out"
echo "Benchmark logs: logs/t125_bs131072_benchmark_${SLURM_JOB_ID}.out"
echo "Results:        ${RESULTS_DIR}/"
echo "GPU metrics:    ${GPU_METRICS_FILE}"
echo "=========================================="


exit $BENCHMARK_EXIT
