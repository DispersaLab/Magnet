#!/usr/bin/env bash
# Experiment 2: sinusoidal NHPP sweep. Push-only over (sessions, push batch timeout);
# HP&P once per (rate, sessions) as the pull baseline.
# Usage:
#   ./scripts/run_sweep_nhpp.sh --ec2-host <ip> --ec2-key <pem> [options]
#
# Options:
#   --rate-means           "<list>"  mean offered rates                  (default: "65 70 75")
#   --amplitude            <0..1>    relative sine amplitude             (default: 0.8)
#   --period               <sec>     seconds per sine cycle              (default: 60)
#   --cycles               <n>       sine cycles per run                 (default: 3)
#   --sessions             "<list>"  session counts, also max-in-flight  (default: "32 64 128")
#   --push-batch-timeouts  "<list>"  push batch timeouts, push-only only (default: "10 100 1000")
#   --push-batch-size      <n>       batch size for push-only            (default: 64)
#   --pullpush-batch       <n>       fixed batch size for HP&P           (default: 64)
#   --payload-size         <bytes>   node payload                        (default: 65536)
#   --repeats              <n>       repeats of the whole sweep          (default: 1)
#   --logs-dir             <dir>     where runs land                     (default: logs_sweep_nhpp)
#   --skip-reset                     do not reset the deployment at all
#
# Any other option is forwarded verbatim to run_experiment.sh.
#
# The timeout gates the push executor's batch assembly only, and HP&P drains the queue one
# request at a time via /api/pull, so HP&P runs once per cell at the baseline timeout.
# Deployment reset happens once, up front; SQS queues are purged between runs.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

RATE_MEANS="65 70 75"
AMPLITUDE="0.8"
PERIOD=60
CYCLES=3
SESSIONS="32 64 128"
PUSH_BATCH_TIMEOUTS="10 100 1000"
PUSH_BATCH_SIZE=64
PULLPUSH_BATCH=64
PAYLOAD_SIZE=65536
REPEATS=1
LOGS_DIR="logs_sweep_nhpp"
FUNCTION="writer"
REGION="us-east-1"
DEPLOYMENT_NAME="dev"
SKIP_RESET=0
MAX_CONSECUTIVE_FAILURES=3
CONSECUTIVE_FAILURES=0
FORWARD_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --rate-means)          RATE_MEANS="$2";          shift 2 ;;
        --amplitude)           AMPLITUDE="$2";           shift 2 ;;
        --period)              PERIOD="$2";              shift 2 ;;
        --cycles)              CYCLES="$2";              shift 2 ;;
        --sessions)            SESSIONS="$2";            shift 2 ;;
        --push-batch-timeouts) PUSH_BATCH_TIMEOUTS="$2"; shift 2 ;;
        --push-batch-size)     PUSH_BATCH_SIZE="$2";     shift 2 ;;
        --pullpush-batch)      PULLPUSH_BATCH="$2";      shift 2 ;;
        --payload-size)        PAYLOAD_SIZE="$2";        shift 2 ;;
        --repeats)             REPEATS="$2";             shift 2 ;;
        --logs-dir)            LOGS_DIR="$2";            shift 2 ;;
        --function)            FUNCTION="$2";            shift 2 ;;
        # Needed here to address the queues, and still forwarded so the runs agree.
        --region)            REGION="$2";          FORWARD_ARGS+=(--region "$2");          shift 2 ;;
        --deployment-name)   DEPLOYMENT_NAME="$2"; FORWARD_ARGS+=(--deployment-name "$2"); shift 2 ;;
        --skip-reset)        SKIP_RESET=1;          shift ;;
        *)                   FORWARD_ARGS+=("$1");  shift ;;
    esac
done

MAX_BATCH=$(( 6000000 / (PAYLOAD_SIZE * 4 / 3 + 260) ))
for batch in $PUSH_BATCH_SIZE $PULLPUSH_BATCH; do
    [[ "$batch" -le "$MAX_BATCH" ]] || {
        echo "Error: batch $batch exceeds the $MAX_BATCH the ${PAYLOAD_SIZE}-byte payload allows" >&2
        echo "       (Lambda Function URL caps the request payload at 6 MB)" >&2
        exit 1
    }
done

if [[ "$SKIP_RESET" -eq 0 ]]; then
    echo "################################################"
    echo "  [sweep] resetting the deployment (once)"
    echo "################################################"
    bash "$SCRIPT_DIR/reset_deployment.sh" \
        --deployment-name "$DEPLOYMENT_NAME" --region "$REGION"
fi

# PurgeQueue is rejected if called twice inside 60 s on one queue, so a failure here is noise.
purge_queues() {
    local url
    for url in $(aws sqs list-queues --region "$REGION" \
                     --queue-name-prefix "faaskeeper-${DEPLOYMENT_NAME}" \
                     --query 'QueueUrls[]' --output text 2>/dev/null); do
        aws sqs purge-queue --region "$REGION" --queue-url "$url" >/dev/null 2>&1 \
            || echo "[sweep] purge skipped for ${url##*/}"
    done
}

BUILD_FLAG=()

run_one() {
    local pull="$1" rate_mean="$2" sessions="$3" batch="$4" timeout="$5"
    local label; [[ "$pull" == "true" ]] && label="pullpush" || label="pushonly"

    echo ""
    echo "══════════════════════════════════════════════════════════════"
    echo "  [sweep] $label rate_mean=$rate_mean sessions=$sessions batch=$batch" \
         "timeout=${timeout}ms beta=$AMPLITUDE period=${PERIOD}s cycles=$CYCLES"
    echo "══════════════════════════════════════════════════════════════"
    if ! bash "$SCRIPT_DIR/run_experiment.sh" \
        --function "$FUNCTION" \
        --pull "$pull" \
        --profile sine \
        --arrivals poisson \
        --rate-mean "$rate_mean" \
        --amplitude "$AMPLITUDE" \
        --period "$PERIOD" \
        --cycles "$CYCLES" \
        --payload-size "$PAYLOAD_SIZE" \
        --sessions "$sessions" \
        --max-in-flight "$sessions" \
        --push-batch-size "$batch" \
        --push-batch-timeout "$timeout" \
        --logs-dir "$LOGS_DIR" \
        --skip-reset \
        "${BUILD_FLAG[@]+"${BUILD_FLAG[@]}"}" \
        "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    then
        CONSECUTIVE_FAILURES=$((CONSECUTIVE_FAILURES + 1))
        echo "[sweep] WARNING: $label rate_mean=$rate_mean sessions=$sessions" \
             "timeout=$timeout failed ($CONSECUTIVE_FAILURES consecutive)"
        if [[ "$CONSECUTIVE_FAILURES" -ge "$MAX_CONSECUTIVE_FAILURES" ]]; then
            echo "[sweep] ABORT: $CONSECUTIVE_FAILURES runs failed in a row." >&2
            exit 1
        fi
    else
        CONSECUTIVE_FAILURES=0
    fi
    BUILD_FLAG=(--skip-build)
    purge_queues
}

for r in $(seq 1 "$REPEATS"); do
    echo ""
    echo "################################################"
    echo "  [sweep] repeat $r/$REPEATS"
    echo "################################################"
    for rate_mean in $RATE_MEANS; do
        for sessions in $SESSIONS; do
            for timeout in $PUSH_BATCH_TIMEOUTS; do
                run_one false "$rate_mean" "$sessions" "$PUSH_BATCH_SIZE" "$timeout"
            done
            run_one true "$rate_mean" "$sessions" "$PULLPUSH_BATCH" 10
        done
    done
done

echo ""
echo "[sweep] complete. Aggregating."
"${EXP_DIR}/.venv/bin/python" "$SCRIPT_DIR/aggregate_results.py" --logs-dir "$LOGS_DIR" 2>/dev/null \
  || python3 "$SCRIPT_DIR/aggregate_results.py" --logs-dir "$LOGS_DIR"
