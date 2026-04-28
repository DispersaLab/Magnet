#!/bin/bash
#SBATCH --job-name=always-miss
#SBATCH --nodes=6                    # 4 servers + 1 client + 1 router
#SBATCH --ntasks=6                   # Total 6 tasks (1 per node)
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # 1 GPU per server node
#SBATCH --time=00:35:00              # Max runtime
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/always_miss_%j.out
#SBATCH --error=logs/always_miss_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"
EXP_ID="always_miss"
LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"

# Create logs directory if it doesn't exist
mkdir -p logs
mkdir -p results/routing_always_miss


# Get the list of allocated nodes
NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))
SERVER_NODE_1=${NODES[0]}
SERVER_NODE_2=${NODES[1]}
SERVER_NODE_3=${NODES[2]}
SERVER_NODE_4=${NODES[3]}
CLIENT_NODE=${NODES[4]}
ROUTER_NODE=${NODES[5]}


echo "Resolving node IP addresses..."
SERVER_IP_1=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_1} hostname -I | awk '{print $1}')
SERVER_IP_2=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_2} hostname -I | awk '{print $1}')
SERVER_IP_3=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_3} hostname -I | awk '{print $1}')
SERVER_IP_4=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_4} hostname -I | awk '{print $1}')
ROUTER_IP=$(srun --nodes=1 --ntasks=1 -w ${ROUTER_NODE} hostname -I | awk '{print $1}')


# Define ports
SERVER_PORT=8000
ROUTER_PORT=8080


echo "=========================================="
echo "Job ID: $SLURM_JOB_ID"
echo "Server Nodes: $SERVER_NODE_1 ($SERVER_IP_1), $SERVER_NODE_2 ($SERVER_IP_2), $SERVER_NODE_3 ($SERVER_IP_3), $SERVER_NODE_4 ($SERVER_IP_4)"
echo "Client Node: $CLIENT_NODE"
echo "Router Node: $ROUTER_NODE ($ROUTER_IP)"
echo "=========================================="


ROUTER_URL="http://${ROUTER_IP}:${ROUTER_PORT}/api"


RES_DIR="${EXP_DIR}/results/routing_always_miss/job_${SLURM_JOB_ID}"
mkdir -p "${RES_DIR}/metrics_1" "${RES_DIR}/metrics_2" "${RES_DIR}/metrics_3" "${RES_DIR}/metrics_4"

# Step 1: Launch Usagi servers on all 4 nodes in the background
echo "Starting Usagi servers on 4 nodes..."


# Server 1
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_1} \
  --output=logs/usagi_server_1_${LOG_SUFFIX}.out \
  --error=logs/usagi_server_1_${LOG_SUFFIX}.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "openai/gpt-oss-20b" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-seqs 256 \
    --metrics \
    --metrics-dir "${RES_DIR}/metrics_1/" &
SERVER_PID_1=$!


# Server 2
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_2} \
  --output=logs/usagi_server_2_${LOG_SUFFIX}.out \
  --error=logs/usagi_server_2_${LOG_SUFFIX}.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "openai/gpt-oss-20b" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-seqs 256 \
    --metrics \
    --metrics-dir "${RES_DIR}/metrics_2/" &
SERVER_PID_2=$!


# Server 3
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_3} \
  --output=logs/usagi_server_3_${LOG_SUFFIX}.out \
  --error=logs/usagi_server_3_${LOG_SUFFIX}.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "openai/gpt-oss-20b" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-seqs 256 \
    --metrics \
    --metrics-dir "${RES_DIR}/metrics_3/" &
SERVER_PID_3=$!


# Server 4
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_4} \
  --output=logs/usagi_server_4_${LOG_SUFFIX}.out \
  --error=logs/usagi_server_4_${LOG_SUFFIX}.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "openai/gpt-oss-20b" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-seqs 256 \
    --metrics \
    --metrics-dir "${RES_DIR}/metrics_4/" &
SERVER_PID_4=$!


echo "Usagi servers started with PIDs: $SERVER_PID_1, $SERVER_PID_2, $SERVER_PID_3, $SERVER_PID_4"


# Step 2: Wait for servers to be ready
echo "Waiting for servers to start..."
sleep 90  # Initial wait for vLLM initialization

# Step 2b: Launch GPU monitor on each server node
echo "Starting GPU monitors..."
RES_DIR="${EXP_DIR}/results/routing_always_miss/job_${SLURM_JOB_ID}"
mkdir -p "${RES_DIR}"
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_1} --error=logs/gpu_monitor_1_${LOG_SUFFIX}.err --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  gpu-monitor 0 > "${RES_DIR}/gpu_metrics_1.csv" &
GPU_PID_1=$!
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_2} --error=logs/gpu_monitor_2_${LOG_SUFFIX}.err --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  gpu-monitor 0 > "${RES_DIR}/gpu_metrics_2.csv" &
GPU_PID_2=$!
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_3} --error=logs/gpu_monitor_3_${LOG_SUFFIX}.err --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  gpu-monitor 0 > "${RES_DIR}/gpu_metrics_3.csv" &
GPU_PID_3=$!
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_4} --error=logs/gpu_monitor_4_${LOG_SUFFIX}.err --overlap \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  gpu-monitor 0 > "${RES_DIR}/gpu_metrics_4.csv" &
GPU_PID_4=$!

# Step 3: Start the router with IP addresses
echo "Starting Router on ${ROUTER_NODE} (${ROUTER_IP})..."
srun --nodes=1 --ntasks=1 -w ${ROUTER_NODE} \
  --output=logs/usagi_router_${LOG_SUFFIX}.out \
  --error=logs/usagi_router_${LOG_SUFFIX}.err \
  --environment=${MAGNET_ROOT}/evaluation/code/kv-cache-router/docker/rust.toml \
  kv-cache-router \
    --server-addrs "http://${SERVER_IP_1}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_2}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_3}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_4}:${SERVER_PORT}/api" \
    --num-servers 4 \
    --chat-template "<\|start\|>user<\|message\|>(?s)(.*?)<\|end\|>" \
    --routing-policy AlwaysCacheMiss &


ROUTER_PID=$!
echo "Router started with PID: $ROUTER_PID"


# Wait for router to be ready
sleep 30
MAX_RETRIES=10
RETRY_COUNT=0

echo "Waiting for router health check..."
until curl -sf "${ROUTER_URL}/health" > /dev/null 2>&1; do
  RETRY_COUNT=$((RETRY_COUNT + 1))
  if [ $RETRY_COUNT -ge $MAX_RETRIES ]; then
    echo "ERROR: Router health check failed after ${MAX_RETRIES} attempts"
    echo "Checking router status..."
    curl -v "${ROUTER_URL}/health" || echo "Router not responding"
    kill $ROUTER_PID $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 2>/dev/null
    exit 1
  fi
  echo "Router not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES}), waiting..."
  sleep 10
done


echo "Router is ready!"

# Step 4: Benchmark - always-miss baseline (no KV-cache reuse)
echo "=========================================="
echo "Starting benchmark (AlwaysCacheMiss baseline)..."
echo "=========================================="

srun --nodes=1 --ntasks=1 -w ${CLIENT_NODE} \
  --output=logs/benchmark_${LOG_SUFFIX}.out \
  --error=logs/benchmark_${LOG_SUFFIX}.err \
  --environment=${MAGNET_ROOT}/evaluation/code/load-generator/docker/rust.toml \
  load-generator \
    --trace "${EXP_DIR}/data/trace_conversational.json" \
    --url "${ROUTER_URL}" \
    --model "openai/gpt-oss-20b" \
    --max-concurrency 1024 \
    --output "${RES_DIR}"


BENCHMARK_EXIT=$?

# Step 5: Cleanup - stop router and servers
echo "=========================================="
echo "Benchmark completed. Stopping services..."
echo "=========================================="


kill $ROUTER_PID $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
wait $ROUTER_PID $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null


echo "=========================================="
echo "Job completed!"
echo "Server logs: logs/usagi_server_{1,2,3,4}_${LOG_SUFFIX}.out"
echo "Router logs: logs/usagi_router_${LOG_SUFFIX}.out"
echo "Benchmark logs: logs/benchmark_${LOG_SUFFIX}.out"
echo "Results: results/routing_always_miss/job_${SLURM_JOB_ID}/"
echo "=========================================="


exit $BENCHMARK_EXIT
