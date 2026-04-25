#!/bin/bash
#SBATCH --job-name=build-images-all
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=32
#SBATCH --time=01:00:00
#SBATCH --account=a-g200
#SBATCH --partition=debug
#SBATCH --output=build_logs/build_images_%j.out
#SBATCH --error=build_logs/build_images_%j.err

EXP_DIR="${SLURM_SUBMIT_DIR}"
MAGNET_ROOT="$(cd "${EXP_DIR}/../../" && pwd)"
cd "$MAGNET_ROOT"

mkdir -p "$SCRATCH/ce-images"
mkdir -p "${EXP_DIR}/build_logs"

echo "Building all Magnet container images"
echo "MAGNET_ROOT: $MAGNET_ROOT"
echo ""

echo "[1/8] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-1/trace-replay/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/8] usagi-ngc done."

echo ""
echo "[2/8] Building scheduler (Magnet)..."
podman build -t scheduler \
  -f magnet/docker/Dockerfile \
  magnet/
rm -f "$SCRATCH/ce-images/listener.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/listener.sqsh" \
  podman://scheduler
echo "[2/8] scheduler done."

echo ""
echo "[3/8] Building guidellm..."
podman build -t guidellm \
  -f evaluation/dependencies/guidellm/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm.sqsh" \
  podman://guidellm
echo "[3/8] guidellm done."

echo ""
echo "[4/8] Building guidellm-0.3.1..."
podman build -t guidellm-0.3.1 \
  -f evaluation/dependencies/guidellm-0.3.1/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh" \
  podman://guidellm-0.3.1
echo "[4/8] guidellm-0.3.1 done."

echo ""
echo "[5/8] Building kv-cache-router..."
podman build -t kv-cache-router \
  -f evaluation/code/kv-cache-router/docker/Dockerfile \
  evaluation/code/kv-cache-router/
rm -f "$SCRATCH/ce-images/rust.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/rust.sqsh" \
  podman://kv-cache-router
echo "[5/8] kv-cache-router done."

echo ""
echo "[6/8] Building load-generator..."
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
rm -f "$SCRATCH/ce-images/load-generator.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/load-generator.sqsh" \
  podman://load-generator
echo "[6/8] load-generator done."

echo ""
echo "[7/8] Building vllm-router..."
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
rm -f "$SCRATCH/ce-images/vllm-router.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/vllm-router.sqsh" \
  podman://vllm-router
echo "[7/8] vllm-router done."

echo ""
echo "[8/8] Building vllm-router-proxy..."
podman build -t vllm-router-proxy \
  -f evaluation/code/vllm-router-proxy/docker/Dockerfile \
  evaluation/code/vllm-router-proxy/
rm -f "$SCRATCH/ce-images/proxy.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/proxy.sqsh" \
  podman://vllm-router-proxy
echo "[8/8] vllm-router-proxy done."

echo ""
echo "All images built successfully."
