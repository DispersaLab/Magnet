#!/bin/bash
#SBATCH --job-name=usagi-serverless-benchmark-batched
#SBATCH --nodes=24                   # 4 experiments * 6 nodes (4 servers + 1 client + 1 router)
#SBATCH --ntasks=24                  # Total 24 tasks (1 per node)
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # 1 GPU per server node
#SBATCH --time=01:00:00              # Increased max runtime slightly for parallel overhead
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/usagi_bench_batched_%j.out
#SBATCH --error=logs/usagi_bench_batched_%j.err

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MAGNET_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
EXP_DIR="${SCRIPT_DIR}/.."


# Create logs directory if it doesn't exist
mkdir -p logs
mkdir -p results

# Get the list of allocated nodes
NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))

echo "=========================================="
echo "Job ID: $SLURM_JOB_ID"
echo "Allocated Nodes (Total ${#NODES[@]}): ${NODES[@]}"
echo "=========================================="

# Define function to execute a single experiment
# Arguments: Server1, Server2, Server3, Server4, Client, Router, Load Penalty
run_experiment() {
    local S1=$1
    local S2=$2
    local S3=$3
    local S4=$4
    local CLIENT=$5
    local ROUTER=$6
    local LOAD_PENALTY=$7
    
    local EXP_ID="hybrid_cache_aware_lp_${LOAD_PENALTY}"
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"
    local RES_DIR="results/${EXP_ID}/job_${SLURM_JOB_ID}/"
    mkdir -p "${RES_DIR}"

    echo "[$EXP_ID] Setup: Servers=[$S1, $S2, $S3, $S4], Client=$CLIENT, Router=$ROUTER, Load Penalty=$LOAD_PENALTY"

    # Resolve IPs
    local IP_1=$(srun --nodes=1 --ntasks=1 -w ${S1} hostname -I | awk '{print $1}')
    local IP_2=$(srun --nodes=1 --ntasks=1 -w ${S2} hostname -I | awk '{print $1}')
    local IP_3=$(srun --nodes=1 --ntasks=1 -w ${S3} hostname -I | awk '{print $1}')
    local IP_4=$(srun --nodes=1 --ntasks=1 -w ${S4} hostname -I | awk '{print $1}')
    local ROUTER_IP=$(srun --nodes=1 --ntasks=1 -w ${ROUTER} hostname -I | awk '{print $1}')

    local SERVER_PORT=8000
    local ROUTER_PORT=8080
    local ROUTER_URL="http://${ROUTER_IP}:${ROUTER_PORT}/api"

    # Step 1: Start Usagi Servers
    echo "[$EXP_ID] Starting Usagi servers..."
    
    srun --nodes=1 --ntasks=1 -w ${S1} --output=logs/server_1_${LOG_SUFFIX}.out --error=logs/server_1_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT}  --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
    local PID_1=$!

    srun --nodes=1 --ntasks=1 -w ${S2} --output=logs/server_2_${LOG_SUFFIX}.out --error=logs/server_2_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT}  --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
    local PID_2=$!

    srun --nodes=1 --ntasks=1 -w ${S3} --output=logs/server_3_${LOG_SUFFIX}.out --error=logs/server_3_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT}  --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
    local PID_3=$!

    srun --nodes=1 --ntasks=1 -w ${S4} --output=logs/server_4_${LOG_SUFFIX}.out --error=logs/server_4_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT} --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' &
    local PID_4=$!

    # Step 2: Wait for servers
    echo "[$EXP_ID] Waiting for servers to initialize..."
    sleep 90

    # Step 3: Start Router
    echo "[$EXP_ID] Starting Router on ${ROUTER}..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} --output=logs/router_${LOG_SUFFIX}.out --error=logs/router_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/code/scheduler/docker/rust.toml \
      scheduler --server-addrs "${IP_1}" --server-addrs "${IP_2}" --server-addrs "${IP_3}" --server-addrs "${IP_4}" \
      --mode push-pull --policy precise --push-batch-size 256 --pull-batch-size 32 --push-batch-timeout-ms 10  --model "openai/gpt-oss-20b" --load-penalty ${LOAD_PENALTY} --python-hash-seed "42" &
    local ROUTER_PID=$!

    # Router Health Check
    sleep 30
    local MAX_RETRIES=10
    local RETRY_COUNT=0
    local READY=0

    echo "[$EXP_ID] Waiting for router health check..."
    while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
        if curl -sf "${ROUTER_URL}/health" > /dev/null 2>&1; then
            READY=1
            break
        fi
        RETRY_COUNT=$((RETRY_COUNT + 1))
        echo "[$EXP_ID] Router not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES})..."
        sleep 10
    done

    if [ $READY -eq 0 ]; then
        echo "[$EXP_ID] ERROR: Router failed to start."
        kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
        return 1
    fi
    echo "[$EXP_ID] Router is ready!"

    # Step 4: Run Benchmark
    echo "[$EXP_ID] Starting benchmark..."
    srun --nodes=1 --ntasks=1 -w ${CLIENT} --output=logs/benchmark_${LOG_SUFFIX}.out --error=logs/benchmark_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/dependencies/guidellm-0.3.1/docker/guidellm.toml \
      python3 script/run_benchmark_multiturn.py \
        --server "${ROUTER_URL}" \
        --output-dir "${RES_DIR}" \
        --base-dir "data/dataset_tmp/" \
        --trace-csv "data/windows_summary-constant.csv"

    # Step 5: Cleanup
    echo "[$EXP_ID] Benchmark completed. Stopping services..."
    kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
    wait $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
    echo "[$EXP_ID] Done."
}

# --- Parallel Execution of Experiments ---

# Experiment 1: load_penalty = 0.01 (Nodes 0 to 5)
run_experiment ${NODES[0]} ${NODES[1]} ${NODES[2]} ${NODES[3]} ${NODES[4]} ${NODES[5]} 0.01 &

# Experiment 2: load_penalty = 0.10 (Nodes 6 to 11)
run_experiment ${NODES[6]} ${NODES[7]} ${NODES[8]} ${NODES[9]} ${NODES[10]} ${NODES[11]} 0.10 &

# Experiment 3: load_penalty = 0.5 (Nodes 12 to 17)
run_experiment ${NODES[12]} ${NODES[13]} ${NODES[14]} ${NODES[15]} ${NODES[16]} ${NODES[17]} 0.5 &

# Experiment 4: load_penalty = 1 (Nodes 18 to 23)
run_experiment ${NODES[18]} ${NODES[19]} ${NODES[20]} ${NODES[21]} ${NODES[22]} ${NODES[23]} 1 &

# Wait for all 4 background experiments to finish
wait

echo "=========================================="
echo "All parallel experiments completed!"
echo "Check results in:"
echo "  results/hybrid_cache_aware_lp_0.01/job_${SLURM_JOB_ID}/"
echo "  results/hybrid_cache_aware_lp_0.10/job_${SLURM_JOB_ID}/"
echo "  results/hybrid_cache_aware_lp_0.5/job_${SLURM_JOB_ID}/"
echo "  results/hybrid_cache_aware_lp_1/job_${SLURM_JOB_ID}/"
echo "=========================================="