#!/bin/bash
#SBATCH --job-name=vllm-router-precise
#SBATCH --nodes=6
#SBATCH --ntasks=6
#SBATCH --ntasks-per-node=1
#SBATCH --cpus-per-task=288
#SBATCH --gpus-per-task=1
#SBATCH --time=00:35:00
#SBATCH --account=a-g200
#SBATCH --partition=normal
#SBATCH --output=logs/vllm_router_precise_%j.out
#SBATCH --error=logs/vllm_router_precise_%j.err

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

    local EXP_ID="vllm_router_precise"
    local LOG_SUFFIX="${SLURM_JOB_ID}_${EXP_ID}"
    local RES_DIR="${EXP_DIR}/results/${EXP_ID}/job_${SLURM_JOB_ID}/"
    mkdir -p "${RES_DIR}" "${RES_DIR}/metrics_1" "${RES_DIR}/metrics_2" "${RES_DIR}/metrics_3" "${RES_DIR}/metrics_4"

    echo "[$EXP_ID] Setup: Servers=[$S1, $S2, $S3, $S4], Client=$CLIENT, Router=$ROUTER"

    local IP_1=$(srun --nodes=1 --ntasks=1 -w ${S1} hostname -I | awk '{print $1}')
    local IP_2=$(srun --nodes=1 --ntasks=1 -w ${S2} hostname -I | awk '{print $1}')
    local IP_3=$(srun --nodes=1 --ntasks=1 -w ${S3} hostname -I | awk '{print $1}')
    local IP_4=$(srun --nodes=1 --ntasks=1 -w ${S4} hostname -I | awk '{print $1}')
    local ROUTER_IP=$(srun --nodes=1 --ntasks=1 -w ${ROUTER} hostname -I | awk '{print $1}')

    local SERVER_PORT=8000
    local ROUTER_PORT=8080
    local ROUTER_URL="http://${ROUTER_IP}:${ROUTER_PORT}"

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

    local backend_deadline=$((SECONDS + 300))
    local ip url status
    local -a pending_backends
    while true; do
        pending_backends=()
        for ip in "$IP_1" "$IP_2" "$IP_3" "$IP_4"; do
            url="http://${ip}:${SERVER_PORT}/api/health"
            if ! status=$(curl -s -o /dev/null -w '%{http_code}' \
                           --connect-timeout 1 --max-time 2 "$url") || [[ "$status" != 200 ]]; then
                pending_backends+=("$url")
            fi
        done
        if (( ${#pending_backends[@]} == 0 )); then
            break
        fi
        if (( SECONDS >= backend_deadline )); then
            printf 'ERROR: backend not ready: %s\n' "${pending_backends[@]}" >&2
            kill "$PID_1" "$PID_2" "$PID_3" "$PID_4" 2>/dev/null
            return 1
        fi
        sleep 2
    done
    echo "All Usagi backends are ready."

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

    echo "[$EXP_ID] Starting vllm-router (kv_aware) on ${ROUTER}..."
    srun --nodes=1 --ntasks=1 -w ${ROUTER} --output=logs/router_${LOG_SUFFIX}.out --error=logs/router_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/evaluation/dependencies/vllm-router-0.1.17/docker/vllm-router.toml \
      vllm-router \
        --host "0.0.0.0" \
        --port ${ROUTER_PORT} \
        --worker-urls "http://${IP_1}:${SERVER_PORT}/api" "http://${IP_2}:${SERVER_PORT}/api" "http://${IP_3}:${SERVER_PORT}/api" "http://${IP_4}:${SERVER_PORT}/api" \
        --policy kv_aware \
        --kv-event-model "openai/gpt-oss-20b" \
        --kv-event-block-size 16 \
        --kv-event-source "http://${IP_1}:${SERVER_PORT}/api=tcp://${IP_1}:5557" \
        --kv-event-source "http://${IP_2}:${SERVER_PORT}/api=tcp://${IP_2}:5557" \
        --kv-event-source "http://${IP_3}:${SERVER_PORT}/api=tcp://${IP_3}:5557" \
        --kv-event-source "http://${IP_4}:${SERVER_PORT}/api=tcp://${IP_4}:5557" \
        --kv-event-replay-source "http://${IP_1}:${SERVER_PORT}/api=tcp://${IP_1}:5558" \
        --kv-event-replay-source "http://${IP_2}:${SERVER_PORT}/api=tcp://${IP_2}:5558" \
        --kv-event-replay-source "http://${IP_3}:${SERVER_PORT}/api=tcp://${IP_3}:5558" \
        --kv-event-replay-source "http://${IP_4}:${SERVER_PORT}/api=tcp://${IP_4}:5558" &
    local ROUTER_PID=$!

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
        sleep 30
    done

    if [ $READY -eq 0 ]; then
        echo "[$EXP_ID] ERROR: Router failed to start."
        kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 2>/dev/null
        return 1
    fi
    echo "[$EXP_ID] Router is ready!"

    echo "[$EXP_ID] Starting benchmark..."
    srun --nodes=1 --ntasks=1 -w ${CLIENT} --output=logs/benchmark_${LOG_SUFFIX}.out --error=logs/benchmark_${LOG_SUFFIX}.err \
      --environment=${MAGNET_ROOT}/evaluation/code/load-generator/docker/rust.toml \
      load-generator \
        --trace "${EXP_DIR}/data/trace_conversational.json" \
        --url "${ROUTER_URL}" \
        --model "openai/gpt-oss-20b" \
        --max-concurrency 4096 \
        --output "${RES_DIR}"

    echo "[$EXP_ID] Benchmark completed. Stopping services..."
    kill $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
    wait $ROUTER_PID $PID_1 $PID_2 $PID_3 $PID_4 $GPU_PID_1 $GPU_PID_2 $GPU_PID_3 $GPU_PID_4 2>/dev/null
    echo "[$EXP_ID] Done."
}

run_experiment ${NODES[0]} ${NODES[1]} ${NODES[2]} ${NODES[3]} ${NODES[4]} ${NODES[5]} || exit $?

echo "=========================================="
echo "Experiment completed!"
echo "Check results in: results/vllm_router_precise/job_${SLURM_JOB_ID}/"
echo "=========================================="