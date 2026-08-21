#!/usr/bin/env bash
# Clone DeathStarBench (full repo) and build the socialNetwork Docker images.
# Re-running is idempotent: if the source directory already exists the clone
# step is skipped and only the build is (re)run.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/DeathStarBench"
DSB_REPO="${DSB_REPO:-https://github.com/delimitrou/DeathStarBench.git}"

# ── 1. Clone ──────────────────────────────────────────────────────────────────
if [ ! -d "$SRC_DIR" ]; then
  echo "[deps] Cloning DeathStarBench..."
  git clone "$DSB_REPO" "$SRC_DIR"
  echo "[deps] Source tree ready at $SRC_DIR"
else
  echo "[deps] Source tree already present at $SRC_DIR, skipping clone."
fi

echo "[deps] Initialising submodules..."
git -C "$SRC_DIR" submodule update --init --recursive

# ── 1b. Apply local patches ───────────────────────────────────────────────────
PATCHES_DIR="$SCRIPT_DIR/patches"
if [ -d "$PATCHES_DIR" ]; then
  for p in "$PATCHES_DIR"/*.patch; do
    [ -f "$p" ] || continue
    if git -C "$SRC_DIR" apply --check "$p" 2>/dev/null; then
      echo "[deps] Applying patch: $(basename "$p")"
      git -C "$SRC_DIR" apply "$p"
    else
      echo "[deps] Patch already applied (skipping): $(basename "$p")"
    fi
  done
fi

# ── 2. Build Docker images ────────────────────────────────────────────────────
echo "[deps] Building socialNetwork Docker images (this may take a few minutes)..."
docker-compose -f "$SCRIPT_DIR/docker-compose.yml" build --parallel

# -- 3. Build wrk2 (for benchmarking) ───────────────────────────────────────────────────
echo "[deps] Building wrk2 (benchmarking tool)..."
WRK2_DIR="$SRC_DIR/wrk2"
cd "$WRK2_DIR"
if [ ! -f "wrk" ]; then
  make
else
  echo "[deps] wrk2 already built, skipping."
fi

# ── 4. Build load-generator ──────────────────────────────────────────────────
LG_DIR="$SCRIPT_DIR/../load-generator"
if [[ -d "$LG_DIR" ]]; then
    echo "[deps] Building load-generator..."
    (cd "$LG_DIR" && cargo build --release)
else
    echo "[deps] load-generator not found, skipping."
fi

# ── 5. Python venv for init_social_graph.py (needs aiohttp) ──────────────────
VENV_DIR="$SCRIPT_DIR/../.venv"      # social-network/.venv (gitignored)
if [ ! -d "$VENV_DIR" ]; then
  echo "[deps] Creating Python venv at $VENV_DIR ..."
  python3 -m venv "$VENV_DIR"
fi
echo "[deps] Installing Python deps (aiohttp) into venv ..."
"$VENV_DIR/bin/python" -m pip install --upgrade pip >/dev/null
"$VENV_DIR/bin/python" -m pip install -r "$SCRIPT_DIR/../requirements.txt"

echo "[deps] Done."
echo "       Start the stack with:  docker-compose -f $SCRIPT_DIR/docker-compose.yml up -d"