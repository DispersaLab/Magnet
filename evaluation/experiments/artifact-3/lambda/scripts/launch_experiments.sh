#!/bin/sh

# Launch the Lambda sweep from the lambda/ directory
dir="$(cd "$(dirname "$0")" && pwd)"
. "$dir/../../../slurm_account.env" || exit 1
: "${SBATCH_ACCOUNT:?Set SBATCH_ACCOUNT in slurm_account.env}"

for script in "${dir}"/run_job_magnet_lambda_*.sh; do
  echo "Launching experiment with ${script}..."
  sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${script}"
done
