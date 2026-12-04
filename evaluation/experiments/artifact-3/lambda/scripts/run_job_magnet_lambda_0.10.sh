#!/bin/bash
#SBATCH --job-name=magnet-lambda-0.10
#SBATCH --nodes=6                    # 4 servers + 1 client + 1 router
#SBATCH --ntasks=6                   # 1 task per node
#SBATCH --ntasks-per-node=1          # 1 task per node
#SBATCH --cpus-per-task=288          # CPUs per task
#SBATCH --gpus-per-task=1            # 1 GPU per server node
#SBATCH --time=01:00:00
#SBATCH --account=a-g200             # Account name
#SBATCH --partition=normal           # Partition name
#SBATCH --output=logs/magnet_lambda_%j.out
#SBATCH --error=logs/magnet_lambda_%j.err

exec bash "${SLURM_SUBMIT_DIR}/scripts/run_job_magnet.sh" 0.10 "${1:-csv}"
