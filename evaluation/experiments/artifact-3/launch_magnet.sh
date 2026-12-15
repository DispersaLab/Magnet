#!/bin/sh
# Submits the magnet jobs across all artifact-3 experiments, without the
# vLLM-router baselines.
dir="$(cd "$(dirname "$0")" && pwd)"
. "$dir/../slurm_account.env" || exit 1
: "${SBATCH_ACCOUNT:?Set SBATCH_ACCOUNT in slurm_account.env}"

submit() { (cd "$1" && sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "$2"); }

submit "$dir/comparison-chatalpaca" scripts/run_job_magnet.sh
submit "$dir/comparison-mooncake"   scripts/run_job_magnet.sh
(cd "$dir/lambda" && bash scripts/launch_experiments.sh)
(cd "$dir/scale-up" && bash scripts/launch_experiments.sh)
(cd "$dir/ablation" && bash scripts/launch_experiments.sh)
