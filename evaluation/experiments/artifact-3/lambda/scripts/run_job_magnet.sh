#!/bin/bash
#SBATCH --job-name=magnet-lambda
#SBATCH --nodes=24                   # 4 experiments * 6 nodes (4 servers + 1 client + 1 router)
#SBATCH --ntasks=24                  # Total 24 tasks (1 per node)
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # 1 GPU per server node
#SBATCH --time=01:00:00              # Increased max runtime slightly for parallel overhead
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/magnet_lambda_%j.out
#SBATCH --error=logs/magnet_lambda_%j.err

SINGLE_LOAD_PENALTY="${1:-}"
OUTPUT_FORMAT="${2:-json}"
case "$SINGLE_LOAD_PENALTY" in
    ""|0|0.01|0.10|0.5|1) ;;
    *) echo "Invalid load penalty: $SINGLE_LOAD_PENALTY" >&2; exit 2 ;;
esac
case "$OUTPUT_FORMAT" in
    csv|json) ;;
    *) echo "Invalid output format: $OUTPUT_FORMAT" >&2; exit 2 ;;
esac

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../../../" && pwd)"

mkdir -p logs
mkdir -p results

NODES=($(scontrol show hostname $SLURM_JOB_NODELIST))

echo "=========================================="
echo "Job ID: $SLURM_JOB_ID"
echo "Allocated Nodes (Total ${#NODES[@]}): ${NODES[@]}"
echo "=========================================="

run_experiment() {
    local S1=$1
    local S2=$2
    local S3=$3
    local S4=$4
    local CLIENT=$5
    local ROUTER=$6
    local LOAD_PENALTY=$7

    local EXP_ID="lambda_${LOAD_PENALTY}"
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"
    local RES_DIR="${EXP_DIR}/results/${EXP_ID}/job_${SLURM_JOB_ID}/"
    local CONFIG_OUT="${RES_DIR}/magnet-config.yaml"
    mkdir -p "${RES_DIR}"

    echo "[$EXP_ID] Setup: Servers=[$S1, $S2, $S3, $S4], Client=$CLIENT, Router=$ROUTER, Load Penalty=$LOAD_PENALTY"

    local IP_1=$(srun --nodes=1 --ntasks=1 -w ${S1} hostname -I | awk '{print $1}')
    local IP_2=$(srun --nodes=1 --ntasks=1 -w ${S2} hostname -I | awk '{print $1}')
    local IP_3=$(srun --nodes=1 --ntasks=1 -w ${S3} hostname -I | awk '{print $1}')
    local IP_4=$(srun --nodes=1 --ntasks=1 -w ${S4} hostname -I | awk '{print $1}')
    local ROUTER_IP=$(srun --nodes=1 --ntasks=1 -w ${ROUTER} hostname -I | awk '{print $1}')

    local SERVER_PORT=8000
    local ROUTER_PORT=8080
    local ROUTER_URL="http://${ROUTER_IP}:${ROUTER_PORT}/api"

    # ── Prepare magnet config ──────────────────────────────────────────
    echo "[$EXP_ID] Preparing magnet config..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      python3 "${EXP_DIR}/scripts/prepare_config.py" \
        --model "openai/gpt-oss-20b" \
        --config "${EXP_DIR}/config/magnet.yaml" \
        --out "${CONFIG_OUT}" \
        --hf-cache-dir "${SCRATCH}/usagi_cache" \
        --load-penalty "${LOAD_PENALTY}"

    if [ $? -ne 0 ]; then
        echo "[$EXP_ID] ERROR: prepare_config.py failed."
        return 1
    fi
    echo "[$EXP_ID] Config written to ${CONFIG_OUT}"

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

    # Step 3: Start magnet router
    echo "[$EXP_ID] Starting magnet on ${ROUTER}..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} --output=logs/router_${LOG_SUFFIX}.out --error=logs/router_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/magnet.toml \
      magnet-bin \
        --config "${CONFIG_OUT}" \
        --backend "http://${IP_1}:${SERVER_PORT}" \
        --backend "http://${IP_2}:${SERVER_PORT}" \
        --backend "http://${IP_3}:${SERVER_PORT}" \
        --backend "http://${IP_4}:${SERVER_PORT}" \
        --push-endpoint "/api/push" &
    local ROUTER_PID=$!

    # Router Health Check
    sleep 30
    local MAX_RETRIES=10
    local RETRY_COUNT=0
    local READY=0

    echo "[$EXP_ID] Waiting for router health check..."
    while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
        if curl -sf "http://${ROUTER_IP}:${ROUTER_PORT}/health" > /dev/null 2>&1; then
            READY=1
            break
        fi
        RETRY_COUNT=$((RETRY_COUNT + 1))
        echo "[$EXP_ID] Router not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES})..."
        sleep 30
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
      --environment=${MAGNET_ROOT}/evaluation/dependencies/guidellm-0.3.1/docker/guidellm.toml \
      python3 ${EXP_DIR}/scripts/run_benchmark_multiturn.py \
        --server "${ROUTER_URL}" \
        --output-dir "${RES_DIR}" \
        --base-dir "${EXP_DIR}/data/dataset_tmp/" \
        --trace-csv "${EXP_DIR}/data/windows_summary-constant.csv" \
        --output-format "$OUTPUT_FORMAT"
    local BENCHMARK_EXIT=$?

    echo "[$EXP_ID] Benchmark exited with status $BENCHMARK_EXIT. Fetching magnet metrics..."
    local METRICS_CSV="${EXP_DIR}/results/magnet_metrics.csv"
    local CSV_HEADER="run_id,load_penalty,requests_total,requests_ok,requests_failed,cache_hits,cache_misses,cache_hit_ratio_pct,load_imbalance_ratio,ttfb_avg_us,service_time_avg_us,plugin_score_avg_us,plugin_score_count,plugin_event_avg_us,plugin_event_count"
    [ ! -f "$METRICS_CSV" ] && echo "$CSV_HEADER" > "$METRICS_CSV"
    METRICS_ROW=$(curl -sf "http://${ROUTER_IP}:${ROUTER_PORT}/metrics" \
        | tee "${RES_DIR}/magnet-metrics.json" \
        | jq -r --arg run_id "${EXP_ID}_job_${SLURM_JOB_ID}" --arg lp "$LOAD_PENALTY" \
            '[$run_id,$lp,
              (.requests_total|tostring),(.requests_ok|tostring),(.requests_failed|tostring),
              (.cache_hits|tostring),(.cache_misses|tostring),(.cache_hit_ratio_pct|tostring),
              (.load_imbalance_ratio|tostring),
              (.ttfb_avg_us|tostring),(.service_time_avg_us|tostring),
              (.plugin_score_avg_us|tostring),(.plugin_score_count|tostring),
              (.plugin_event_avg_us|tostring),(.plugin_event_count|tostring)
             ] | join(",")')
    if [ -n "$METRICS_ROW" ]; then
        echo "$METRICS_ROW" >> "$METRICS_CSV"
        echo "[$EXP_ID] Metrics saved to ${METRICS_CSV}"
    else
        echo "[$EXP_ID] WARNING: could not fetch /metrics"
    fi

    # Step 5: Cleanup
    echo "[$EXP_ID] Stopping services..."
    kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
    wait $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
    echo "[$EXP_ID] Done."
    return "$BENCHMARK_EXIT"
}

if [ -n "$SINGLE_LOAD_PENALTY" ]; then
    run_experiment "${NODES[@]:0:6}" "$SINGLE_LOAD_PENALTY" || exit $?
    echo "Check results in: results/lambda_${SINGLE_LOAD_PENALTY}/job_${SLURM_JOB_ID}/"
    exit 0
fi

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
echo "  results/lambda_0.01/job_${SLURM_JOB_ID}/"
echo "  results/lambda_0.10/job_${SLURM_JOB_ID}/"
echo "  results/lambda_0.5/job_${SLURM_JOB_ID}/"
echo "  results/lambda_1/job_${SLURM_JOB_ID}/"
echo "=========================================="
