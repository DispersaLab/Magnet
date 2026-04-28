#!/bin/sh

# Launch all the paper experiments from the trace-replay/ directory
dir="$(dirname "$0")"

echo "Launching all trace replay experiments..."
sbatch --parsable -A a-g200 -p normal ${dir}/run_job_batch_t500_bs262144.sh

sbatch --parsable -A a-g200 -p normal ${dir}/run_job_batch_t250_bs262144.sh

sbatch --parsable -A a-g200 -p normal ${dir}/run_job_batch_t125_bs262144.sh

sbatch --parsable -A a-g200 -p normal ${dir}/run_job.sh
