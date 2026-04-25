#!/bin/bash
#SBATCH --job-name=build-images-routing-strategies
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=32
#SBATCH --time=00:35:00
#SBATCH --account=a-g200
#SBATCH --partition=debug
#SBATCH --output=build_logs/build_images_%j.out
#SBATCH --error=build_logs/build_images_%j.err

MAGNET_ROOT="$(cd "$(dirname "$0")/../../../../.." && pwd)"
EXP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$MAGNET_ROOT"

mkdir -p "$SCRATCH/ce-images"
mkdir -p "${EXP_DIR}/build_logs"

echo "Building images for Artifact 2 — Routing Strategies"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/4] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-2/routing-strategies/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/4] usagi-ngc done."

echo ""
echo "[2/4] Building kv-cache-router..."
podman build -t kv-cache-router \
  -f evaluation/code/kv-cache-router/docker/Dockerfile \
  evaluation/code/kv-cache-router/
rm -f "$SCRATCH/ce-images/rust.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/rust.sqsh" \
  podman://kv-cache-router
echo "[2/4] kv-cache-router done."

echo ""
echo "[3/4] Building load-generator..."
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
rm -f "$SCRATCH/ce-images/load-generator.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/load-generator.sqsh" \
  podman://load-generator
echo "[3/4] load-generator done."

echo ""
echo "[4/4] Building vllm-router..."
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
rm -f "$SCRATCH/ce-images/vllm-router.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/vllm-router.sqsh" \
  podman://vllm-router
echo "[4/4] vllm-router done."

echo ""
echo "All images built successfully."
