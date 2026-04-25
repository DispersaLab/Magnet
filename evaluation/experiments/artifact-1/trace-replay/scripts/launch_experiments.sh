#!/bin/sh

# Launch all the paper experiments from the trace-replay/ directory
dir="$(dirname "$0")"

./run_job_batch_t500_bs262144.sh

./run_job_batch_t250_bs262144.sh

./run_job_batch_t125_bs262144.sh
  