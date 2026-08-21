#!/usr/bin/env bash
# Sweep run_experiment and run_experiment_no_cache over LRU sizes 64/128/256/512.
# After each run a 'docker volume prune -f' is issued to reclaim storage.
#
# All other arguments (--rate, --dur, --threads, --no-seed, etc.) are forwarded
# to the sub-scripts. Do NOT pass --cache; it is managed by this sweep.
#
# The LOAD_GENERATOR_BACKEND env var is inherited by sub-scripts automatically:
#   LOAD_GENERATOR_BACKEND=load-generator ./run_sweep.sh --no-seed --no-docker
#
# Usage: ./run_sweep.sh [options]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LRU_SIZES=(64 128 256 512 1024)

# Strip any user-supplied --cache <n> so this script owns it
FORWARD_ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --cache) shift 2 ;;
        *)       FORWARD_ARGS+=("$1"); shift ;;
    esac
done

for cache in "${LRU_SIZES[@]}"; do
    echo ""
    echo "══════════════════════════════════════════════"
    echo "  [sweep] affinity  --cache $cache"
    echo "══════════════════════════════════════════════"
    bash "$SCRIPT_DIR/run_experiment.sh" --cache "$cache" --dur 600 --rate 16 "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    echo "[sweep] docker volume prune -f (post affinity, cache=$cache)"
    docker volume prune -f

    echo ""
    echo "══════════════════════════════════════════════"
    echo "  [sweep] no-cache  --cache $cache"
    echo "══════════════════════════════════════════════"
    bash "$SCRIPT_DIR/run_experiment_no_cache.sh" --cache "$cache" --dur 600 --rate 16 "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    echo "[sweep] docker volume prune -f (post no-cache, cache=$cache)"
    docker volume prune -f
done

echo ""
echo "[sweep] all 10 runs complete."
