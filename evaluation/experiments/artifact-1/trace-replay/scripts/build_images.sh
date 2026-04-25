#!/bin/bash
#SBATCH --job-name=build-images-trace-replay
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

echo "Building images for Artifact 1 — Trace Replay"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/3] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-1/trace-replay/docker/Dockerfile.cuda12 .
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
echo "[3/3] Building load-generator..."
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
rm -f "$SCRATCH/ce-images/load-generator.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/load-generator.sqsh" \
  podman://load-generator
echo "[3/3] load-generator done."

echo ""
echo "All images built successfully."
