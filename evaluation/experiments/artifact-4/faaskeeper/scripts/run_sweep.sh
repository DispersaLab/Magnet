#!/usr/bin/env bash
# Sweep both functions and both pull modes over a rate ladder.
#
# The deployment is reset ONCE, up front: every arm targets the same deployed functions and
# differs only in the per-run MAGNET_PULL_ENABLED value, so re-deploying between arms would
# cost minutes and change nothing. Rates go low to high so saturation shows up as a knee
# rather than as a wall of failures at the first data point.
#
# Usage:
#   ./scripts/run_sweep.sh --ec2-host <ip> --ec2-key <pem> [options]
#
# Options:
#   --rates          "<list>"  aggregate offered rates      (default: "0.5 1 2 4 8")
#   --sessions       "<list>"  distinct sessions/nodes      (default: "1 2 4 8")
#                              also used as MAGNET_MAX_IN_FLIGHT: the writer runs one
#                              request per session at a time, so a larger value is unreachable
#   --functions      "<list>"  functions to sweep           (default: "writer distributor")
#   --pull-modes     "<list>"  pull settings                (default: "false true")
#   --duration       <sec>     per-run measurement window   (default: 60)
#   --payload-size   <bytes>   node payload                 (default: 65536)
#   --repeats        <n>       repeat the whole sweep       (default: 1)
#   --push-batch-size <n>      Magnet push_batch_size       (default: 10)
#   --profile        constant|sine          load profile    (default: constant)
#   --arrivals       deterministic|poisson  arrival model   (default: deterministic)
#   --rate-mean, --amplitude, --period, --cycles            sine profile only
#   --skip-reset               do not reset the deployment at all
#   --fill           <dir>     only run cells with fewer than --repeats results, counting what
#                              is already in <dir> and in logs/. Use it to resume a sweep an
#                              SSH drop or a transient AWS error cut short, without redoing
#                              the runs that landed.
#
# Any other option is forwarded verbatim to run_experiment.sh.
#
# Sessions pick the regime: a session sends every `sessions/rate` seconds, so two of its requests
# overlap only when that is shorter than the service time. Many sessions measure throughput and
# latency and leave the FIFO verdict vacuous; ordering needs its own sweep at 1-4 sessions.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

RATES="50" # "50 55 60 65 70 75 80 85" for writer "1 4 8 12 16 18" for distributor
SESSIONS_LIST="64"
FUNCTIONS="writer"
PULL_MODES="false true"
DURATION=60
PAYLOAD_SIZE=65536
REPEATS=1
PUSH_BATCH_SIZES="10"
PROFILE="constant"
ARRIVALS="deterministic"
# Sine only: ignored unless PROFILE=sine, where they replace RATES and DURATION. The window
# is CYCLES * PERIOD, and lambda(t) = RATE_MEAN * (1 - AMPLITUDE * cos(2*pi*t/PERIOD)).
RATE_MEAN=50
AMPLITUDE=0.8
PERIOD=120
CYCLES=5
SKIP_RESET=0
FILL_DIR=""
MAX_CONSECUTIVE_FAILURES=3
CONSECUTIVE_FAILURES=0
FORWARD_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --rates)         RATES="$2";              shift 2 ;;
        --functions)     FUNCTIONS="$2";          shift 2 ;;
        --pull-modes)    PULL_MODES="$2";         shift 2 ;;
        --duration)      DURATION="$2";           shift 2 ;;
        --payload-size)  PAYLOAD_SIZE="$2";       shift 2 ;;
        --sessions)      SESSIONS_LIST="$2";      shift 2 ;;
        --repeats)       REPEATS="$2";            shift 2 ;;
        --push-batch-size) PUSH_BATCH_SIZES="$2"; shift 2 ;;
        --profile)       PROFILE="$2";            shift 2 ;;
        --arrivals)      ARRIVALS="$2";           shift 2 ;;
        --rate-mean)     RATE_MEAN="$2";          shift 2 ;;
        --amplitude)     AMPLITUDE="$2";          shift 2 ;;
        --period)        PERIOD="$2";             shift 2 ;;
        --cycles)        CYCLES="$2";             shift 2 ;;
        --skip-reset)    SKIP_RESET=1;            shift ;;
        --fill)          FILL_DIR="$2";           shift 2 ;;
        *)               FORWARD_ARGS+=("$1");    shift ;;
    esac
done

LOGS_DIR="$EXP_DIR/logs"

# A run directory is named ${variant}-r${rate}-b${batch}-s${sessions}-p${payload}-${timestamp}.
# The tally below matches on rate and payload only, so it still cannot tell two session or batch
# settings apart; the single-value guard keeps that from silently undercounting.
if [[ -n "$FILL_DIR" ]]; then
    [[ -d "$FILL_DIR" ]] || { echo "Error: --fill $FILL_DIR is not a directory" >&2; exit 1; }
    [[ $(wc -w <<< "$SESSIONS_LIST") -eq 1 ]] \
        || { echo "Error: --fill needs a single --sessions value" >&2; exit 1; }
fi

# Completed runs already on disk for one cell. A run counts only with a summary.json, so the
# directories an aborted run leaves behind do not mask a missing measurement.
existing_runs() {
    local variant="$1" rate="$2" dir real f n=0 seen=""
    [[ -n "$FILL_DIR" ]] || { echo 0; return; }
    for dir in "$LOGS_DIR" "$FILL_DIR"; do
        [[ -d "$dir" ]] || continue
        # --fill may well point at logs/ itself; resolve before deduplicating, or the same
        # directory gets counted twice and the sweep skips work it never did.
        real="$(cd "$dir" && pwd -P)"
        [[ " $seen " == *" $real "* ]] && continue
        seen="$seen $real"
        # The unquoted star also matches the empty string, so run directories named before
        # batch and session count entered the name are still counted.
        for f in "$real/${variant}-r${rate}-"*"p${PAYLOAD_SIZE}-"*/summary.json; do
            [[ -f "$f" ]] && n=$((n + 1))
        done
    done
    echo "$n"
}

# ── Reset once, up front ──────────────────────────────────────────────────────
if [[ "$SKIP_RESET" -eq 0 ]]; then
    echo "################################################"
    echo "  [sweep] resetting the deployment (once)"
    echo "################################################"
    bash "$SCRIPT_DIR/reset_deployment.sh"
fi

# The plugin is built by the first run; later runs reuse the artifact.
BUILD_FLAG=()

run_one() {
    local function="$1" pull="$2" rate="$3" sessions="$4"
    local label; [[ "$pull" == "true" ]] && label="pullpush" || label="pushonly"

    if [[ -n "$FILL_DIR" ]]; then
        local have; have="$(existing_runs "${function}-${label}" "$rate")"
        if [[ "$have" -ge "$REPEATS" ]]; then
            echo "[sweep] skip $function pull=$pull rate=$rate — $have/$REPEATS already collected"
            return
        fi
    fi

    echo ""
    echo "══════════════════════════════════════════════════════════════"
    echo "  [sweep] $function pull=$pull rate=$rate sessions=$sessions"
    echo "══════════════════════════════════════════════════════════════"
    # A failing arm must not abort the sweep: the runs already collected are still
    # worth keeping, and run_experiment.sh records why it failed in its run directory.
    if ! bash "$SCRIPT_DIR/run_experiment.sh" \
        --function "$function" \
        --pull "$pull" \
        --rate "$rate" \
        --duration "$DURATION" \
        --payload-size "$PAYLOAD_SIZE" \
        --sessions "$sessions" \
        --max-in-flight "$sessions" \
        --push-batch-size "$PUSH_BATCH_SIZES" \
        --profile "$PROFILE" \
        --arrivals "$ARRIVALS" \
        --rate-mean "$RATE_MEAN" \
        --amplitude "$AMPLITUDE" \
        --period "$PERIOD" \
        --cycles "$CYCLES" \
        "${BUILD_FLAG[@]+"${BUILD_FLAG[@]}"}" \
        "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    then
        CONSECUTIVE_FAILURES=$((CONSECUTIVE_FAILURES + 1))
        echo "[sweep] WARNING: $function pull=$pull rate=$rate sessions=$sessions failed" \
             "($CONSECUTIVE_FAILURES consecutive)"
        # One bad cell is worth skipping; a run of them means the deployment or the host is
        # broken and every remaining cell will fail the same way. Stop while the campaign
        # can still be resumed with --fill instead of burning hours producing nothing.
        if [[ "$CONSECUTIVE_FAILURES" -ge "$MAX_CONSECUTIVE_FAILURES" ]]; then
            echo "[sweep] ABORT: $CONSECUTIVE_FAILURES runs failed in a row." >&2
            echo "[sweep] Fix the cause, then resume with --fill $LOGS_DIR" >&2
            exit 1
        fi
    else
        CONSECUTIVE_FAILURES=0
    fi
    BUILD_FLAG=(--skip-build)
}

for r in $(seq 1 "$REPEATS"); do
    echo ""
    echo "################################################"
    echo "  [sweep] repeat $r/$REPEATS"
    echo "################################################"
    for function in $FUNCTIONS; do
        for rate in $RATES; do
            # Sessions is a workload parameter, so both arms get the same points. It doubles
            # as the writer's concurrency; the distributor stays sequential and ignores
            # MAGNET_MAX_IN_FLIGHT either way.
            for sessions in $SESSIONS_LIST; do
                # Pull mode innermost: the two arms of a point are measured back to back, so
                # drift between them has no room to build up. It also flips
                # MAGNET_PULL_ENABLED every run, which retires the warm execution
                # environments — no run inherits a container from the one before it.
                for pull in $PULL_MODES; do
                    run_one "$function" "$pull" "$rate" "$sessions"
                done
            done
        done
    done
done

echo ""
echo "[sweep] complete. Aggregating."
"${EXP_DIR}/.venv/bin/python" "$SCRIPT_DIR/aggregate_results.py" 2>/dev/null \
  || python3 "$SCRIPT_DIR/aggregate_results.py"
