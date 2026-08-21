#!/usr/bin/env bash
# Run a social-network NO-CACHE experiment through the Magnet scheduler.
# Uses round-robin routing instead of cache-affinity, so all other variables
# (backend, data, workload) are identical to run_experiment.sh — this isolates
# the effect of cache-aware routing.
#
# Usage:
#   ./run_experiment_no_cache.sh [options]
#
# Options:
#   --rate              <req/s>     target arrival rate              (default: 16)
#   --dur               <sec>       benchmark duration in secs      (default: 600)
#   --threads           <n>         wrk2 thread count               (default: 16)
#   --users             <n>         number of social-graph users    (default: 962)
#   --zipf-s            <s>         Zipf skew parameter             (default: 0.9)
#   --cache             <n>         per-instance LRU capacity       (default: 512)
#   --scheduler         <host:port> address of the Magnet scheduler (default: 127.0.0.1:8085)
#   --no-seed           skip social-graph init and post population
#   --no-docker         skip docker compose up (assume DSB stack already running)
#   --no-local-scheduler  skip starting the scheduler binary (use with --scheduler for remote)
#
# Environment variables:
#   LOAD_GENERATOR_BACKEND   load-generator (default) | wrk2
#
# Prerequisites:
#   - Docker + Docker Compose
#   - wrk2  (https://github.com/giltene/wrk2)          [used for warm-up, and when LOAD_GENERATOR_BACKEND=wrk2]
#   - Python 3 (aiohttp is installed into a venv by deps/setup.sh)
#   - cargo / rustup with wasm32-wasip2 target

set -euo pipefail

# ── Defaults ──────────────────────────────────────────────────────────────────
RATE=16
DURATION=600
WRK_THREADS=16
ZIPF_S=0.9
CACHE_CAPACITY=512
SKIP_SEED=0
SKIP_DOCKER=0
SKIP_LOCAL_SCHEDULER=0
NUM_USERS=962
SCHEDULER_ADDR="127.0.0.1:8085"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --rate)      RATE="$2";           shift 2 ;;
        --dur)       DURATION="$2";       shift 2 ;;
        --threads)   WRK_THREADS="$2";    shift 2 ;;
        --zipf-s)    ZIPF_S="$2";         shift 2 ;;
        --cache)     CACHE_CAPACITY="$2"; shift 2 ;;
        --users)     NUM_USERS="$2";      shift 2 ;;
        --scheduler) SCHEDULER_ADDR="$2"; shift 2 ;;
        --no-seed)              SKIP_SEED=1;             shift ;;
        --no-docker)            SKIP_DOCKER=1;           shift ;;
        --no-local-scheduler)   SKIP_LOCAL_SCHEDULER=1;  shift ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MAGNET_ROOT="$(cd "$SCRIPT_DIR/../../../../magnet" && pwd)"
DEPS_DIR="$SCRIPT_DIR/deps"
DSB_DIR="$DEPS_DIR/DeathStarBench"

# Use the venv created by deps/setup.sh if present, else fall back to system python3.
PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
[ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3)"

SCHEDULER_BIN="$MAGNET_ROOT/target/release/magnet-bin"
BACKEND_BIN="$SCRIPT_DIR/target/release/social-network-backend"
WASM_BIN="$MAGNET_ROOT/target/wasm32-wasip2/release/round_robin.wasm"
CONFIG_TMPL="$SCRIPT_DIR/config/magnet.yaml"
LOAD_GENERATOR_BIN="$SCRIPT_DIR/load-generator/target/release/load-generator"

BACKEND_ADDR0="127.0.0.1:9000"
BACKEND_ADDR1="127.0.0.1:9001"
BACKEND_ADDR2="127.0.0.1:9002"
BACKEND_ADDR3="127.0.0.1:9003"

# Ports as exposed in deps/docker-compose.yml
NGINX_PORT=8082
POST_MONGO_URI="mongodb://localhost:27019"
USER_TIMELINE_REDIS_URL="redis://localhost:6383"
HOME_TIMELINE_REDIS_URL="redis://localhost:6381"

CONFIG_TMP="$(mktemp /tmp/magnet-config-sn.XXXXXX.yaml)"

LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR"
TS="$(date +%Y%m%d-%H%M%S)"
SCHEDULER_LOG="$LOG_DIR/scheduler-no-cache-${TS}.log"
BACKEND_LOG0="$LOG_DIR/backend-0-no-cache-${TS}.log"
BACKEND_LOG1="$LOG_DIR/backend-1-no-cache-${TS}.log"
BACKEND_LOG2="$LOG_DIR/backend-2-no-cache-${TS}.log"
BACKEND_LOG3="$LOG_DIR/backend-3-no-cache-${TS}.log"

# ── PIDs for cleanup ──────────────────────────────────────────────────────────
SCHEDULER_PID=""
BACKEND_PID0=""
BACKEND_PID1=""
BACKEND_PID2=""
BACKEND_PID3=""
LG_PID=""

_kill_wait() {
    local pid="$1"
    [[ -z "$pid" ]] && return
    kill "$pid" 2>/dev/null || return
    local i=0
    while kill -0 "$pid" 2>/dev/null && (( i < 30 )); do
        sleep 0.1; (( i++ ))
    done
    kill -9 "$pid" 2>/dev/null || true
}

cleanup() {
    set +e
    echo ""
    echo "[cleanup] stopping processes..."
    _kill_wait "$LG_PID"
    _kill_wait "$BACKEND_PID0"
    _kill_wait "$BACKEND_PID1"
    _kill_wait "$BACKEND_PID2"
    _kill_wait "$BACKEND_PID3"
    _kill_wait "$SCHEDULER_PID"
    # fallback: kill any stray processes by binary name
    pkill -TERM -f "social-network-backend" 2>/dev/null || true
    pkill -TERM -f "magnet-bin"             2>/dev/null || true
    pkill -TERM -f "load-generator"         2>/dev/null || true
    sleep 1
    pkill -9 -f "social-network-backend" 2>/dev/null || true
    pkill -9 -f "magnet-bin"             2>/dev/null || true
    pkill -9 -f "load-generator"         2>/dev/null || true
    rm -f "$CONFIG_TMP"
    if [[ "$SKIP_DOCKER" -eq 0 ]]; then
        echo "[cleanup] stopping Docker stack..."
        docker-compose -f "$DEPS_DIR/docker-compose.yml" down 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

# ── 1. Clone DSB and build images ─────────────────────────────────────────────
echo "[deps] running setup..."
bash "$DEPS_DIR/setup.sh"

# ── 2. Start Docker stack ─────────────────────────────────────────────────────
if [[ "$SKIP_DOCKER" -eq 0 ]]; then
    echo "[docker] starting DeathStarBench stack..."
    docker-compose -f "$DEPS_DIR/docker-compose.yml" up -d

    echo "[docker] waiting for nginx-thrift on port $NGINX_PORT..."
    for i in $(seq 1 60); do
        if curl -sf "http://localhost:$NGINX_PORT/" > /dev/null 2>&1; then
            echo "[docker] nginx-thrift ready"
            break
        fi
        sleep 5
        if [[ $i -eq 60 ]]; then
            echo "Error: nginx-thrift did not become ready in time."
            docker-compose -f "$DEPS_DIR/docker-compose.yml" logs --tail=20 nginx-thrift
            exit 1
        fi
    done

    MEDIA_PORT="${MEDIA_FRONTEND_PORT:-8081}"
    echo "[docker] waiting for media-frontend on port $MEDIA_PORT..."
    for i in $(seq 1 60); do
        code=$(curl -s -o /dev/null -w "%{http_code}" "http://localhost:$MEDIA_PORT/" 2>/dev/null || echo "000")
        if [[ "$code" != "000" ]]; then
            echo "[docker] media-frontend ready (HTTP $code)"
            break
        fi
        sleep 5
        if [[ $i -eq 60 ]]; then
            echo "[docker] warning: media-frontend did not become ready — continuing anyway"
        fi
    done
fi

# ── 3. Seed social graph and populate posts ───────────────────────────────────
if [[ "$SKIP_SEED" -eq 0 ]]; then
    echo "[seed] initialising social graph..."
    sleep 15  # wait a bit for MongoDB to be ready
    cd "$DSB_DIR/socialNetwork"
    "$PYTHON_BIN" "$SCRIPT_DIR/init_social_graph.py" \
        --ip localhost --port "$NGINX_PORT" \
        --media-url "http://localhost:${MEDIA_FRONTEND_PORT:-8081}" \
        --graph socfb-Reed98 \
        --compose \
        --rate "${INIT_RATE:-1000}" \
        --media-rate "${MEDIA_INIT_RATE:-100}" \
        --limit "${MEDIA_LIMIT:-50}" \
        --seed "${SEED:-42}" \
        --posts-min "${POSTS_MIN:-20}" \
        --posts-max "${POSTS_MAX:-20}" \
        --text-len-min "${TEXT_LEN_MIN:-64}" \
        --text-len-max "${TEXT_LEN_MAX:-1024}" \
        --mentions-max "${MENTIONS_MAX:-3}" \
        --urls-max "${URLS_MAX:-2}" \
        --media-count-min "${MEDIA_COUNT_MIN:-1}" \
        --media-max "${MEDIA_MAX:-5}"
fi

# ── 4. Build Magnet core + this artifact's backend ────────────────────────────
echo "[build] compiling Magnet core (scheduler + round-robin plugin)..."
(
    cd "$MAGNET_ROOT"
    rustup target add wasm32-wasip2 2>/dev/null || true
    cargo build --release -p magnet -p round-robin | tail -5
)
echo "[build] compiling social-network backend..."
(
    cd "$SCRIPT_DIR"
    cargo build --release -p social-network-backend | tail -5
)

# ── 5. Generate magnet.yaml with correct WASM path ───────────────────────────
echo "[config] generating magnet.yaml..."
WASM_PATH="$WASM_BIN" envsubst < "$CONFIG_TMPL" > "$CONFIG_TMP"

# ── 6. Start scheduler ────────────────────────────────────────────────────────
if [[ "$SKIP_LOCAL_SCHEDULER" -eq 0 ]]; then
    echo "[start] Magnet scheduler on $SCHEDULER_ADDR (round-robin)"
    "$SCHEDULER_BIN" --config "$CONFIG_TMP" > "$SCHEDULER_LOG" 2>&1 &
    SCHEDULER_PID=$!
else
    echo "[start] skipping local scheduler (using remote $SCHEDULER_ADDR)"
fi

# ── 7. Start backends ─────────────────────────────────────────────────────────
echo "[start] backend-0 on $BACKEND_ADDR0"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR0" \
    --scheduler-url "http://$SCHEDULER_ADDR" \
    --post-mongo-uri "$POST_MONGO_URI" \
    --user-timeline-redis-url "$USER_TIMELINE_REDIS_URL" \
    --home-timeline-redis-url "$HOME_TIMELINE_REDIS_URL" \
    --cache-capacity "$CACHE_CAPACITY" \
    --media-frontend-url "http://localhost:${MEDIA_FRONTEND_PORT:-8081}" \
    --pull \
    > "$BACKEND_LOG0" 2>&1 &
BACKEND_PID0=$!

echo "[start] backend-1 on $BACKEND_ADDR1"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR1" \
    --scheduler-url "http://$SCHEDULER_ADDR" \
    --post-mongo-uri "$POST_MONGO_URI" \
    --user-timeline-redis-url "$USER_TIMELINE_REDIS_URL" \
    --home-timeline-redis-url "$HOME_TIMELINE_REDIS_URL" \
    --cache-capacity "$CACHE_CAPACITY" \
    --media-frontend-url "http://localhost:${MEDIA_FRONTEND_PORT:-8081}" \
    --pull \
    > "$BACKEND_LOG1" 2>&1 &
BACKEND_PID1=$!

echo "[start] backend-2 on $BACKEND_ADDR2"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR2" \
    --scheduler-url "http://$SCHEDULER_ADDR" \
    --post-mongo-uri "$POST_MONGO_URI" \
    --user-timeline-redis-url "$USER_TIMELINE_REDIS_URL" \
    --home-timeline-redis-url "$HOME_TIMELINE_REDIS_URL" \
    --cache-capacity "$CACHE_CAPACITY" \
    --media-frontend-url "http://localhost:${MEDIA_FRONTEND_PORT:-8081}" \
    --pull \
    > "$BACKEND_LOG2" 2>&1 &
BACKEND_PID2=$!

echo "[start] backend-3 on $BACKEND_ADDR3"
"$BACKEND_BIN" \
    --listen "$BACKEND_ADDR3" \
    --scheduler-url "http://$SCHEDULER_ADDR" \
    --post-mongo-uri "$POST_MONGO_URI" \
    --user-timeline-redis-url "$USER_TIMELINE_REDIS_URL" \
    --home-timeline-redis-url "$HOME_TIMELINE_REDIS_URL" \
    --cache-capacity "$CACHE_CAPACITY" \
    --media-frontend-url "http://localhost:${MEDIA_FRONTEND_PORT:-8081}" \
    --pull \
    > "$BACKEND_LOG3" 2>&1 &
BACKEND_PID3=$!

# ── 8. Wait for readiness ──────────────────────────────────────────────────────
wait_ready() {
    local name="$1" url="$2" log="$3"
    echo "[wait] $name..."
    for i in $(seq 1 30); do
        if curl -sf "$url" > /dev/null 2>&1; then
            echo "[wait] $name ready"
            return
        fi
        sleep 2
        if [[ $i -eq 30 ]]; then
            echo "Error: $name did not start in time."
            cat "$log"
            exit 1
        fi
    done
}

if [[ "$SKIP_LOCAL_SCHEDULER" -eq 0 ]]; then
    wait_ready "scheduler" "http://$SCHEDULER_ADDR/health" "$SCHEDULER_LOG"
fi
wait_ready "backend-0" "http://$BACKEND_ADDR0/health" "$BACKEND_LOG0"
wait_ready "backend-1" "http://$BACKEND_ADDR1/health" "$BACKEND_LOG1"
wait_ready "backend-2" "http://$BACKEND_ADDR2/health" "$BACKEND_LOG2"
wait_ready "backend-3" "http://$BACKEND_ADDR3/health" "$BACKEND_LOG3"

# ── 9. Run benchmark ──────────────────────────────────────────────────────────
BENCH_BACKEND="${LOAD_GENERATOR_BACKEND:-load-generator}"
echo ""
echo "[bench] backend=${BENCH_BACKEND}  round-robin  rate=${RATE} rps  duration=${DURATION}s  users=${NUM_USERS}  zipf_s=${ZIPF_S}"
echo "        target: http://$SCHEDULER_ADDR"
echo ""

cd "$DSB_DIR/wrk2"
echo "[bench] warming up (60s at 10 rps, 2 thread, 20 connections)..."
NUM_USERS="$NUM_USERS" ZIPF_S="$ZIPF_S" SCHEDULER_ADDR="$SCHEDULER_ADDR" \
    ./wrk -t 2 -c 20 -R 10 -d 60s \
    -s "$SCRIPT_DIR/bench/read_timeline_zipf.lua" \
    "http://$SCHEDULER_ADDR"
echo "[bench] warm-up done"

if [[ "$BENCH_BACKEND" == "load-generator" ]]; then
    CACHE_CAPACITY="$CACHE_CAPACITY" "$LOAD_GENERATOR_BIN" \
        --scheduler-url "http://$SCHEDULER_ADDR" \
        --rate "$RATE" \
        --duration "$DURATION" \
        --connections 200 \
        --users "$NUM_USERS" \
        --zipf-s "$ZIPF_S" \
        --experiment "round-robin" \
        --output "$LOG_DIR/results-lg.csv" &
    LG_PID=$!
    wait "$LG_PID" || true
    LG_PID=""
else
    CSV_OUT="$LOG_DIR/results.csv" \
    EXPERIMENT_NAME="round-robin" \
    TARGET_RATE="$RATE" \
    DURATION_S="$DURATION" \
    CACHE_CAPACITY="$CACHE_CAPACITY" \
    NUM_USERS="$NUM_USERS" ZIPF_S="$ZIPF_S" SCHEDULER_ADDR="$SCHEDULER_ADDR" \
        ./wrk -t "$WRK_THREADS" -c 250 -R "$RATE" -d "${DURATION}s" \
        -s "$SCRIPT_DIR/bench/read_timeline_zipf.lua" \
        "http://$SCHEDULER_ADDR"
fi

echo "[bench] done — cleanup via EXIT trap"
