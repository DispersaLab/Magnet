#!/bin/bash
# set_env.sh - Script to set the development environment variables for Single Node VLLM Serving (only for local development on Apple Silicon/M1)

python3.12 -m venv .venv
source .venv/bin/activate

git clone https://github.com/vllm-project/vllm.git

cd vllm
export VLLM_TARGET_DEVICE=cpu 
git checkout v0.12.0

pip install -v -r requirements/cpu-build.txt  --extra-index-url https://download.pytorch.org/whl/cpu
pip install -v -r requirements/cpu.txt --extra-index-url https://download.pytorch.org/whl/cpu
pip install . --no-build-isolation

cd ..

pip install -r usagi/requirements.txt

rm -rf vllm