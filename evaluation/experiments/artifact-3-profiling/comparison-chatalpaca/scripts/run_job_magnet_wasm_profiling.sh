#!/bin/bash
#SBATCH --job-name=magnet-wasmprof
#SBATCH --nodes=6
#SBATCH --ntasks=6
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=288
#SBATCH --gpus-per-task=1
#SBATCH --time=00:55:00
#SBATCH --account=a-g200
#SBATCH --partition=normal
#SBATCH --output=logs/magnet_wasmprof_%j.out
#SBATCH --error=logs/magnet_wasmprof_%j.err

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

    local EXP_ID="magnet_wasmprof_lp_${LOAD_PENALTY}"
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"
    local RES_DIR="${EXP_DIR}/results/${EXP_ID}/job_${SLURM_JOB_ID}/"
    local CONFIG_OUT="${RES_DIR}/magnet-config.yaml"

    mkdir -p "${RES_DIR}" \
             "${RES_DIR}/metrics_1" "${RES_DIR}/metrics_2" \
             "${RES_DIR}/metrics_3" "${RES_DIR}/metrics_4"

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

    # ── Start Usagi servers ──────────────────────────────────────────────────────
    echo "[$EXP_ID] Starting Usagi servers..."

    for i in 1 2 3 4; do
        local _IP=$(eval echo \$IP_$i)
        local _S=$(eval echo \$S$i)
        srun --nodes=1 --ntasks=1 -w ${_S} \
          --output=logs/server_${i}_${LOG_SUFFIX}.out \
          --error=logs/server_${i}_${LOG_SUFFIX}.err \
          --environment=${EXP_DIR}/docker/usagi-ngc.toml \
          usagi \
            --scheduler-max-in-flight 0 \
            --scheduler-prefill-concurrency 0 \
            --model "openai/gpt-oss-20b" \
            --scheduler_addr "http://${ROUTER_IP}:${ROUTER_PORT}" \
            --host "0.0.0.0" \
            --port ${SERVER_PORT} \
            --tensor-parallel-size 1 \
            --gpu-memory-utilization 0.90 \
            --dtype bfloat16 \
            --kv-cache-dtype fp8 \
            --enable-chunked-prefill \
            --enable-prefix-caching \
            --max-num-seqs 256 \
            --prefix-caching-hash-algo "sha256_cbor" \
            --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' \
            --metrics \
            --metrics-dir "${RES_DIR}/metrics_${i}/" &
        eval "PID_${i}=$!"
    done

    echo "[$EXP_ID] Waiting for servers to initialize..."
    sleep 90

    # ── GPU monitors ─────────────────────────────────────────────────────────────
    echo "[$EXP_ID] Starting GPU monitors..."
    for i in 1 2 3 4; do
        local _S=$(eval echo \$S$i)
        srun --nodes=1 --ntasks=1 -w ${_S} \
          --error=logs/gpu_monitor_${i}_${LOG_SUFFIX}.err --overlap \
          --environment=${EXP_DIR}/docker/usagi-ngc.toml \
          gpu-monitor 0 > "${RES_DIR}/gpu_metrics_${i}.csv" &
        eval "GPU_PID_${i}=$!"
    done

    # ── Start magnet router with wasmtime GuestProfiler profiling ───────────────
    local SHUTDOWN_SECS=600
    echo "[$EXP_ID] Starting magnet on ${ROUTER} with WASM guest profiling (shutdown in ${SHUTDOWN_SECS}s)..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} \
      --output=logs/router_${LOG_SUFFIX}.out \
      --error=logs/router_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/magnet-wasm.toml \
      bash -c "
        env \
          WASM_PROFILE_OUTPUT_DIR='${RES_DIR}' \
        magnet-bin \
          --config '${CONFIG_OUT}' \
          --backend 'http://${IP_1}:${SERVER_PORT}' \
          --backend 'http://${IP_2}:${SERVER_PORT}' \
          --backend 'http://${IP_3}:${SERVER_PORT}' \
          --backend 'http://${IP_4}:${SERVER_PORT}' \
          --push-endpoint '/api/push' &
        MAGNET_PID=\$!
        sleep ${SHUTDOWN_SECS}
        grep -E 'VmHWM|VmRSS' /proc/\${MAGNET_PID}/status > '${RES_DIR}/magnet_rss.txt'
        kill -TERM \$MAGNET_PID
        wait \$MAGNET_PID
      " &
    local ROUTER_PID=$!

    sleep 30

    # ── Health check ──────────────────────────────────────────────────────────────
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

    # ── Benchmark ────────────────────────────────────────────────────────────────
    echo "[$EXP_ID] Starting benchmark..."
    srun --nodes=1 --ntasks=1 -w ${CLIENT} \
      --output=logs/benchmark_${LOG_SUFFIX}.out \
      --error=logs/benchmark_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/evaluation/code/load-generator/docker/rust.toml \
      load-generator \
        --trace "${EXP_DIR}/data/trace_conversational.json" \
        --url "${ROUTER_URL}" \
        --model "openai/gpt-oss-20b" \
        --max-concurrency 1024 \
        --output "${RES_DIR}"

    echo "[$EXP_ID] Benchmark completed. Fetching magnet metrics..."
    local METRICS_CSV="${EXP_DIR}/results/magnet_metrics.csv"
    local CSV_HEADER="run_id,load_penalty,requests_total,requests_ok,requests_failed,cache_hits,cache_misses,cache_hit_ratio_pct,load_imbalance_ratio,ttfb_avg_us,service_time_avg_us,plugin_score_avg_us,plugin_score_count,plugin_event_avg_us,plugin_event_count"
    [ ! -f "$METRICS_CSV" ] && echo "$CSV_HEADER" > "$METRICS_CSV"

    METRICS_JSON=$(curl -sf "http://${ROUTER_IP}:${ROUTER_PORT}/metrics")
    echo "[$EXP_ID] Magnet /metrics:"
    if [ -n "$METRICS_JSON" ]; then
        echo "$METRICS_JSON" | jq .
    else
        echo "[$EXP_ID] WARNING: could not fetch /metrics"
    fi

    METRICS_ROW=$(echo "$METRICS_JSON" \
        | jq -r --arg run_id "${EXP_ID}_job_${SLURM_JOB_ID}" --arg lp "$LOAD_PENALTY" \
            '[$run_id,$lp,
              (.requests_total|tostring),(.requests_ok|tostring),(.requests_failed|tostring),
              (.cache_hits|tostring),(.cache_misses|tostring),(.cache_hit_ratio_pct|tostring),
              (.load_imbalance_ratio|tostring),
              (.ttfb_avg_us|tostring),(.service_time_avg_us|tostring),
              (.plugin_score_avg_us|tostring),(.plugin_score_count|tostring),
              (.plugin_event_avg_us|tostring),(.plugin_event_count|tostring)
             ] | join(",")' 2>/dev/null)
    if [ -n "$METRICS_ROW" ]; then
        echo "$METRICS_ROW" >> "$METRICS_CSV"
        echo "[$EXP_ID] Metrics saved to ${METRICS_CSV}"
    else
        echo "[$EXP_ID] WARNING: could not parse /metrics into CSV row"
    fi

    echo "[$EXP_ID] Stopping services..."

    # Kill remaining services
    kill $PID_1 $PID_2 $PID_3 $PID_4 \
         $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
    wait $PID_1 $PID_2 $PID_3 $PID_4 \
         $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null || true

    wait $ROUTER_PID 2>/dev/null || true

    echo "[$EXP_ID] Magnet max RSS (kernel):"
    if [ -f "${RES_DIR}/magnet_rss.txt" ]; then
        cat "${RES_DIR}/magnet_rss.txt"
    else
        echo "[$EXP_ID] WARNING: magnet_rss.txt not found"
    fi

    echo "[$EXP_ID] WASM guest profiles:"
    if ls "${RES_DIR}"/wasm-profile-slot-*.json > /dev/null 2>&1; then
        ls -lh "${RES_DIR}"/wasm-profile-slot-*.json
    else
        echo "[$EXP_ID] WARNING: no wasm-profile-slot-*.json found"
    fi

    echo "[$EXP_ID] Done."
}

run_experiment ${NODES[0]} ${NODES[1]} ${NODES[2]} ${NODES[3]} ${NODES[4]} ${NODES[5]} 0.01

echo "=========================================="
echo "Experiment completed!"
echo "Check results in: results/magnet_wasmprof_lp_0.01/job_${SLURM_JOB_ID}/"
echo "  magnet_rss.txt           — kernel max RSS (VmHWM) of magnet before shutdown"
echo "  wasm-profile-slot-*.json — WASM guest profiles, view at https://profiler.firefox.com/"
echo "=========================================="
