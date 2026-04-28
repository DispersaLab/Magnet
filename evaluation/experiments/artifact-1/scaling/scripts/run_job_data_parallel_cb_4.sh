#!/bin/bash
#SBATCH --job-name=scaling-cb-4
#SBATCH --nodes=6                    # 4 servers + 1 client + 1 router
#SBATCH --ntasks=6                   # Total 6 tasks (1 per node)
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # 1 GPU per server node
#SBATCH --time=07:00:00              # Max runtime
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/scaling-cb-4_%j.out
#SBATCH --error=logs/scaling-cb-4_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"


PARALLELISM=4  # Adjust this value based on the desired level of parallelism

# Create logs directory if it doesn't exist
mkdir -p logs
mkdir -p "${EXP_DIR}/results/scaling_cb_4"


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


# Step 1: Launch Usagi servers on all 4 nodes in the background
echo "Starting Usagi servers on 4 nodes..."


# Server 1
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_1} \
  --output=logs/scaling-cb-4_server_1_%j.out \
  --error=logs/scaling-cb-4_server_1_%j.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-batched-tokens 262144 \
    --max-num-seqs 512 &
SERVER_PID_1=$!


# Server 2
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_2} \
  --output=logs/scaling-cb-4_server_2_%j.out \
  --error=logs/scaling-cb-4_server_2_%j.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-batched-tokens 262144 \
    --max-num-seqs 512 &
SERVER_PID_2=$!


# Server 3
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_3} \
  --output=logs/scaling-cb-4_server_3_%j.out \
  --error=logs/scaling-cb-4_server_3_%j.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-batched-tokens 262144 \
    --max-num-seqs 512 &
SERVER_PID_3=$!


# Server 4
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE_4} \
  --output=logs/scaling-cb-4_server_4_%j.out \
  --error=logs/scaling-cb-4_server_4_%j.err \
  --environment=${EXP_DIR}/docker/usagi-ngc.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --port ${SERVER_PORT} \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --enable-prefix-caching \
    --max-num-batched-tokens 262144 \
    --max-num-seqs 512 &
SERVER_PID_4=$!


echo "Usagi servers started with PIDs: $SERVER_PID_1, $SERVER_PID_2, $SERVER_PID_3, $SERVER_PID_4"


# Step 2: Wait for servers to be ready
echo "Waiting for servers to start..."
sleep 90  # Initial wait for vLLM initialization

# Step 3: Start the router with IP addresses
echo "Starting Router on ${ROUTER_NODE} (${ROUTER_IP})..."
srun --nodes=1 --ntasks=1 -w ${ROUTER_NODE} \
  --output=logs/scaling-cb-4_router_%j.out \
  --error=logs/scaling-cb-4_router_%j.err \
  --environment=${MAGNET_ROOT}/evaluation/code/kv-cache-router/docker/rust.toml \
  kv-cache-router \
    --server-addrs "http://${SERVER_IP_1}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_2}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_3}:${SERVER_PORT}/api" \
    --server-addrs "http://${SERVER_IP_4}:${SERVER_PORT}/api" \
    --num-servers 4 \
    --routing-policy Serverless &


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


# Step 4:Benchmarking - run benchmark script on the client node
echo "Starting benchmark on ${CLIENT_NODE}..."
srun --nodes=1 --ntasks=1 -w ${CLIENT_NODE} \
  --output=logs/scaling-cb-4_benchmark_%j.out \
  --error=logs/scaling-cb-4_benchmark_%j.err \
  --environment=${MAGNET_ROOT}/evaluation/dependencies/guidellm/docker/guidellm.toml \
  python3 ${EXP_DIR}/scripts/run_benchmark.py \
    --server "${ROUTER_URL}" \
    --output-dir "${EXP_DIR}/results/scaling_cb_4/job_${SLURM_JOB_ID}" \
    --type realistic \
    --dataset "${MAGNET_ROOT}/evaluation/datasets/servegen/windows_summary.csv" \
    --warmup


BENCHMARK_EXIT=$?

# Step 4: Cleanup - stop the server
echo "Benchmark completed. Stopping Usagi server..."
kill $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 2>/dev/null
wait $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 2>/dev/null


# Step 5: Cleanup - stop router and servers
echo "=========================================="
echo "Benchmark completed. Stopping services..."
echo "=========================================="


kill $ROUTER_PID 2>/dev/null
kill $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 2>/dev/null
wait $ROUTER_PID $SERVER_PID_1 $SERVER_PID_2 $SERVER_PID_3 $SERVER_PID_4 2>/dev/null


echo "=========================================="
echo "Job completed!"
echo "Server logs: logs/scaling-cb-4_server_{1,2,3,4}_${SLURM_JOB_ID}.out"
echo "Router logs: logs/scaling-cb-4_router_${SLURM_JOB_ID}.out"
echo "Warmup logs: logs/scaling-cb-4_warmup_{1,2,3,4}_${SLURM_JOB_ID}.out"
echo "Benchmark logs: logs/scaling-cb-4_benchmark_${SLURM_JOB_ID}.out"
echo "Results: results/scaling_cb_4/job_${SLURM_JOB_ID}/"
echo "=========================================="


exit $BENCHMARK_EXIT
