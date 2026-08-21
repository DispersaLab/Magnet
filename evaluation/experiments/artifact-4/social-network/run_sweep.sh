#!/usr/bin/env bash
# Sweep run_experiment and run_experiment_no_cache over LRU sizes 64/128/256/512/1024.
#
# The DSB stack is started and seeded once, here, and reused by every run: the
# workload is read-only, so the seeded graph never changes. Between runs the stack
# is stopped and started again, which restarts every process while keeping the data.
# It is torn down and its volumes pruned at the end of the sweep.
#
# All other arguments (--rate, --dur, --threads, etc.) are forwarded to the
# sub-scripts. Do NOT pass --cache; it is managed by this sweep.
#
# --repeats <n>  repeats the full sweep n times (default: 1).
#
# Usage: ./run_sweep.sh [options]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPS_DIR="$SCRIPT_DIR/deps"
DSB_DIR="$DEPS_DIR/DeathStarBench"
COMPOSE=(docker-compose -f "$DEPS_DIR/docker-compose.yml")

PYTHON_BIN="$SCRIPT_DIR/.venv/bin/python"
[ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3)"

NGINX_PORT=8082
MEDIA_PORT="${MEDIA_FRONTEND_PORT:-8081}"

LRU_SIZES=(64 128 256 512 1024)
REPEATS=1

# Strip any user-supplied --cache <n> / --repeats <n> so this script owns them
FORWARD_ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --cache)   shift 2 ;;
        --repeats) REPEATS="$2"; shift 2 ;;
        *)         FORWARD_ARGS+=("$1"); shift ;;
    esac
done

wait_for_stack() {
    for i in $(seq 1 60); do
        if curl -sf "http://localhost:$NGINX_PORT/" > /dev/null 2>&1; then break; fi
        sleep 5
        [[ $i -lt 60 ]] || { echo "Error: nginx-thrift not ready" >&2; exit 1; }
    done
    for i in $(seq 1 60); do
        code=$(curl -s -o /dev/null -w "%{http_code}" "http://localhost:$MEDIA_PORT/" 2>/dev/null || echo "000")
        if [[ "$code" != "000" ]]; then break; fi
        sleep 5
        [[ $i -lt 60 ]] || echo "[sweep] warning: media-frontend not ready — continuing"
    done
}

restart_stack() {
    echo "[sweep] restarting the DSB stack (data kept, processes fresh)"
    "${COMPOSE[@]}" stop
    "${COMPOSE[@]}" start
    wait_for_stack
}

teardown() {
    echo ""
    echo "[sweep] tearing down the DSB stack"
    # -v drops this stack's volumes; a global `docker volume prune` would also
    # remove volumes belonging to anything else running on the machine.
    "${COMPOSE[@]}" down -v --remove-orphans 2>/dev/null || true
}
trap teardown EXIT INT TERM

# ── Bring the stack up and seed it, once ──────────────────────────────────────
bash "$DEPS_DIR/setup.sh"

echo "[sweep] starting DeathStarBench stack..."
"${COMPOSE[@]}" up -d
wait_for_stack

echo "[sweep] seeding the social graph (once for the whole sweep)..."
sleep 15  # wait a bit for MongoDB to be ready
(
    cd "$DSB_DIR/socialNetwork"
    "$PYTHON_BIN" "$SCRIPT_DIR/init_social_graph.py" \
        --ip localhost --port "$NGINX_PORT" \
        --media-url "http://localhost:${MEDIA_PORT}" \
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
)

# ── Sweep ─────────────────────────────────────────────────────────────────────
COMMON_ARGS=(--dur 600 --rate 16 --no-seed --no-docker)

for r in $(seq 1 "$REPEATS"); do
    echo ""
    echo "################################################"
    echo "  [sweep] repeat $r/$REPEATS"
    echo "################################################"
    for cache in "${LRU_SIZES[@]}"; do
        echo ""
        echo "══════════════════════════════════════════════"
        echo "  [sweep] affinity  --cache $cache  (repeat $r/$REPEATS)"
        echo "══════════════════════════════════════════════"
        restart_stack
        bash "$SCRIPT_DIR/run_experiment.sh" --cache "$cache" "${COMMON_ARGS[@]}" "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"

        echo ""
        echo "══════════════════════════════════════════════"
        echo "  [sweep] no-cache  --cache $cache  (repeat $r/$REPEATS)"
        echo "══════════════════════════════════════════════"
        restart_stack
        bash "$SCRIPT_DIR/run_experiment_no_cache.sh" --cache "$cache" "${COMMON_ARGS[@]}" "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    done
done

echo ""
echo "[sweep] all $((REPEATS * 10)) runs complete."
