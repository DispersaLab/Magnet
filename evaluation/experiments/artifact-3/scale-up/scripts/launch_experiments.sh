#!/bin/sh

# Launch Serverful and the five scaling configurations from scale-up/.
dir="$(cd "$(dirname "$0")" && pwd)"
. "$dir/../../../slurm_account.env" || exit 1
: "${SBATCH_ACCOUNT:?Set SBATCH_ACCOUNT in slurm_account.env}"

for script in run_job_magnet.sh run_job_magnet_scaling_u100.sh run_job_magnet_scaling_u200.sh \
              run_job_magnet_scaling_u400.sh run_job_magnet_scaling_d20.sh run_job_magnet_scaling_d80.sh; do
  echo "Launching experiment with ${dir}/${script}..."
  sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal "${dir}/${script}"
done
