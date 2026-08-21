#!/usr/bin/env bash
# Provision (or re-sync) the EC2 instance that runs the Magnet scheduler.
#
# Idempotent: resources are looked up by name/tag and reused, so re-running syncs the
# Magnet source and rebuilds rather than creating a second instance. Use --sync-only to skip
# straight to that once the instance exists.
#
# Usage:
#   ./scripts/provision_ec2.sh [options]
#
# Options:
#   --region         <name>  AWS region                      (default: us-east-1)
#   --instance-type  <type>  EC2 instance type               (default: c6i.xlarge)
#   --magnet-port    <n>     port to open for the scheduler  (default: 8085)
#   --volume-size    <GiB>   root volume                     (default: 32)
#   --name           <tag>   Name tag / key / SG basename    (default: magnet-faaskeeper)
#   --ssh-cidr       <cidr>  who may SSH in    (default: this machine's public IP /32)
#   --sync-only              skip provisioning; just rsync + rebuild Magnet
#   --no-build               sync the source but do not run cargo build
#
# Writes scripts/ec2_metadata.json with the host and key path; run_experiment.sh takes
# --ec2-host/--ec2-key from there.

set -euo pipefail

REGION="us-east-1"
INSTANCE_TYPE="c6i.xlarge"
MAGNET_PORT=8085
VOLUME_SIZE=32
NAME="magnet-faaskeeper"
SSH_CIDR=""
SYNC_ONLY=0
NO_BUILD=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --region)        REGION="$2";        shift 2 ;;
        --instance-type) INSTANCE_TYPE="$2"; shift 2 ;;
        --magnet-port)   MAGNET_PORT="$2";   shift 2 ;;
        --volume-size)   VOLUME_SIZE="$2";   shift 2 ;;
        --name)          NAME="$2";          shift 2 ;;
        --ssh-cidr)      SSH_CIDR="$2";      shift 2 ;;
        --sync-only)     SYNC_ONLY=1;        shift ;;
        --no-build)      NO_BUILD=1;         shift ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MAGNET_ROOT="$(cd "$SCRIPT_DIR/../../../../../magnet" && pwd)"
KEY_PATH="$SCRIPT_DIR/${NAME}.pem"
METADATA="$SCRIPT_DIR/ec2_metadata.json"
EC2_USER="ubuntu"

SSH_OPTS=(-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR
          -o ServerAliveInterval=30 -o ServerAliveCountMax=4)

command -v aws   >/dev/null || { echo "Error: aws CLI not found" >&2; exit 1; }
command -v rsync >/dev/null || { echo "Error: rsync not found" >&2; exit 1; }

find_instance() {
    aws ec2 describe-instances --region "$REGION" \
        --filters "Name=tag:Name,Values=$NAME" \
                  "Name=instance-state-name,Values=pending,running" \
        --query 'Reservations[0].Instances[0].InstanceId' --output text 2>/dev/null \
        | grep -v '^None$' || true
}

if [[ "$SYNC_ONLY" -eq 0 ]]; then
    # ── 1. Key pair ───────────────────────────────────────────────────────────
    if aws ec2 describe-key-pairs --region "$REGION" --key-names "$NAME" >/dev/null 2>&1; then
        echo "[ec2] key pair '$NAME' exists"
        [[ -r "$KEY_PATH" ]] || {
            echo "Error: key pair '$NAME' exists in AWS but $KEY_PATH is missing." >&2
            echo "       Delete the key pair and re-run, or restore the .pem." >&2
            exit 1
        }
    else
        echo "[ec2] creating key pair '$NAME'"
        aws ec2 create-key-pair --region "$REGION" --key-name "$NAME" \
            --query KeyMaterial --output text > "$KEY_PATH"
        chmod 600 "$KEY_PATH"
    fi

    # ── 2. Security group ─────────────────────────────────────────────────────
    SG_ID="$(aws ec2 describe-security-groups --region "$REGION" \
        --filters "Name=group-name,Values=$NAME" \
        --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null | grep -v '^None$' || true)"
    if [[ -z "$SG_ID" ]]; then
        echo "[ec2] creating security group '$NAME'"
        SG_ID="$(aws ec2 create-security-group --region "$REGION" \
            --group-name "$NAME" --description "Magnet scheduler for the FaaSKeeper experiment" \
            --query GroupId --output text)"
    else
        echo "[ec2] security group '$NAME' exists ($SG_ID)"
    fi

    if [[ -z "$SSH_CIDR" ]]; then
        MY_IP="$(curl -s --max-time 10 https://checkip.amazonaws.com || true)"
        if [[ -n "$MY_IP" ]]; then
            SSH_CIDR="${MY_IP}/32"
        else
            echo "[ec2] warning: could not detect the public IP; opening SSH to 0.0.0.0/0"
            SSH_CIDR="0.0.0.0/0"
        fi
    fi
    echo "[ec2] SSH allowed from $SSH_CIDR"
    aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SG_ID" \
        --protocol tcp --port 22 --cidr "$SSH_CIDR" >/dev/null 2>&1 || true

    # The Lambda calls MAGNET_ADDRESS from AWS-managed egress addresses, which are not
    # predictable without putting the function in a VPC. This rule cannot be narrowed to
    # the load generator's IP without cutting off the backend.
    echo "[ec2] Magnet port $MAGNET_PORT open to 0.0.0.0/0 (required for Lambda egress)"
    aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SG_ID" \
        --protocol tcp --port "$MAGNET_PORT" --cidr 0.0.0.0/0 >/dev/null 2>&1 || true

    # ── 3. Instance ───────────────────────────────────────────────────────────
    INSTANCE_ID="$(find_instance)"
    if [[ -n "$INSTANCE_ID" ]]; then
        echo "[ec2] reusing instance $INSTANCE_ID"
    else
        AMI_ID="$(aws ssm get-parameters --region "$REGION" \
            --names /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
            --query 'Parameters[0].Value' --output text)"
        echo "[ec2] launching $INSTANCE_TYPE from $AMI_ID"
        INSTANCE_ID="$(aws ec2 run-instances --region "$REGION" \
            --image-id "$AMI_ID" --instance-type "$INSTANCE_TYPE" \
            --key-name "$NAME" --security-group-ids "$SG_ID" \
            --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=${VOLUME_SIZE},VolumeType=gp3}" \
            --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
            --query 'Instances[0].InstanceId' --output text)"
        echo "[ec2] waiting for $INSTANCE_ID to run"
        aws ec2 wait instance-running --region "$REGION" --instance-ids "$INSTANCE_ID"
    fi
fi

INSTANCE_ID="${INSTANCE_ID:-$(find_instance)}"
[[ -n "$INSTANCE_ID" ]] || { echo "Error: no instance tagged '$NAME' — drop --sync-only" >&2; exit 1; }

HOST="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$INSTANCE_ID" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)"
[[ -n "$HOST" && "$HOST" != "None" ]] || { echo "Error: instance has no public IP" >&2; exit 1; }
echo "[ec2] instance $INSTANCE_ID at $HOST"

# ── 4. Wait for SSH ───────────────────────────────────────────────────────────
echo "[ec2] waiting for SSH"
for i in $(seq 1 40); do
    if ssh -i "$KEY_PATH" "${SSH_OPTS[@]}" -o ConnectTimeout=5 \
        "${EC2_USER}@${HOST}" true 2>/dev/null; then
        echo "[ec2] SSH ready"
        break
    fi
    sleep 5
    [[ $i -eq 40 ]] && { echo "Error: SSH never came up on $HOST" >&2; exit 1; }
done

# ── 5. Toolchain ──────────────────────────────────────────────────────────────
echo "[ec2] ensuring the Rust toolchain and build deps"
ssh -i "$KEY_PATH" "${SSH_OPTS[@]}" "${EC2_USER}@${HOST}" bash -s <<'REMOTE'
set -euo pipefail
if ! command -v cargo >/dev/null 2>&1 && [[ ! -x "$HOME/.cargo/bin/cargo" ]]; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq build-essential pkg-config libssl-dev curl
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
        | sh -s -- -y --default-toolchain nightly --profile minimal
fi
. "$HOME/.cargo/env"
rustup toolchain install nightly --profile minimal >/dev/null 2>&1 || true
rustup default nightly >/dev/null
cargo --version
REMOTE

# ── 6. Sync the Magnet source ─────────────────────────────────────────────────
echo "[ec2] syncing Magnet source from $MAGNET_ROOT"
rsync -az --delete \
    --exclude 'target/' --exclude '.git/' \
    -e "ssh -i $KEY_PATH ${SSH_OPTS[*]}" \
    "$MAGNET_ROOT/" "${EC2_USER}@${HOST}:/home/${EC2_USER}/magnet/"

# ── 7. Build ──────────────────────────────────────────────────────────────────
if [[ "$NO_BUILD" -eq 0 ]]; then
    echo "[ec2] building magnet-bin (this takes a few minutes on first run)"
    ssh -i "$KEY_PATH" "${SSH_OPTS[@]}" "${EC2_USER}@${HOST}" bash -s <<'REMOTE'
set -euo pipefail
. "$HOME/.cargo/env"
cd "$HOME/magnet"
cargo build --release -p magnet 2>&1 | tail -5
REMOTE

    echo "[ec2] verifying the binary"
    ssh -i "$KEY_PATH" "${SSH_OPTS[@]}" "${EC2_USER}@${HOST}" \
        "/home/${EC2_USER}/magnet/target/release/magnet-bin --help" > /dev/null
    echo "[ec2] magnet-bin --help OK"
fi

# ── 8. Metadata ───────────────────────────────────────────────────────────────
cat > "$METADATA" <<JSON
{
  "instance_id": "$INSTANCE_ID",
  "host": "$HOST",
  "user": "$EC2_USER",
  "key_path": "$KEY_PATH",
  "region": "$REGION",
  "instance_type": "$INSTANCE_TYPE",
  "magnet_port": $MAGNET_PORT
}
JSON

echo ""
echo "[ec2] ready. Wrote $METADATA"
echo ""
echo "  bash scripts/run_experiment.sh --function writer --pull false --skip-reset \\"
echo "      --ec2-host $HOST --ec2-key $KEY_PATH"
echo ""
echo "  Stop it when you are done (it bills by the hour):"
echo "    aws ec2 terminate-instances --region $REGION --instance-ids $INSTANCE_ID"
