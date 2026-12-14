#!/usr/bin/env bash
# Experiment 1: constant-rate saturation sweep, push-only across batch sizes vs HP&P.
# Usage:
#   ./scripts/run_sweep_constant.sh --ec2-host <ip> --ec2-key <pem> [options]
#
# Options:
#   --rates              "<list>"  offered rates                (default: "70 80 90 100 110 120 130 140")
#   --push-batch-sizes   "<list>"  batch sizes for push-only    (default: "16 32 64")
#   --pullpush-batch     <n>       fixed batch size for HP&P    (default: 64)
#   --sessions           <n>       sessions, also max-in-flight (default: 64)
#   --duration           <sec>     per-run measurement window   (default: 60)
#   --payload-size       <bytes>   node payload                 (default: 65536)
#   --repeats            <n>       repeats of the whole sweep   (default: 7)
#   --logs-dir           <dir>     where runs land              (default: logs_sweep_constant)
#   --skip-reset                   do not reset the deployment at all
#
# Any other option is forwarded verbatim to run_experiment.sh.
#
# The deployment is reset once, up front. Runs address freshly named nodes, and every run
# updates the Lambda configuration, which retires its execution environments — so nothing
# carries over between runs except the distributor's SQS backlog, and that gets purged instead
# of paying for a CloudFormation cycle per run.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

RATES="70 80 90 100 110 120 130 140"
PUSH_BATCH_SIZES="16 32 64"
PULLPUSH_BATCH=64
SESSIONS=64
DURATION=60
PAYLOAD_SIZE=65536
REPEATS=7
LOGS_DIR="logs_sweep_constant"
FUNCTION="writer"
REGION="us-east-1"
DEPLOYMENT_NAME="dev"
SKIP_RESET=0
MAX_CONSECUTIVE_FAILURES=3
CONSECUTIVE_FAILURES=0
FORWARD_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --rates)             RATES="$2";            shift 2 ;;
        --push-batch-sizes)  PUSH_BATCH_SIZES="$2"; shift 2 ;;
        --pullpush-batch)    PULLPUSH_BATCH="$2";   shift 2 ;;
        --sessions)          SESSIONS="$2";         shift 2 ;;
        --duration)          DURATION="$2";         shift 2 ;;
        --payload-size)      PAYLOAD_SIZE="$2";     shift 2 ;;
        --repeats)           REPEATS="$2";          shift 2 ;;
        --logs-dir)          LOGS_DIR="$2";         shift 2 ;;
        --function)          FUNCTION="$2";         shift 2 ;;
        # Needed here to address the queues, and still forwarded so the runs agree.
        --region)            REGION="$2";          FORWARD_ARGS+=(--region "$2");          shift 2 ;;
        --deployment-name)   DEPLOYMENT_NAME="$2"; FORWARD_ARGS+=(--deployment-name "$2"); shift 2 ;;
        --skip-reset)        SKIP_RESET=1;          shift ;;
        *)                   FORWARD_ARGS+=("$1");  shift ;;
    esac
done

MAX_BATCH=$(( 6000000 / (PAYLOAD_SIZE * 4 / 3 + 260) ))
for batch in $PUSH_BATCH_SIZES $PULLPUSH_BATCH; do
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

# Every run then skips the reset and drops the queues instead: a CloudFormation cycle per run
# would cost minutes and leave the stack mid-transition, while what actually has to go is the
# distributor backlog the previous run left behind, which would otherwise be billed for nothing.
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
    local pull="$1" rate="$2" batch="$3"
    local label; [[ "$pull" == "true" ]] && label="pullpush" || label="pushonly"

    echo ""
    echo "══════════════════════════════════════════════════════════════"
    echo "  [sweep] $label rate=$rate batch=$batch sessions=$SESSIONS"
    echo "══════════════════════════════════════════════════════════════"
    if ! bash "$SCRIPT_DIR/run_experiment.sh" \
        --function "$FUNCTION" \
        --pull "$pull" \
        --rate "$rate" \
        --duration "$DURATION" \
        --payload-size "$PAYLOAD_SIZE" \
        --sessions "$SESSIONS" \
        --max-in-flight "$SESSIONS" \
        --push-batch-size "$batch" \
        --profile constant \
        --arrivals deterministic \
        --logs-dir "$LOGS_DIR" \
        --skip-reset \
        "${BUILD_FLAG[@]+"${BUILD_FLAG[@]}"}" \
        "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
    then
        CONSECUTIVE_FAILURES=$((CONSECUTIVE_FAILURES + 1))
        echo "[sweep] WARNING: $label rate=$rate batch=$batch failed" \
             "($CONSECUTIVE_FAILURES consecutive)"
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
    for rate in $RATES; do
        # Batch innermost and both arms inside one rate, so the two policies are measured back
        # to back and drift between them has no room to build up. Every run also flips either
        # MAGNET_PULL_ENABLED or the batch size, which retires the warm execution environments.
        for batch in $PUSH_BATCH_SIZES; do
            run_one false "$rate" "$batch"
        done
        run_one true "$rate" "$PULLPUSH_BATCH"
    done
done

echo ""
echo "[sweep] complete. Aggregating."
"${EXP_DIR}/.venv/bin/python" "$SCRIPT_DIR/aggregate_results.py" --logs-dir "$LOGS_DIR" 2>/dev/null \
  || python3 "$SCRIPT_DIR/aggregate_results.py" --logs-dir "$LOGS_DIR"
