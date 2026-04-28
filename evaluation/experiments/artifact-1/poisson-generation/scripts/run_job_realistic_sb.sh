#!/bin/bash
#SBATCH --job-name=poisson-generation-sb
#SBATCH --nodes=6                    # Request 6 nodes (3 pairs)
#SBATCH --ntasks=6                   # Total 6 tasks
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # GPUs per task
#SBATCH --time=07:00:00              # Max runtime
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/poisson-generation-sb_%j.out
#SBATCH --error=logs/poisson-generation-sb_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"


# Create logs directory if it doesn't exist
mkdir -p logs
mkdir -p "${EXP_DIR}/results/poisson_generation_sb"

# Get the list of allocated nodes
NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))

echo "=========================================="
echo "Job ID: $SLURM_JOB_ID"
echo "Allocated Nodes: ${NODES[@]}"
echo "=========================================="

# Define function to execute a single experiment
# Arguments: Server Node, Client Node, Timeout Value
run_experiment() {
    local SERVER_NODE=$1
    local CLIENT_NODE=$2
    local TIMEOUT_VAL=$3
    local EXPERIMENT_ID="timeout_${TIMEOUT_VAL}"
    
    # Specific directory for this experiment to avoid overwrites
    local RES_DIR="${EXP_DIR}/results/poisson_generation_sb/job_${SLURM_JOB_ID}/${EXPERIMENT_ID}"
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXPERIMENT_ID}"

    echo "[$EXPERIMENT_ID] Setting up: Server=$SERVER_NODE, Client=$CLIENT_NODE, Timeout=$TIMEOUT_VAL"

    # Fetch IP address of the server
    local SERVER_IP=$(srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} hostname -I | awk '{print $1}')
    local SERVER_URL="http://${SERVER_IP}:8000/api"

    # 1. Start Usagi Server
    echo "[$EXPERIMENT_ID] Starting Usagi server on ${SERVER_NODE}..."
    srun --nodes=1 --ntasks=1 -w ${SERVER_NODE} \
      --output=logs/poisson-generation-sb_server_${LOG_SUFFIX}.out \
      --error=logs/poisson-generation-sb_server_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc-sb.toml \
      usagi \
        --model "Qwen/Qwen2.5-1.5B" \
        --host "0.0.0.0" \
        --max-seqs 512 \
        --max-timeout ${TIMEOUT_VAL} \
        --max-tokens 262144 \
        --tensor-parallel-size 1 \
        --gpu-memory-utilization 0.90 \
        --dtype bfloat16 \
        --kv-cache-dtype fp8 \
        --enable-chunked-prefill \
        --max-num-batched-tokens 262144 \
        --parallelism 1 \
        --metrics \
        --metrics-dir "${RES_DIR}/" \
        --enable-prefix-caching &
    
    local SERVER_PID=$!
    
    # 2. Wait for server
    echo "[$EXPERIMENT_ID] Waiting for server..."
    sleep 30
    
    local MAX_RETRIES=20
    local RETRY_COUNT=0
    local READY=0
    
    # Check health endpoint loop
    while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
        if curl -s ${SERVER_URL}/v1/health > /dev/null 2>&1; then
            READY=1
            break
        fi
        RETRY_COUNT=$((RETRY_COUNT + 1))
        sleep 30
    done

    if [ $READY -eq 0 ]; then
        echo "[$EXPERIMENT_ID] ERROR: Server failed to start."
        kill $SERVER_PID 2>/dev/null
        return 1
    fi

    echo "[$EXPERIMENT_ID] Server is ready! Starting benchmark on ${CLIENT_NODE}..."

    # 3. Launch Benchmark
    srun --nodes=1 --ntasks=1 -w ${CLIENT_NODE} \
      --output=logs/poisson-generation-sb_benchmark_${LOG_SUFFIX}.out \
      --error=logs/poisson-generation-sb_benchmark_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/evaluation/dependencies/guidellm/docker/guidellm.toml \
      python3 ${EXP_DIR}/scripts/run_benchmark.py \
        --server "${SERVER_URL}" \
        --output-dir "${RES_DIR}" \
        --type realistic \
        --dataset "${MAGNET_ROOT}/evaluation/datasets/servegen/windows_summary.csv" \
        --warmup
    
    # 4. Cleanup
    echo "[$EXPERIMENT_ID] Benchmark completed. Stopping server..."
    kill $SERVER_PID 2>/dev/null
    wait $SERVER_PID 2>/dev/null
    echo "[$EXPERIMENT_ID] Done."
}

# --- Parallel Execution of Experiments ---

# Pair 1: 0.125s Timeout (Nodes 0 and 1)
run_experiment ${NODES[0]} ${NODES[1]} 0.125 &

# Pair 2: 0.250s Timeout (Nodes 2 and 3)
run_experiment ${NODES[2]} ${NODES[3]} 0.250 &

# Pair 3: 500s Timeout (Nodes 4 and 5)
run_experiment ${NODES[4]} ${NODES[5]} 0.500 &

# Wait for all background jobs (experiments) to finish
wait

echo "=========================================="
echo "All parallel jobs completed!"
echo "=========================================="