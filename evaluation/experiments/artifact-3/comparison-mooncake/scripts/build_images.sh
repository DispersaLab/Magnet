#!/bin/bash
#SBATCH --job-name=build-images-comparison-mooncake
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

echo "Building images for Artifact 3 — Comparison Mooncake Tool&Agent"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/4] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-3/comparison-mooncake/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/4] usagi-ngc done."

echo ""
echo "[2/4] Building scheduler (Magnet)..."
podman build -t scheduler \
  -f magnet/docker/Dockerfile \
  magnet/
rm -f "$SCRATCH/ce-images/listener.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/listener.sqsh" \
  podman://scheduler
echo "[2/4] scheduler done."

echo ""
echo "[3/4] Building guidellm-0.3.1..."
podman build -t guidellm-0.3.1 \
  -f evaluation/dependencies/guidellm-0.3.1/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh" \
  podman://guidellm-0.3.1
echo "[3/4] guidellm-0.3.1 done."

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
