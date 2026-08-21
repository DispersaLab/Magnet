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

echo "[1/12] Building usagi-ngc..."
podman build -t usagi-ngc \
  -f evaluation/experiments/artifact-1/trace-replay/docker/Dockerfile.cuda12 .
rm -f "$SCRATCH/ce-images/usagi-ngc.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/usagi-ngc.sqsh" \
  podman://usagi-ngc
echo "[1/12] usagi-ngc done."

echo ""
echo "[2/12] Building scheduler (magnet)..."
podman build -t magnet \
  -f magnet/docker/Dockerfile \
  .
rm -f "$SCRATCH/ce-images/magnet.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/magnet.sqsh" \
  podman://magnet
echo "[2/12] magnet done."

echo ""
echo "[3/12] Building scheduler (magnet-hotpath, hotpath CPU profiling)..."
podman build -t magnet-hotpath \
  -f magnet/docker/Dockerfile.hotpath \
  .
rm -f "$SCRATCH/ce-images/magnet-hotpath.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/magnet-hotpath.sqsh" \
  podman://magnet-hotpath
echo "[3/12] magnet-hotpath done."

echo ""
echo "[4/12] Building scheduler (magnet-dhat, DHAT heap profiling + Valgrind)..."
podman build -t magnet-dhat \
  -f magnet/docker/Dockerfile.dhat \
  .
rm -f "$SCRATCH/ce-images/magnet-dhat.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/magnet-dhat.sqsh" \
  podman://magnet-dhat
echo "[4/12] magnet-dhat done."

echo ""
echo "[5/12] Building scheduler (magnet-wasm, wasmtime GuestProfiler + WASM memory profiling)..."
podman build -t magnet-wasm \
  -f magnet/docker/Dockerfile.wasm \
  .
rm -f "$SCRATCH/ce-images/magnet-wasm.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/magnet-wasm.sqsh" \
  podman://magnet-wasm
echo "[5/12] magnet-wasm done."

echo ""
echo "[6/12] Building scheduler (magnet-memory, jemalloc memory profiling)..."
podman build -t magnet-memory \
  -f magnet/docker/Dockerfile.memory \
  .
rm -f "$SCRATCH/ce-images/magnet-memory.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/magnet-memory.sqsh" \
  podman://magnet-memory
echo "[6/12] magnet-memory done."

echo ""
echo "[7/12] Building guidellm..."
podman build -t guidellm \
  -f evaluation/dependencies/guidellm/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm.sqsh" \
  podman://guidellm
echo "[7/12] guidellm done."

echo ""
echo "[8/12] Building guidellm-0.3.1..."
podman build -t guidellm-0.3.1 \
  -f evaluation/dependencies/guidellm-0.3.1/docker/Dockerfile.guidellm .
rm -f "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/guidellm-v0.3.1.sqsh" \
  podman://guidellm-0.3.1
echo "[8/12] guidellm-0.3.1 done."

echo ""
echo "[9/12] Building kv-cache-router..."
podman build -t kv-cache-router \
  -f evaluation/code/kv-cache-router/docker/Dockerfile \
  evaluation/code/kv-cache-router/
rm -f "$SCRATCH/ce-images/rust.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/rust.sqsh" \
  podman://kv-cache-router
echo "[9/12] kv-cache-router done."

echo ""
echo "[10/12] Building load-generator..."
podman build -t load-generator \
  -f evaluation/code/load-generator/docker/Dockerfile \
  evaluation/code/load-generator/
rm -f "$SCRATCH/ce-images/load-generator.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/load-generator.sqsh" \
  podman://load-generator
echo "[10/12] load-generator done."

echo ""
echo "[11/12] Building vllm-router..."
podman build -t vllm-router \
  -f evaluation/dependencies/vllm-router/docker/Dockerfile .
rm -f "$SCRATCH/ce-images/vllm-router.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/vllm-router.sqsh" \
  podman://vllm-router
echo "[11/12] vllm-router done."

echo ""
echo "[12/12] Building vllm-router-proxy..."
podman build -t vllm-router-proxy \
  -f evaluation/code/vllm-router-proxy/docker/Dockerfile \
  evaluation/code/vllm-router-proxy/
rm -f "$SCRATCH/ce-images/proxy.sqsh"
enroot import -x mount \
  -o "$SCRATCH/ce-images/proxy.sqsh" \
  podman://vllm-router-proxy
echo "[12/12] vllm-router-proxy done."

echo ""
echo "All images built successfully."
