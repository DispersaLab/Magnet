#!/usr/bin/env bash
# One-shot setup for the FaaSKeeper x Magnet experiment.
#
# Idempotent: every step checks for what it would create and skips it. Safe to re-run after
# pulling changes.
#
#   1. .venv                — boto3 + matplotlib, for the CloudWatch check and the plots
#   2. deps/faaskeeper venv — python + node + serverless@3 and its plugins, used to deploy
#   3. rust nightly + wasm32-wasip2, the session-fifo affinity plugin, the load generator
#   4. (--with-ec2)         — provision the EC2 host that runs Magnet
#
# Usage:
#   ./scripts/setup.sh [--with-ec2] [--skip-fk-venv] [--skip-build] [--force-venv]
#
# Anything after --with-ec2 that this script does not recognise is forwarded to
# provision_ec2.sh (e.g. --instance-type, --region).

set -euo pipefail

WITH_EC2=0
SKIP_FK_VENV=0
SKIP_BUILD=0
FORCE_VENV=0
EC2_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --with-ec2)     WITH_EC2=1;     shift ;;
        --skip-fk-venv) SKIP_FK_VENV=1; shift ;;
        --skip-build)   SKIP_BUILD=1;   shift ;;
        --force-venv)   FORCE_VENV=1;   shift ;;
        *)              EC2_ARGS+=("$1"); shift ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
FK_DIR="$EXP_DIR/deps/faaskeeper"
FKP_DIR="$FK_DIR/faaskeeper-python"
VENV_DIR="$EXP_DIR/.venv"
WASM_BIN="$EXP_DIR/affinity/target/wasm32-wasip2/release/session_fifo.wasm"
LOADGEN_BIN="$EXP_DIR/load-generator/target/release/load-generator"

command -v python3 >/dev/null || { echo "Error: python3 not found" >&2; exit 1; }

[[ -d "$FKP_DIR" ]] || {
    echo "Error: $FKP_DIR is missing — the deployment needs the vendored client library." >&2
    exit 1
}

# ── 1. Experiment venv ────────────────────────────────────────────────────────
if [[ "$FORCE_VENV" -eq 1 && -d "$VENV_DIR" ]]; then
    echo "[setup] removing existing $VENV_DIR"
    rm -rf "$VENV_DIR"
fi
if [[ ! -d "$VENV_DIR" ]]; then
    echo "[setup] creating the experiment venv ($(python3 --version))"
    python3 -m venv "$VENV_DIR"
fi
echo "[setup] installing experiment requirements"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
"$VENV_DIR/bin/python" -m pip install --quiet -r "$EXP_DIR/requirements.txt"

# ── 2. FaaSKeeper deployment venv ─────────────────────────────────────────────
# This one is not interchangeable with the venv above: it also carries a nodeenv with
# serverless@3 and the plugins aws.yml declares, which is what fk.py shells out to.
if [[ "$SKIP_FK_VENV" -eq 0 ]]; then
    if [[ -x "$FK_DIR/python-venv/bin/python" ]]; then
        echo "[setup] FaaSKeeper venv already present"
    elif [[ -f "$FK_DIR/install.py" ]]; then
        echo "[setup] installing the FaaSKeeper deployment venv (python + node + serverless)"
        ( cd "$FK_DIR" && python3 ./install.py )
    else
        echo "[setup] warning: $FK_DIR/install.py not found — deployment will not work"
    fi
else
    echo "[setup] skipping the FaaSKeeper venv"
fi

# ── 3. Rust toolchain, affinity plugin, load generator ────────────────────────
if [[ "$SKIP_BUILD" -eq 0 ]]; then
    if command -v rustup >/dev/null 2>&1; then
        echo "[setup] ensuring the wasm32-wasip2 target"
        rustup target add wasm32-wasip2 >/dev/null 2>&1 || true
        echo "[setup] building the session-fifo plugin"
        ( cd "$EXP_DIR/affinity" && cargo build --release | tail -3 )
        [[ -f "$WASM_BIN" ]] \
            || { echo "Error: expected $WASM_BIN after the build" >&2; exit 1; }
        echo "[setup] plugin at $WASM_BIN"

        echo "[setup] building the load generator"
        ( cd "$EXP_DIR/load-generator" && cargo build --release | tail -3 )
        [[ -x "$LOADGEN_BIN" ]] \
            || { echo "Error: expected $LOADGEN_BIN after the build" >&2; exit 1; }
        echo "[setup] load generator at $LOADGEN_BIN"
    else
        echo "[setup] warning: rustup not found — skipping the Rust builds."
        echo "        Install from https://rustup.rs, then re-run."
    fi
else
    echo "[setup] skipping the Rust builds"
fi

# ── 4. EC2 ────────────────────────────────────────────────────────────────────
if [[ "$WITH_EC2" -eq 1 ]]; then
    echo "[setup] provisioning the Magnet host"
    bash "$SCRIPT_DIR/provision_ec2.sh" "${EC2_ARGS[@]+"${EC2_ARGS[@]}"}"
elif [[ ${#EC2_ARGS[@]} -gt 0 ]]; then
    echo "[setup] note: ignoring ${EC2_ARGS[*]} (only used with --with-ec2)"
fi

echo ""
echo "[setup] done."
echo ""
if [[ "$WITH_EC2" -eq 0 ]]; then
    echo "  Next: bash scripts/setup.sh --with-ec2      # provision the Magnet host"
    echo "        bash scripts/reset_deployment.sh      # deploy FaaSKeeper (once per session)"
else
    echo "  Next: bash scripts/reset_deployment.sh      # deploy FaaSKeeper (once per session)"
    echo "        bash scripts/run_experiment.sh --function writer --pull false --skip-reset \\"
    echo "            --ec2-host <host> --ec2-key scripts/<name>.pem"
fi
