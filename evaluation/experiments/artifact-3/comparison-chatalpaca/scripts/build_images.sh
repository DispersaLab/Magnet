#!/bin/bash
#SBATCH --job-name=build-images-comparison-chatalpaca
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

echo "Building images for Artifact 3 — Comparison ChatAlpaca"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/5] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-3/comparison-chatalpaca/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/5] usagi-ngc done."

echo ""
echo "[2/5] Building scheduler (Magnet)..."
podman build -t scheduler \
  -f magnet/docker/Dockerfile \
  magnet/
rm -f "$SCRATCH/ce-images/listener.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/listener.sqsh" \
  podman://scheduler
echo "[2/5] scheduler done."

echo ""
echo "[3/5] Building load-generator..."
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
rm -f "$SCRATCH/ce-images/load-generator.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/load-generator.sqsh" \
  podman://load-generator
echo "[3/5] load-generator done."

echo ""
echo "[4/5] Building vllm-router..."
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
rm -f "$SCRATCH/ce-images/vllm-router.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/vllm-router.sqsh" \
  podman://vllm-router
echo "[4/5] vllm-router done."

echo ""
echo "[5/5] Building vllm-router-proxy..."
podman build -t vllm-router-proxy \
  -f evaluation/code/vllm-router-proxy/docker/Dockerfile \
  evaluation/code/vllm-router-proxy/
rm -f "$SCRATCH/ce-images/proxy.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/proxy.sqsh" \
  podman://vllm-router-proxy
echo "[5/5] vllm-router-proxy done."

echo ""
echo "All images built successfully."
