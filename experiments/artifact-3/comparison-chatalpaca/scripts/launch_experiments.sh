#!/bin/sh

# Launch all run_job_*.sh experiments from the comparison-chatalpaca/ directory
dir="$(dirname "$0")"

for script in "${dir}"/run_job*.sh; do
  echo "Launching experiment with ${script}..."
  sbatch --parsable -A a-g200 -p normal "${script}"
done
