#!/usr/bin/env bash
# Clean and re-instantiate the FaaSKeeper deployment, then verify it is usable.
#
# Called ONCE at the start of an experiment session, not per arm: every arm targets the
# same deployed functions and differs only in the MAGNET_PULL_ENABLED value that
# run_experiment.sh sets per run.
#
# Usage:
#   ./scripts/reset_deployment.sh [options]
#
# Options:
#   --no-clean          redeploy over the existing stack instead of removing it first
#   --deployment-name   <name>  FaaSKeeper deployment/stage    (default: dev)
#   --region            <name>  AWS region                     (default: us-east-1)
#   --config            <path>  FK input config                (default: config/user_config.json)
#
# Prerequisites: AWS credentials, node/serverless, and the FK python venv
# (deps/faaskeeper/python-venv, created by that repo's install.py).

set -euo pipefail

CLEAN=1
DEPLOYMENT_NAME="dev"
REGION="us-east-1"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
FK_DIR="$EXP_DIR/deps/faaskeeper"
CONFIG_IN="$EXP_DIR/config/user_config.json"
CONFIG_OUT="$EXP_DIR/config/user_config_final.json"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-clean)         CLEAN=0;              shift ;;
        --deployment-name)  DEPLOYMENT_NAME="$2"; shift 2 ;;
        --region)           REGION="$2";          shift 2 ;;
        --config)           CONFIG_IN="$2";       shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

FK_PYTHON="$FK_DIR/python-venv/bin/python"
if [[ ! -x "$FK_PYTHON" ]]; then
    echo "Error: FK venv not found at $FK_PYTHON — run deps/faaskeeper/install.py first." >&2
    exit 1
fi
# fk.py shells out to `sls`, which the FK venv's nodeenv installs here. Without this the
# script only works from a shell that already activated that venv.
export PATH="$FK_DIR/python-venv/bin:$PATH"

# The Lambdas are deployed with the Magnet knobs at safe defaults; run_experiment.sh
# rewrites them per run. MAGNET_ADDRESS is empty here on purpose — the scheduler's address
# is not known until the EC2 host is up.
export FK_MAGNET_ADDRESS="${FK_MAGNET_ADDRESS:-}"
export FK_MAGNET_PULL_ENABLED="${FK_MAGNET_PULL_ENABLED:-false}"
export FK_MAGNET_MAX_IN_FLIGHT="${FK_MAGNET_MAX_IN_FLIGHT:-1}"

# ── 0a. Wait for CloudFormation to settle ─────────────────────────────────────
# A stack in any *_IN_PROGRESS state rejects both remove and deploy, and
# UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS in particular can outlast several runs. It
# clears on its own, so wait rather than fail: it has already cost one whole sweep.
wait_for_stack() {
    local stack="faaskeeper-${DEPLOYMENT_NAME}" status i
    for ((i = 1; i <= 60; i++)); do
        status="$(aws cloudformation describe-stacks --region "$REGION" \
            --stack-name "$stack" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)"
        [[ -z "$status" || "$status" == "None" ]] && return 0
        [[ "$status" != *_IN_PROGRESS ]] && {
            [[ $i -eq 1 ]] || echo "[reset] stack settled at $status"
            return 0
        }
        [[ $i -eq 1 ]] && echo "[reset] stack is $status — waiting for it to settle"
        sleep 10
    done
    echo "Error: $stack stuck in $status after 10 minutes" >&2
    return 1
}
wait_for_stack || exit 1

# ── 0. Stop the functions before tearing the stack down ───────────────────────
# A function invoked while CloudFormation is deleting the stack recreates its log group
# right after CFN removed it. The orphan then fails the next deploy with
# AWS::EarlyValidation::ResourceExistenceCheck, which never names the offending resource.
# Zero reserved concurrency stops the invocation instead of cleaning up after it, so no
# log stream is created at all. No need to restore it: these functions are about to go.
if [[ "$CLEAN" -eq 1 ]]; then
    for fn in writer distributor; do
        aws lambda put-function-concurrency --region "$REGION" \
            --function-name "faaskeeper-${DEPLOYMENT_NAME}-${fn}" \
            --reserved-concurrent-executions 0 >/dev/null 2>&1 \
            && echo "[reset] $fn throttled to 0 for the teardown" || true
    done
fi

# ── 1. Deploy ─────────────────────────────────────────────────────────────────
echo "[reset] deploying FaaSKeeper '$DEPLOYMENT_NAME' in $REGION (clean=$CLEAN)"
cd "$FK_DIR"
if [[ "$CLEAN" -eq 1 ]]; then
    "$FK_PYTHON" ./fk.py deploy service "$CONFIG_OUT" \
        --provider aws --clean --config "$CONFIG_IN"
else
    "$FK_PYTHON" ./fk.py deploy service "$CONFIG_OUT" \
        --provider aws --config "$CONFIG_IN"
fi

# ── 2. Function URL invoke permission ─────────────────────────────────────────
# Since Oct 2025 a function URL needs lambda:InvokeFunction too, not just
# lambda:InvokeFunctionUrl; Serverless 3.40 only emits the latter, so the URL 403s.
for fn in writer distributor; do
    aws lambda add-permission --region "$REGION" \
        --function-name "faaskeeper-${DEPLOYMENT_NAME}-${fn}" \
        --statement-id UrlPolicyInvokeFunction \
        --action lambda:InvokeFunction \
        --principal '*' --invoked-via-function-url >/dev/null 2>&1 \
        && echo "[reset] $fn: function URL invoke permission added" \
        || echo "[reset] $fn: function URL invoke permission already present"
done

# ── 3. Purge the queues ───────────────────────────────────────────────────────
# A clean deploy recreates them empty, so this only matters for --no-clean. Purge has a
# 60s per-queue cooldown, so treat failure as non-fatal.
for queue in "faaskeeper-${DEPLOYMENT_NAME}-distributor-sqs.fifo" \
             "faaskeeper-${DEPLOYMENT_NAME}-client-sqs"; do
    url="$(aws sqs get-queue-url --queue-name "$queue" --region "$REGION" \
            --query QueueUrl --output text 2>/dev/null || true)"
    if [[ -n "$url" && "$url" != "None" ]]; then
        echo "[reset] purging $queue"
        aws sqs purge-queue --queue-url "$url" --region "$REGION" 2>/dev/null \
            || echo "[reset] warning: purge of $queue refused (cooldown), continuing"
    fi
done

# ── 4. Verify the root node exists ────────────────────────────────────────────
# fk.py's aws_init seeds '/'. Without it every create_node fails on the parent lookup, so
# fail loudly here rather than halfway through a run.
echo "[reset] verifying root node"
root="$(aws dynamodb get-item \
    --table-name "faaskeeper-${DEPLOYMENT_NAME}-state" \
    --key '{"path":{"S":"/"}}' \
    --region "$REGION" --query 'Item.path.S' --output text 2>/dev/null || true)"
if [[ "$root" != "/" ]]; then
    echo "Error: root node '/' missing from faaskeeper-${DEPLOYMENT_NAME}-state." >&2
    exit 1
fi

echo "[reset] done — stack deployed, queues drained, root seeded"
echo "[reset] resolved config written to $CONFIG_OUT"
