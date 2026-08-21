#!/usr/bin/env bash
# Run a face-detection load testing experiment through magnet scheduler.
#
# Usage:
#   ./examples/run_experiment.sh <input.png> <arrival_rate> <duration_sec>

set -euo pipefail

# ── Args ──────────────────────────────────────────────────────────────────────
if [[ $# -ne 3 ]]; then
    echo "Usage: $0 <input.png> <arrival_rate> <duration_sec>"
    exit 1
fi

INPUT="$1"
RATE="$2"
DURATION="$3"

if [[ ! -f "$INPUT" ]]; then
    echo "Error: input file '$INPUT' not found."
    exit 1
fi

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPT_DIR/../.."
BACKEND_DIR="$SCRIPT_DIR/backend"
MODEL="$BACKEND_DIR/seeta_fd_frontal_v1.0.bin"

SCHEDULER_BIN="$ROOT/target/release/magnet-bin"
BACKEND_BIN="$ROOT/target/release/face-detection-backend"

SCHEDULER_ADDR="127.0.0.1"
BACKEND_ADDR1="127.0.0.1:9000"
BACKEND_ADDR2="127.0.0.1:9001"
CONFIG_TMP="$(mktemp /tmp/magnet-config.XXXXXX.yaml)"
PAYLOAD_TMP="$(mktemp /tmp/magnet-payload.XXXXXX.json)"

# ── Cleanup ───────────────────────────────────────────────────────────────────
SCHEDULER_PID=""
BACKEND_PID1=""
BACKEND_PID2=""

cleanup() {
    echo ""
    echo "[cleanup] stopping processes..."
    [[ -n "$BACKEND_PID1" ]]  && kill "$BACKEND_PID1"  2>/dev/null || true
    [[ -n "$BACKEND_PID2" ]]  && kill "$BACKEND_PID2"  2>/dev/null || true
    [[ -n "$SCHEDULER_PID" ]] && kill "$SCHEDULER_PID" 2>/dev/null || true
    rm -f "$CONFIG_TMP" "$PAYLOAD_TMP"
}
trap cleanup EXIT INT TERM

# ── Build ─────────────────────────────────────────────────────────────────────
echo "[build] Compiling Magnet and Examples..."
#cargo clean
cargo build --release --workspace 2>&1 | tail -3

# ── Config ────────────────────────────────────────────────────────────────────
cat > "$CONFIG_TMP" <<EOF
listen_addr: "$SCHEDULER_ADDR"
dispatch_mode: push_pull
push_batch_size: 100
push_batch_timeout_ms: 500
pull_batch_size: 10
pull_timeout_ms: 5000
backends:
  - addr: "http://$BACKEND_ADDR1"
    name: "fd-backend-0"
  - addr: "http://$BACKEND_ADDR2"
    name: "fd-backend-1"
plugin:
  affinity_plugin: "$ROOT/target/wasm32-wasip2/release/least_loaded.wasm"
  wasm_pool_size: 1
EOF

# ── Start scheduler ───────────────────────────────────────────────────────────
echo "[start] scheduler on $SCHEDULER_ADDR"
"$SCHEDULER_BIN" --config "$CONFIG_TMP" > /tmp/scheduler.log 2>&1 &
SCHEDULER_PID=$!

# ── Start backends ────────────────────────────────────────────────────────────
echo "[start] face-detection backend 0 on $BACKEND_ADDR1"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR1" \
    --scheduler-url "http://$SCHEDULER_ADDR:8080" \
    --pull \
    --max-in-flight 1000 \
    --model-path "$MODEL" \
    > /tmp/fd-backend-0.log 2>&1 &
BACKEND_PID1=$!

echo "[start] face-detection backend 1 on $BACKEND_ADDR2"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR2" \
    --scheduler-url "http://$SCHEDULER_ADDR:8080" \
    --pull \
    --max-in-flight 1000 \
    --model-path "$MODEL" \
    > /tmp/fd-backend-1.log 2>&1 &
BACKEND_PID2=$!

# ── Wait for readiness ────────────────────────────────────────────────────────
echo "[wait] waiting for scheduler health..."
for i in $(seq 1 30); do
    if curl -sf "http://$SCHEDULER_ADDR:8080/health" > /dev/null 2>&1; then
        echo "[wait] scheduler ready"
        break
    fi
    sleep 5
    if [[ $i -eq 30 ]]; then
        echo "Error: scheduler did not start in time."
        echo "--- scheduler log ---"
        cat /tmp/scheduler.log
        exit 1
    fi
done

echo "[wait] waiting for backend 0 health..."
for i in $(seq 1 30); do
    if curl -sf "http://$BACKEND_ADDR1/health" > /dev/null 2>&1; then
        echo "[wait] backend 0 ready"
        break
    fi
    sleep 5
    if [[ $i -eq 30 ]]; then
        echo "Error: backend 0 did not start in time."
        echo "--- backend 0 log ---"
        cat /tmp/fd-backend-0.log
        exit 1
    fi
done

echo "[wait] waiting for backend 1 health..."
for i in $(seq 1 30); do
    if curl -sf "http://$BACKEND_ADDR2/health" > /dev/null 2>&1; then
        echo "[wait] backend 1 ready"
        break
    fi
    sleep 5
    if [[ $i -eq 30 ]]; then
        echo "Error: backend 1 did not start in time."
        echo "--- backend 1 log ---"
        cat /tmp/fd-backend-1.log
        exit 1
    fi
done

# ── Prepare Payload ───────────────────────────────────────────────────────────
echo "[prepare] base64 encoding image..."
BASE64_ENCODED=$(base64 -w 0 < "$INPUT")
echo "$BASE64_ENCODED" | jq -R --slurp '{image: .}' > "$PAYLOAD_TMP"

# ── Run Load Test ─────────────────────────────────────────────────────────────
OUT_DIR="$SCRIPT_DIR/experiment_outputs"
mkdir -p "$OUT_DIR"

echo "[load] starting python load generator..."
python3 "$SCRIPT_DIR/load_generator.py" \
    --url "http://$SCHEDULER_ADDR:8080/request" \
    --payload "$PAYLOAD_TMP" \
    --rate "$RATE" \
    --duration "$DURATION" \
    --output-dir "$OUT_DIR"

sleep 10

# ── Show Logs ─────────────────────────────────────────────────────────────────
cat /tmp/scheduler.log
#cat /tmp/fd-backend-0.log
#cat /tmp/fd-backend-1.log