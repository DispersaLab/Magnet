#!/bin/bash
#SBATCH --job-name=build-images-scaling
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

echo "Building images for Artifact 1 — Scaling"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/3] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-1/scaling/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/3] usagi-ngc done."

echo ""
echo "[2/3] Building guidellm..."
podman build -t guidellm \
  -f evaluation/dependencies/guidellm/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm.sqsh" \
  podman://guidellm
echo "[2/3] guidellm done."

echo ""
echo "[3/3] Building kv-cache-router..."
podman build -t kv-cache-router \
  -f evaluation/code/kv-cache-router/docker/Dockerfile \
  evaluation/code/kv-cache-router/
rm -f "$SCRATCH/ce-images/rust.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/rust.sqsh" \
  podman://kv-cache-router
echo "[3/3] kv-cache-router done."

echo ""
echo "All images built successfully."
