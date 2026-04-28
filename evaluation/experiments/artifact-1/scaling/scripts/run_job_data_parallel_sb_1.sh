#!/bin/bash
#SBATCH --job-name=scaling-sb-1
#SBATCH --nodes=2                    # Request 2 nodes
#SBATCH --ntasks=2                   # Total 2 tasks (1 per node)
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288            # CPUs per task (adjust as needed)
#SBATCH --gpus-per-task=1            # GPUs per task (adjust as needed)
#SBATCH --time=07:00:00              # Max runtime
#SBATCH --account=a-g200            # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/scaling-sb-1_benchmark_%j.out
#SBATCH --error=logs/scaling-sb-1_benchmark_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"


PARALLELISM=1  # Adjust this value based on the desired level of parallelism

# Create logs directory if it doesn't exist
mkdir -p logs
mkdir -p "${EXP_DIR}/results/scaling_sb_1"


# Get the list of allocated nodes
NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))
SERVER_NODE=${NODES[0]}
CLIENT_NODE=${NODES[1]}

# Fetch IP address of the server
SERVER_IP=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} hostname -I | awk '{print $1}')

echo "=========================================="
echo "Job ID: $SLURM_JOB_ID"
echo "Server Node: $SERVER_NODE"
echo "Client Node: $CLIENT_NODE"
echo "=========================================="


# Define the server URL (use the hostname or IP of the server node)
SERVER_URL="http://${SERVER_IP}:8000/api"


# Step 1: Launch Usagi server on the first node in the background
echo "Starting Usagi server on ${SERVER_NODE}..."
srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} \
  --output=logs/scaling-sb-1_server_%j.out \
  --error=logs/scaling-sb-1_server_%j.err \
  --environment=${EXP_DIR}/docker/usagi-ngc-sb-scalable.toml \
  usagi \
    --model "Qwen/Qwen2.5-1.5B" \
    --host "0.0.0.0" \
    --max-seqs 512 \
    --max-timeout 0.500 \
    --max-tokens 262144 \
    --tensor-parallel-size 1 \
    --gpu-memory-utilization 0.90 \
    --dtype bfloat16 \
    --kv-cache-dtype fp8 \
    --enable-chunked-prefill \
    --max-num-batched-tokens 262144 \
    --parallelism ${PARALLELISM} \
    --metrics \
    --metrics-dir "${EXP_DIR}/results/scaling_sb_1/job_${SLURM_JOB_ID}/" \
    --enable-prefix-caching &


SERVER_PID=$!
echo "Usagi server started with PID: $SERVER_PID"


# Step 2: Wait for the server to be ready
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


# Step 3: Launch benchmark script on the second node
echo "Starting benchmark on ${CLIENT_NODE}..."
srun --nodes=1 --ntasks=1 -w ${CLIENT_NODE} \
  --output=logs/scaling-sb-1_benchmark_%j.out \
  --error=logs/scaling-sb-1_benchmark_%j.err \
  --environment=${MAGNET_ROOT}/evaluation/dependencies/guidellm/docker/guidellm.toml \
  python3 ${EXP_DIR}/scripts/run_benchmark.py \
    --server "${SERVER_URL}" \
    --output-dir "${EXP_DIR}/results/scaling_sb_1/job_${SLURM_JOB_ID}" \
    --type realistic \
    --dataset "${MAGNET_ROOT}/evaluation/datasets/servegen/windows_summary.csv" \
    --warmup


BENCHMARK_EXIT=$?

# Step 4: Cleanup - stop the server
echo "Benchmark completed. Stopping Usagi server..."
kill $SERVER_PID 2>/dev/null
wait $SERVER_PID 2>/dev/null


echo "=========================================="
echo "Job completed!"
echo "Server logs: logs/scaling-sb-1_server_${SLURM_JOB_ID}.out"
echo "Benchmark logs: logs/scaling-sb-1_benchmark_${SLURM_JOB_ID}.out"
echo "Results: results/scaling_sb_1/job_${SLURM_JOB_ID}/"
echo "=========================================="


exit $BENCHMARK_EXIT