#!/usr/bin/env bash
# Run one arm of the FaaSKeeper x Magnet experiment.
#
# An arm is (function, pull mode). The deployed Lambda, the Magnet build and the scheduler
# config are identical across arms; the only thing that changes is MAGNET_PULL_ENABLED on
# the target function, so any difference in the numbers is attributable to pull scheduling.
#
# Usage:
#   ./scripts/run_experiment.sh --function writer --pull false --ec2-host <ip> --ec2-key <pem> [options]
#
# Options:
#   --function      <writer|distributor>  which function to measure      (required)
#   --pull          <true|false>          MAGNET_PULL_ENABLED for this run (required)
#   --ec2-host      <host>                EC2 instance running Magnet    (required)
#   --ec2-key       <path>                SSH private key                (required)
#   --rate          <req/s>               offered rate, total            (default: 1)
#   --profile       constant|sine         load profile                   (default: constant)
#   --arrivals      deterministic|poisson inter-arrival model            (default: deterministic)
#   --rate-mean     <req/s>               mean rate, sine only
#   --amplitude     <0..1>                relative amplitude, sine only
#   --period        <sec>                 seconds per cycle, sine only
#   --cycles        <n>                   cycles to run, sine only (sets the window)
#   --duration      <sec>                 measurement window             (default: 30)
#   --payload-size  <bytes>               node payload                   (default: 65536)
#   --sessions      <n>                   distinct sessions/nodes        (default: 4)
#                                         one open-loop worker each: a session sends every
#                                         sessions/rate seconds
#   --max-in-flight <n>                   MAGNET_MAX_IN_FLIGHT (writer overlap) (default: 1)
#   --memory-size   <MB>                  Lambda memory, and with it its vCPU share
#                                         (default: leave the deployed value alone)
#   --instances     <n>                   Magnet backends; recorded for labeling (default: 1)
#   --push-batch-size <n>                 Magnet push_batch_size         (default: 10)
#   --push-batch-timeout <ms>             Magnet push_batch_timeout_ms   (default: 10)
#   --logs-dir      <dir>                 where the run directory lands  (default: logs)
#   --magnet-port   <n>                   scheduler port                 (default: 8085)
#   --deployment-name <name>              FaaSKeeper stage               (default: dev)
#   --region        <name>                AWS region                     (default: us-east-1)
#   --skip-reset                          do not redeploy the FK stack
#   --skip-build                          do not rebuild the wasm plugin
#   --ec2-user      <name>                SSH user                       (default: ubuntu)
#   --loadgen-host  <host>                drive the load from this host instead of locally;
#                                         prepared by run_remote_loadgen.sh
#   --loadgen-key   <path>                SSH key for it (default: --ec2-key)
#   --loadgen-user  <name>                SSH user for it (default: ubuntu)
#
# Prerequisites: AWS CLI v2 with credentials, ssh/scp/rsync, cargo with wasm32-wasip2,
# the FK python venv, and an EC2 host prepared by scripts/provision_ec2.sh.

set -euo pipefail

FUNCTION=""
PULL=""
EC2_HOST=""
EC2_KEY=""
EC2_USER="ubuntu"
RATE=1
PROFILE="constant"
ARRIVALS="deterministic"
RATE_MEAN=""
AMPLITUDE=""
PERIOD=""
CYCLES=""
DURATION=30
PAYLOAD_SIZE=65536
SESSIONS=4
MAX_IN_FLIGHT=1
MEMORY_SIZE=""
INSTANCES=1
PUSH_BATCH_SIZE=10
PUSH_BATCH_TIMEOUT=10
LOGS_DIR=""
MAGNET_PORT=8085
DEPLOYMENT_NAME="dev"
REGION="us-east-1"
SKIP_RESET=0
SKIP_BUILD=0
LOADGEN_HOST=""
LOADGEN_KEY=""
LOADGEN_USER="ubuntu"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --function)         FUNCTION="$2";        shift 2 ;;
        --pull)             PULL="$2";            shift 2 ;;
        --ec2-host)         EC2_HOST="$2";        shift 2 ;;
        --ec2-key)          EC2_KEY="$2";         shift 2 ;;
        --ec2-user)         EC2_USER="$2";        shift 2 ;;
        --rate)             RATE="$2";            shift 2 ;;
        --profile)          PROFILE="$2";         shift 2 ;;
        --arrivals)         ARRIVALS="$2";        shift 2 ;;
        --rate-mean)        RATE_MEAN="$2";       shift 2 ;;
        --amplitude)        AMPLITUDE="$2";       shift 2 ;;
        --period)           PERIOD="$2";          shift 2 ;;
        --cycles)           CYCLES="$2";          shift 2 ;;
        --duration)         DURATION="$2";        shift 2 ;;
        --payload-size)     PAYLOAD_SIZE="$2";    shift 2 ;;
        --sessions)         SESSIONS="$2";        shift 2 ;;
        --max-in-flight)    MAX_IN_FLIGHT="$2";   shift 2 ;;
        --memory-size)      MEMORY_SIZE="$2";     shift 2 ;;
        --instances)        INSTANCES="$2";       shift 2 ;;
        --push-batch-size)  PUSH_BATCH_SIZE="$2"; shift 2 ;;
        --push-batch-timeout) PUSH_BATCH_TIMEOUT="$2"; shift 2 ;;
        --logs-dir)         LOGS_DIR="$2";        shift 2 ;;
        --magnet-port)      MAGNET_PORT="$2";     shift 2 ;;
        --deployment-name)  DEPLOYMENT_NAME="$2"; shift 2 ;;
        --region)           REGION="$2";          shift 2 ;;
        --loadgen-host)     LOADGEN_HOST="$2";    shift 2 ;;
        --loadgen-key)      LOADGEN_KEY="$2";     shift 2 ;;
        --loadgen-user)     LOADGEN_USER="$2";    shift 2 ;;
        --skip-reset)       SKIP_RESET=1;         shift ;;
        --skip-build)       SKIP_BUILD=1;         shift ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

[[ "$FUNCTION" == "writer" || "$FUNCTION" == "distributor" ]] \
    || { echo "Error: --function must be writer or distributor" >&2; exit 1; }
[[ "$PULL" == "true" || "$PULL" == "false" ]] \
    || { echo "Error: --pull must be true or false" >&2; exit 1; }
[[ -n "$EC2_HOST" ]] || { echo "Error: --ec2-host is required" >&2; exit 1; }
[[ -r "$EC2_KEY"  ]] || { echo "Error: --ec2-key is required and must be readable" >&2; exit 1; }

if [[ "$PULL" == "true" ]]; then PULL_LABEL="pullpush"; else PULL_LABEL="pushonly"; fi
VARIANT="${FUNCTION}-${PULL_LABEL}"

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MAGNET_ROOT="$(cd "$EXP_DIR/../../../../magnet" && pwd)"
FK_DIR="$EXP_DIR/deps/faaskeeper"
WASM_BIN="$EXP_DIR/affinity/target/wasm32-wasip2/release/session_fifo.wasm"
CONFIG_TMPL="$EXP_DIR/config/magnet-${FUNCTION}.yaml.tmpl"
LOADGEN_DIR="$EXP_DIR/load-generator"
LOADGEN_BIN="$LOADGEN_DIR/target/release/load-generator"

# Only the CloudWatch check is still Python.
PYTHON_BIN="$EXP_DIR/.venv/bin/python"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="$FK_DIR/python-venv/bin/python"
[[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="$(command -v python3)"

TS="$(date +%Y%m%d-%H%M%S)"
NAME_RATE="$RATE"
[[ "$PROFILE" == "sine" ]] && NAME_RATE="$RATE_MEAN"
# Relative --logs-dir resolves under the experiment root, so callers can pass a bare name.
[[ -n "$LOGS_DIR" ]] || LOGS_DIR="$EXP_DIR/logs"
[[ "$LOGS_DIR" == /* ]] || LOGS_DIR="$EXP_DIR/$LOGS_DIR"
RUN_DIR="$LOGS_DIR/${VARIANT}-r${NAME_RATE}-b${PUSH_BATCH_SIZE}-t${PUSH_BATCH_TIMEOUT}-s${SESSIONS}-p${PAYLOAD_SIZE}-${TS}"
mkdir -p "$RUN_DIR"

FN_NAME="faaskeeper-${DEPLOYMENT_NAME}-${FUNCTION}"
MAGNET_ADDRESS="http://${EC2_HOST}:${MAGNET_PORT}"
REMOTE_WASM="/home/${EC2_USER}/session_fifo.wasm"
REMOTE_CONFIG="/home/${EC2_USER}/magnet-${FUNCTION}.yaml"
REMOTE_LOG="/home/${EC2_USER}/magnet-${VARIANT}.log"
SSH_OPTS=(-i "$EC2_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null
          -o LogLevel=ERROR -o ConnectTimeout=15)

source "$SCRIPT_DIR/lib_ssh.sh"

cleanup() {
    set +e
    echo ""
    echo "[cleanup] stopping Magnet on $EC2_HOST"
    ssh "${SSH_OPTS[@]}" "${EC2_USER}@${EC2_HOST}" "pkill -x magnet-bin" 2>/dev/null
    # The scheduler log is the only record of what Magnet did; keep it with the run.
    scp "${SSH_OPTS[@]}" "${EC2_USER}@${EC2_HOST}:${REMOTE_LOG}" \
        "$RUN_DIR/scheduler.log" 2>/dev/null
}
trap cleanup EXIT INT TERM

echo "══════════════════════════════════════════════════════════════"
echo "  $VARIANT — rate=$RATE dur=${DURATION}s payload=${PAYLOAD_SIZE}B sessions=$SESSIONS"
echo "  max_in_flight=$MAX_IN_FLIGHT instances=$INSTANCES"
echo "  run dir: $RUN_DIR"
echo "══════════════════════════════════════════════════════════════"

# ── 1. Reset the deployment ───────────────────────────────────────────────────
if [[ "$SKIP_RESET" -eq 0 ]]; then
    echo "[1/7] resetting the FaaSKeeper deployment"
    bash "$SCRIPT_DIR/reset_deployment.sh" \
        --deployment-name "$DEPLOYMENT_NAME" --region "$REGION"
else
    echo "[1/7] skipping deployment reset"
fi

# ── 2. Build the affinity plugin and the load generator ───────────────────────
if [[ "$SKIP_BUILD" -eq 0 ]]; then
    echo "[2/7] building the session-fifo plugin and the load generator"
    ( cd "$EXP_DIR/affinity" && rustup target add wasm32-wasip2 2>/dev/null || true
      cargo build --release | tail -3 )
    ( cd "$LOADGEN_DIR" && cargo build --release | tail -3 )
else
    echo "[2/7] skipping plugin and load generator build"
fi
[[ -f "$WASM_BIN" ]]    || { echo "Error: $WASM_BIN not found" >&2; exit 1; }
[[ -x "$LOADGEN_BIN" ]] || { echo "Error: $LOADGEN_BIN not found" >&2; exit 1; }

# ── 3. Resolve the Function URL ───────────────────────────────────────────────
echo "[3/7] resolving the Function URL for $FN_NAME"
FN_URL="$(aws lambda get-function-url-config --function-name "$FN_NAME" \
    --region "$REGION" --query FunctionUrl --output text)"
[[ -n "$FN_URL" && "$FN_URL" != "None" ]] \
    || { echo "Error: no Function URL on $FN_NAME — was aws.yml deployed?" >&2; exit 1; }
# Magnet builds "{addr}{push_endpoint}"; a trailing slash would produce a doubled one.
FN_URL="${FN_URL%/}"
echo "      $FN_URL"

# ── 4. Point the Lambda at Magnet and set the pull gate ───────────────────────
# update-function-configuration REPLACES the whole environment map, so the current set has
# to be read back and merged — a partial update would wipe DEPLOYMENT_NAME and friends.
echo "[4/7] configuring $FN_NAME (pull=$PULL, max_in_flight=$MAX_IN_FLIGHT${MEMORY_SIZE:+, memory=${MEMORY_SIZE}MB})"
aws lambda get-function-configuration --function-name "$FN_NAME" --region "$REGION" \
    --query 'Environment.Variables' --output json > "$RUN_DIR/lambda-env-before.json"

"$PYTHON_BIN" - "$RUN_DIR/lambda-env-before.json" "$RUN_DIR/lambda-env.json" \
    "$MAGNET_ADDRESS" "$PULL" "$MAX_IN_FLIGHT" <<'PY'
import json, sys
src, dst, address, pull, max_in_flight = sys.argv[1:6]
with open(src) as f:
    env = json.load(f) or {}
env.update({
    "MAGNET_ADDRESS": address,
    "MAGNET_PULL_ENABLED": pull,
    "MAGNET_MAX_IN_FLIGHT": max_in_flight,
})
with open(dst, "w") as f:
    json.dump({"Variables": env}, f, indent=2)
PY

aws lambda update-function-configuration --function-name "$FN_NAME" --region "$REGION" \
    --environment "file://$RUN_DIR/lambda-env.json" \
    ${MEMORY_SIZE:+--memory-size "$MEMORY_SIZE"} > /dev/null
aws lambda wait function-updated --function-name "$FN_NAME" --region "$REGION"

# Read the config back: the source-level pull gate says nothing about what was deployed.
DEPLOYED_PULL="$(aws lambda get-function-configuration --function-name "$FN_NAME" \
    --region "$REGION" --query 'Environment.Variables.MAGNET_PULL_ENABLED' --output text)"
if [[ "$DEPLOYED_PULL" != "$PULL" ]]; then
    echo "Error: deployed MAGNET_PULL_ENABLED is '$DEPLOYED_PULL', expected '$PULL'" >&2
    exit 1
fi
DEPLOYED_MEM="$(aws lambda get-function-configuration --function-name "$FN_NAME" \
    --region "$REGION" --query 'MemorySize' --output text)"
echo "      deployed MAGNET_PULL_ENABLED=$DEPLOYED_PULL memory=${DEPLOYED_MEM}MB"

# ── 5. Start Magnet on EC2 ────────────────────────────────────────────────────
echo "[5/7] starting Magnet on $EC2_HOST:$MAGNET_PORT"
CONFIG_RENDERED="$RUN_DIR/magnet-${FUNCTION}.yaml"
WASM_PATH="$REMOTE_WASM" \
MAGNET_PORT="$MAGNET_PORT" \
PUSH_BATCH_SIZE="$PUSH_BATCH_SIZE" \
PUSH_BATCH_TIMEOUT_MS="$PUSH_BATCH_TIMEOUT" \
WRITER_FN_URL="$FN_URL" \
DISTRIBUTOR_FN_URL="$FN_URL" \
    envsubst < "$CONFIG_TMPL" > "$CONFIG_RENDERED"

wait_for_ssh "$EC2_USER" "$EC2_HOST" "$REGION" 10 "${SSH_OPTS[@]}" || exit 1
ssh "${SSH_OPTS[@]}" "${EC2_USER}@${EC2_HOST}" "pkill -x magnet-bin || true; sleep 1"
scp "${SSH_OPTS[@]}" "$WASM_BIN"          "${EC2_USER}@${EC2_HOST}:${REMOTE_WASM}"
scp "${SSH_OPTS[@]}" "$CONFIG_RENDERED"   "${EC2_USER}@${EC2_HOST}:${REMOTE_CONFIG}"
ssh "${SSH_OPTS[@]}" "${EC2_USER}@${EC2_HOST}" \
    "nohup /home/${EC2_USER}/magnet/target/release/magnet-bin --config ${REMOTE_CONFIG} \
     > ${REMOTE_LOG} 2>&1 & echo started"

echo "      waiting for the scheduler to answer /health"
for i in $(seq 1 30); do
    if curl -sf "${MAGNET_ADDRESS}/health" > /dev/null 2>&1; then
        echo "      scheduler ready"
        break
    fi
    sleep 2
    if [[ $i -eq 30 ]]; then
        echo "Error: scheduler did not become ready; last 30 lines of its log:" >&2
        ssh "${SSH_OPTS[@]}" "${EC2_USER}@${EC2_HOST}" "tail -30 ${REMOTE_LOG}" >&2 || true
        exit 1
    fi
done

# ── 6. Run the load generator ─────────────────────────────────────────────────
# Ties the seeding to the measurement: it fixes the session ids, and with them the event ids
# pendingUpdates has to be primed with.
RUN_ID="run-$(date +%s)"
# Both subcommands must derive the same arrival schedule, so they take an identical plan.
PLAN_ARGS=(
    --run-id "$RUN_ID"
    --profile "$PROFILE"
    --arrivals "$ARRIVALS"
    --payload-size "$PAYLOAD_SIZE"
    --sessions "$SESSIONS"
)
if [[ "$PROFILE" == "sine" ]]; then
    PLAN_ARGS+=(--rate-mean "$RATE_MEAN" --amplitude "$AMPLITUDE" \
                --period "$PERIOD" --cycles "$CYCLES")
else
    PLAN_ARGS+=(--rate "$RATE" --duration "$DURATION")
fi

RUN_ARGS=(
    --function "$FUNCTION"
    --pull-label "$PULL_LABEL"
    --scheduler-url "$MAGNET_ADDRESS"
    "${PLAN_ARGS[@]}"
    --instances "$INSTANCES"
    --deployment-name "$DEPLOYMENT_NAME"
    --region "$REGION"
)

# No writer in front means nothing has committed the updates the distributor is about to apply,
# and it would reject every request with update_not_committed. Runs here so the credentials
# never reach the load-generator host.
if [[ "$FUNCTION" == "distributor" ]]; then
    echo "[6/7] seeding $SESSIONS node(s) for the distributor arm"
    "$LOADGEN_BIN" seed "${PLAN_ARGS[@]}" \
        --deployment-name "$DEPLOYMENT_NAME" --region "$REGION"
fi

echo "[6/7] running the load generator"
set +e
if [[ -n "$LOADGEN_HOST" ]]; then
    # Driving from inside the region keeps the client-to-scheduler hop out of the samples.
    LG_KEY="${LOADGEN_KEY:-$EC2_KEY}"
    LG_SSH=(-i "$LG_KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null
            -o LogLevel=ERROR -o ServerAliveInterval=30 -o ServerAliveCountMax=8)
    REMOTE_EXP="/home/${LOADGEN_USER}/exp"
    REMOTE_RUN_DIR="${REMOTE_EXP}/logs/$(basename "$RUN_DIR")"
    echo "      driving from ${LOADGEN_USER}@${LOADGEN_HOST}"

    REMOTE_CMD="./load-generator-bin run"
    for arg in "${RUN_ARGS[@]}"; do
        REMOTE_CMD="$REMOTE_CMD $(printf '%q' "$arg")"
    done
    REMOTE_CMD="$REMOTE_CMD --out-dir $(printf '%q' "$REMOTE_RUN_DIR")"

    ssh "${LG_SSH[@]}" "${LOADGEN_USER}@${LOADGEN_HOST}" \
        "cd $(printf '%q' "$REMOTE_EXP") && $REMOTE_CMD"
    DRIVER_RC=$?
    scp "${LG_SSH[@]}" "${LOADGEN_USER}@${LOADGEN_HOST}:${REMOTE_RUN_DIR}/*" "$RUN_DIR/" \
        >/dev/null 2>&1
else
    "$LOADGEN_BIN" run "${RUN_ARGS[@]}" --out-dir "$RUN_DIR"
    DRIVER_RC=$?
fi
set -e
[[ -f "$RUN_DIR/summary.json" ]] \
    || { echo "Error: the load generator produced no summary.json" >&2; exit 1; }
case "$DRIVER_RC" in
    0) ;;
    1) echo "      warning: the run contained failed requests" ;;
    2) echo "      warning: the run recorded FIFO violations" ;;
    *) echo "      warning: the load generator exited with rc=$DRIVER_RC" ;;
esac

# ── 7. Concurrency check ──────────────────────────────────────────────────────
# Latency, throughput and the FIFO verdict come from the generator; this is the one check that
# has to come from outside.
echo "[7/7] checking invocation concurrency"
set +e
# CloudWatch publishes on a delay; give it a moment before asking.
sleep 30
"$PYTHON_BIN" "$SCRIPT_DIR/collect.py" --summary "$RUN_DIR/summary.json" \
    --function-name "$FN_NAME" --deployment-name "$DEPLOYMENT_NAME" --region "$REGION"
COLLECT_RC=$?
set -e

echo ""
echo "[done] $VARIANT → $RUN_DIR"
echo "       load generator rc=$DRIVER_RC  collect rc=$COLLECT_RC"
if [[ $DRIVER_RC -ne 0 || $COLLECT_RC -ne 0 ]]; then
    echo "       one or more checks did not pass — inspect the run directory before" \
         "trusting these numbers"
fi
