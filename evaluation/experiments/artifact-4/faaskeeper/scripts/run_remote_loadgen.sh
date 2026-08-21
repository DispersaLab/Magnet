#!/usr/bin/env bash
# Run arms with the load generator on a throwaway EC2 instance instead of locally.
#
# Creates the instance, syncs the generator onto it, hands it to run_experiment.sh via
# --loadgen-host, collects the results into the local logs/, then terminates it.
#
# Keeping the generator inside the region takes the client-to-scheduler round trip out of
# every latency sample, and with it the upload hiccups that can invert two requests of one
# session and read as an ordering violation.
#
# Usage:
#   ./scripts/run_remote_loadgen.sh --function writer --pull true \
#       --ec2-host <magnet-ip> --ec2-key scripts/magnet-faaskeeper.pem [options]
#
# Options:
#   --loadgen-type   <type>   instance type for the generator (default: c6i.large)
#   --region         <name>   AWS region                      (default: us-east-1)
#   --name           <tag>    key pair + security group to reuse (default: magnet-faaskeeper)
#   --keep                    do not terminate the instance when done
#   --sweep                   run scripts/run_sweep.sh instead of one arm
#   --sweep-script   <name>   run scripts/<name> instead, e.g. run_sweep_constant.sh
#
# Every other option is forwarded verbatim to run_experiment.sh (or run_sweep.sh).

set -euo pipefail

REGION="us-east-1"
INSTANCE_TYPE="c6i.large"
NAME="magnet-faaskeeper"
LOADGEN_TAG="faaskeeper-loadgen"
KEEP=0
SWEEP=0
SWEEP_SCRIPT=""
FORWARD_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --loadgen-type) INSTANCE_TYPE="$2";  shift 2 ;;
        --region)       REGION="$2"; FORWARD_ARGS+=(--region "$2"); shift 2 ;;
        --name)         NAME="$2";           shift 2 ;;
        --keep)         KEEP=1;              shift ;;
        --sweep)        SWEEP=1;             shift ;;
        --sweep-script) SWEEP_SCRIPT="$2";   shift 2 ;;
        *)              FORWARD_ARGS+=("$1"); shift ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
KEY_PATH="$SCRIPT_DIR/${NAME}.pem"
EC2_USER="ubuntu"
REMOTE_EXP="/home/${EC2_USER}/exp"

source "$SCRIPT_DIR/lib_ssh.sh"

SSH_OPTS=(-i "$KEY_PATH" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null
          -o LogLevel=ERROR -o ServerAliveInterval=30 -o ServerAliveCountMax=8)

command -v aws   >/dev/null || { echo "Error: aws CLI not found" >&2; exit 1; }
command -v rsync >/dev/null || { echo "Error: rsync not found" >&2; exit 1; }
[[ -r "$KEY_PATH" ]] || {
    echo "Error: $KEY_PATH not found — provision the Magnet host first, it creates the" >&2
    echo "       key pair this instance reuses." >&2
    exit 1
}

SG_ID="$(aws ec2 describe-security-groups --region "$REGION" \
    --filters "Name=group-name,Values=$NAME" \
    --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null | grep -v '^None$' || true)"
[[ -n "$SG_ID" ]] || { echo "Error: security group '$NAME' not found" >&2; exit 1; }

# ── 1. Instance ───────────────────────────────────────────────────────────────
AMI_ID="$(aws ssm get-parameters --region "$REGION" \
    --names /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
    --query 'Parameters[0].Value' --output text)"
echo "[loadgen] launching $INSTANCE_TYPE from $AMI_ID"
INSTANCE_ID="$(aws ec2 run-instances --region "$REGION" \
    --image-id "$AMI_ID" --instance-type "$INSTANCE_TYPE" \
    --key-name "$NAME" --security-group-ids "$SG_ID" \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$LOADGEN_TAG}]" \
    --query 'Instances[0].InstanceId' --output text)"

terminate() {
    local rc=$?
    if [[ "$KEEP" -eq 1 ]]; then
        echo ""
        echo "[loadgen] keeping $INSTANCE_ID alive (--keep). It bills by the hour:"
        echo "    aws ec2 terminate-instances --region $REGION --instance-ids $INSTANCE_ID"
    else
        echo ""
        echo "[loadgen] terminating $INSTANCE_ID"
        aws ec2 terminate-instances --region "$REGION" --instance-ids "$INSTANCE_ID" \
            --query 'TerminatingInstances[0].CurrentState.Name' --output text || true
    fi
    return $rc
}
trap terminate EXIT INT TERM

echo "[loadgen] waiting for $INSTANCE_ID to run"
aws ec2 wait instance-running --region "$REGION" --instance-ids "$INSTANCE_ID"
HOST="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$INSTANCE_ID" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)"
[[ -n "$HOST" && "$HOST" != "None" ]] || { echo "Error: instance has no public IP" >&2; exit 1; }
echo "[loadgen] instance at $HOST"

echo "[loadgen] waiting for SSH"
SG_NAME="$NAME"
wait_for_ssh "$EC2_USER" "$HOST" "$REGION" 24 "${SSH_OPTS[@]}" -o ConnectTimeout=5 \
    || { echo "Error: SSH never came up on $HOST" >&2; exit 1; }

# ── 2. Build the generator on the instance ────────────────────────────────────
# Built here rather than shipped: the orchestrating machine is usually macOS. It needs neither
# AWS credentials nor the FaaSKeeper library, only h2c to Magnet.
echo "[loadgen] syncing the load generator source"
ssh "${SSH_OPTS[@]}" "${EC2_USER}@${HOST}" "mkdir -p ${REMOTE_EXP}/logs"
rsync -az --delete -e "ssh ${SSH_OPTS[*]}" \
    --exclude 'target' \
    "$EXP_DIR/load-generator/" "${EC2_USER}@${HOST}:${REMOTE_EXP}/load-generator/"

echo "[loadgen] building it (first run installs the toolchain)"
ssh "${SSH_OPTS[@]}" "${EC2_USER}@${HOST}" bash -s <<REMOTE
set -e
export DEBIAN_FRONTEND=noninteractive
if ! command -v cargo >/dev/null 2>&1 && [ ! -x \$HOME/.cargo/bin/cargo ]; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq build-essential pkg-config curl >/dev/null
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
fi
. \$HOME/.cargo/env
cd ${REMOTE_EXP}/load-generator && cargo build --release 2>&1 | tail -3
# run_experiment.sh invokes this path; the crate directory next to it keeps its own name.
cp target/release/load-generator ${REMOTE_EXP}/load-generator-bin
REMOTE
echo "[loadgen] ready"

# ── 3. Run ────────────────────────────────────────────────────────────────────
if [[ -n "$SWEEP_SCRIPT" ]]; then
    RUNNER="$SCRIPT_DIR/$SWEEP_SCRIPT"
    [[ -f "$RUNNER" ]] || { echo "Error: no such sweep script: $RUNNER" >&2; exit 1; }
elif [[ "$SWEEP" -eq 1 ]]; then
    RUNNER="$SCRIPT_DIR/run_sweep.sh"
else
    RUNNER="$SCRIPT_DIR/run_experiment.sh"
fi

bash "$RUNNER" \
    --loadgen-host "$HOST" \
    --loadgen-key "$KEY_PATH" \
    --loadgen-user "$EC2_USER" \
    "${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}"
