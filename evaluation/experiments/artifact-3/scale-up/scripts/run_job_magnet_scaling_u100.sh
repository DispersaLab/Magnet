#!/bin/bash
#SBATCH --job-name=magnet-scaling-u100
#SBATCH --nodes=6
#SBATCH --ntasks=6
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=288
#SBATCH --gpus-per-task=1
#SBATCH --time=00:35:00
#SBATCH --account=a-g200
#SBATCH --partition=normal
#SBATCH --output=logs/magnet_scaling_u100_%j.out
#SBATCH --error=logs/magnet_scaling_u100_%j.err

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

    local EXP_ID="magnet_scaling_u100"
    local SCALE_UP=100000
    local SCALE_DOWN=0.4
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"
    local RES_DIR="${EXP_DIR}/results/${EXP_ID}/job_${SLURM_JOB_ID}"
    local CONFIG_OUT="${RES_DIR}/magnet-config.yaml"
    mkdir -p "${EXP_DIR}/results/${EXP_ID}" && mkdir "${RES_DIR}" || return 1
    mkdir -p "${RES_DIR}/metrics_1" "${RES_DIR}/metrics_2" "${RES_DIR}/metrics_3" "${RES_DIR}/metrics_4" || return 1
    printf '1\n' > "${RES_DIR}/launcher-exit-code" || return 1

    echo "[$EXP_ID] Setup: Servers=[$S1, $S2, $S3, $S4], Client=$CLIENT, Router=$ROUTER, Load Penalty=$LOAD_PENALTY"

    local IP_1=$(srun --nodes=1 --ntasks=1 -w ${S1} hostname -I | awk '{print $1}')
    local IP_2=$(srun --nodes=1 --ntasks=1 -w ${S2} hostname -I | awk '{print $1}')
    local IP_3=$(srun --nodes=1 --ntasks=1 -w ${S3} hostname -I | awk '{print $1}')
    local IP_4=$(srun --nodes=1 --ntasks=1 -w ${S4} hostname -I | awk '{print $1}')
    local ROUTER_IP=$(srun --nodes=1 --ntasks=1 -w ${ROUTER} hostname -I | awk '{print $1}')

    local SERVER_PORT=8000
    local ROUTER_PORT=8080
    local ROUTER_URL="http://${ROUTER_IP}:${ROUTER_PORT}/api"

    # The resolved YAML retains its defaults when CLI thresholds override them.
    jq -n --arg id "$EXP_ID" --argjson up "$SCALE_UP" --argjson down "$SCALE_DOWN" '
        {experiment: $id, serving_devices: 4, initial_active: 1, scaling_enabled: true,
         scale_up_threshold: $up, scale_down_ratio: $down, scale_down_absolute: ($up * $down)}
    ' > "${RES_DIR}/run.json" || return 1

    # ── Prepare magnet config (with the scaling block) ────────────────
    echo "[$EXP_ID] Preparing magnet config..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      python3 "${EXP_DIR}/scripts/prepare_config.py" \
        --model "openai/gpt-oss-20b" \
        --config "${EXP_DIR}/config/magnet-scaling-u100.yaml" \
        --out "${CONFIG_OUT}" \
        --hf-cache-dir "${SCRATCH}/usagi_cache" \
        --load-penalty "${LOAD_PENALTY}"

    if [ $? -ne 0 ]; then
        echo "[$EXP_ID] ERROR: prepare_config.py failed."
        return 1
    fi
    echo "[$EXP_ID] Config written to ${CONFIG_OUT}"

    echo "[$EXP_ID] Starting Usagi servers..."

    srun --nodes=1 --ntasks=1 -w ${S1} --output=logs/server_1_${LOG_SUFFIX}.out --error=logs/server_1_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT} --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' --metrics --metrics-dir "${RES_DIR}/metrics_1/" &
    local PID_1=$!

    srun --nodes=1 --ntasks=1 -w ${S2} --output=logs/server_2_${LOG_SUFFIX}.out --error=logs/server_2_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT} --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' --metrics --metrics-dir "${RES_DIR}/metrics_2/" &
    local PID_2=$!

    srun --nodes=1 --ntasks=1 -w ${S3} --output=logs/server_3_${LOG_SUFFIX}.out --error=logs/server_3_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT} --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' --metrics --metrics-dir "${RES_DIR}/metrics_3/" &
    local PID_3=$!

    srun --nodes=1 --ntasks=1 -w ${S4} --output=logs/server_4_${LOG_SUFFIX}.out --error=logs/server_4_${LOG_SUFFIX}.err \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      usagi --scheduler-max-in-flight 0 --scheduler-prefill-concurrency 0 --model "openai/gpt-oss-20b" --scheduler_addr http://${ROUTER_IP}:${ROUTER_PORT} --host "0.0.0.0" --port ${SERVER_PORT} --tensor-parallel-size 1 --gpu-memory-utilization 0.90 --dtype bfloat16 --kv-cache-dtype fp8 --enable-chunked-prefill --enable-prefix-caching --max-num-seqs 256 --prefix-caching-hash-algo "sha256_cbor" --kv-events-config '{"enable_kv_cache_events": true, "replay_endpoint": "tcp://*:5558"}' --metrics --metrics-dir "${RES_DIR}/metrics_4/" &
    local PID_4=$!

    echo "[$EXP_ID] Waiting for servers to initialize..."
    sleep 90

    # Launch GPU monitor on each server node
    echo "[$EXP_ID] Starting GPU monitors..."
    srun --nodes=1 --ntasks=1 -w ${S1} --error=logs/gpu_monitor_1_${LOG_SUFFIX}.err --overlap \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      gpu-monitor 0 > "${RES_DIR}/gpu_metrics_1.csv" &
    local GPU_PID_1=$!
    srun --nodes=1 --ntasks=1 -w ${S2} --error=logs/gpu_monitor_2_${LOG_SUFFIX}.err --overlap \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      gpu-monitor 0 > "${RES_DIR}/gpu_metrics_2.csv" &
    local GPU_PID_2=$!
    srun --nodes=1 --ntasks=1 -w ${S3} --error=logs/gpu_monitor_3_${LOG_SUFFIX}.err --overlap \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      gpu-monitor 0 > "${RES_DIR}/gpu_metrics_3.csv" &
    local GPU_PID_3=$!
    srun --nodes=1 --ntasks=1 -w ${S4} --error=logs/gpu_monitor_4_${LOG_SUFFIX}.err --overlap \
      --environment=${EXP_DIR}/docker/usagi-ngc.toml \
      gpu-monitor 0 > "${RES_DIR}/gpu_metrics_4.csv" &
    local GPU_PID_4=$!

    # ── Start magnet router. All 4 backends are listed; the scaling
    # block in the config (initial_active: 1) starts with only 1 active and
    # scales up to 4 based on active in-flight tokens. ─────────────────────────
    echo "[$EXP_ID] Starting magnet on ${ROUTER} (serverless: 1 -> 4)..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} --output="${RES_DIR}/router.out" --error="${RES_DIR}/router.err" \
      --environment=${EXP_DIR}/docker/magnet.toml \
      magnet-bin \
        --config "${CONFIG_OUT}" \
        --backend "http://${IP_1}:${SERVER_PORT}" \
        --backend "http://${IP_2}:${SERVER_PORT}" \
        --backend "http://${IP_3}:${SERVER_PORT}" \
        --backend "http://${IP_4}:${SERVER_PORT}" \
        --scale-up-threshold "${SCALE_UP}" \
        --scale-down-threshold "${SCALE_DOWN}" \
        --push-endpoint "/api/push" &
    local ROUTER_PID=$!

    sleep 30
    local MAX_RETRIES=10
    local RETRY_COUNT=0
    local READY=0

    echo "[$EXP_ID] Waiting for router health check..."
    while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
        if curl -sf --max-time 12 "http://${ROUTER_IP}:${ROUTER_PORT}/health" \
            -o "${RES_DIR}/readiness.json" &&
            jq -e '.backends | length == 4 and all(.healthy == true)' "${RES_DIR}/readiness.json" >/dev/null; then
            READY=1
            break
        fi
        RETRY_COUNT=$((RETRY_COUNT + 1))
        echo "[$EXP_ID] Router not ready yet (attempt ${RETRY_COUNT}/${MAX_RETRIES})..."
        if [ "$RETRY_COUNT" -lt "$MAX_RETRIES" ]; then sleep 30; fi
    done

    if [ $READY -eq 0 ]; then
        echo "[$EXP_ID] ERROR: Expected four healthy backends, including standby. See readiness.json."
        kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
        wait $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
        return 1
    fi
    echo "[$EXP_ID] Router is ready!"

    echo "[$EXP_ID] Starting benchmark..."
    srun --nodes=1 --ntasks=1 -w ${CLIENT} --output=logs/benchmark_${LOG_SUFFIX}.out --error=logs/benchmark_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/evaluation/code/load-generator/docker/rust.toml \
      bash -c '
        window=$1
        shift
        started=$(date -u +%s.%N) || exit 1
        load-generator "$@"
        status=$?
        finished=$(date -u +%s.%N) || exit 1
        printf "client_start_epoch_s,client_end_epoch_s\n%s,%s\n" "$started" "$finished" > "$window" || exit 1
        exit "$status"
      ' _ "${RES_DIR}/benchmark-window.csv" \
        --trace "${EXP_DIR}/data/trace_conversational.json" \
        --url "${ROUTER_URL}" \
        --model "openai/gpt-oss-20b" \
        --max-concurrency 4096 \
        --output "${RES_DIR}"

    local BENCHMARK_STATUS=$?
    if [ "$BENCHMARK_STATUS" -eq 0 ]; then
        sleep 2  # Allow the 1 Hz GPU monitors to sample past the client exit timestamp.
        echo "[$EXP_ID] Benchmark completed. Fetching magnet metrics..."
        local METRICS_CSV="${EXP_DIR}/results/magnet_metrics.csv"
        local CSV_HEADER="run_id,load_penalty,requests_total,requests_ok,requests_failed,cache_hits,cache_misses,cache_hit_ratio_pct,load_imbalance_ratio,ttfb_avg_us,service_time_avg_us,plugin_score_avg_us,plugin_score_count,plugin_event_avg_us,plugin_event_count"
        local METRICS_ROW=$(curl -sf --max-time 12 "http://${ROUTER_IP}:${ROUTER_PORT}/metrics" \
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
            (
                flock -x 9 || exit 1
                [ -s "$METRICS_CSV" ] || echo "$CSV_HEADER"
                echo "$METRICS_ROW"
            ) 9>>"$METRICS_CSV" >&9 || echo "[$EXP_ID] WARNING: could not append $METRICS_CSV"
        else
            echo "[$EXP_ID] WARNING: could not fetch /metrics"
        fi
    fi

    echo "[$EXP_ID] Stopping services..."
    kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
    wait $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
    printf '%s\n' "$BENCHMARK_STATUS" > "${RES_DIR}/launcher-exit-code" || return 1
    return "$BENCHMARK_STATUS"
}

run_experiment ${NODES[0]} ${NODES[1]} ${NODES[2]} ${NODES[3]} ${NODES[4]} ${NODES[5]} 0.01 || exit $?

echo "=========================================="
echo "Experiment completed!"
echo "Check results in: results/magnet_scaling_u100/job_${SLURM_JOB_ID}/"
echo "=========================================="
