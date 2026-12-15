#!/bin/sh

# Launch all the paper experiments from the trace-replay/ directory
dir="$(cd "$(dirname "$0")" && pwd)"
. "$dir/../../../slurm_account.env" || exit 1
: "${SBATCH_ACCOUNT:?Set SBATCH_ACCOUNT in slurm_account.env}"

echo "Launching all trace replay experiments..."
sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${dir}/run_job_batch_t500_bs262144.sh"

sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${dir}/run_job_batch_t250_bs262144.sh"

sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${dir}/run_job_batch_t125_bs262144.sh"

sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${dir}/run_job.sh"
