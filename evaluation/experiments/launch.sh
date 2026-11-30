#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
. "$SCRIPT_DIR/slurm_account.env" || exit 1
: "${SBATCH_ACCOUNT:?Set SBATCH_ACCOUNT in slurm_account.env}"
BACKTITLE="Magnet Artifact Launcher"

if ! command -v dialog &>/dev/null; then
    echo "Error: 'dialog' is required but not installed. Install it with: sudo apt-get install dialog" >&2
    exit 1
fi

# Experiment metadata: parallel arrays of (tag, label, dir, launcher_type)
# launcher_type: "script" = call ./scripts/launch_experiments.sh from dir
#                "sbatch" = call sbatch directly on the given script path
TAGS=(
    a1_trace_replay
    a1_scaling
    a1_poisson
    a2_routing
    a3_ablation
    a3_chatalpaca
    a3_mooncake
    a3_lambda
    a3_scaleup
    a3p_chatalpaca
    a3p_mooncake
)

LABELS=(
    "Artifact 1  ·  Trace Replay"
    "Artifact 1  ·  Scaling"
    "Artifact 1  ·  Poisson Generation"
    "Artifact 2  ·  Routing Strategies"
    "Artifact 3  ·  Ablation Study"
    "Artifact 3  ·  Comparison — ChatAlpaca"
    "Artifact 3  ·  Comparison — Mooncake Tool&Agent"
    "Artifact 3  ·  Lambda (Load Penalty) Sensitivity"
    "Artifact 3  ·  Scale-up Scenario"
    "Artifact 3 (profiling)  ·  ChatAlpaca"
    "Artifact 3 (profiling)  ·  Mooncake Tool&Agent"
)

DIRS=(
    "$SCRIPT_DIR/artifact-1/trace-replay"
    "$SCRIPT_DIR/artifact-1/scaling"
    "$SCRIPT_DIR/artifact-1/poisson-generation"
    "$SCRIPT_DIR/artifact-2/routing-strategies"
    "$SCRIPT_DIR/artifact-3/ablation"
    "$SCRIPT_DIR/artifact-3/comparison-chatalpaca"
    "$SCRIPT_DIR/artifact-3/comparison-mooncake"
    "$SCRIPT_DIR/artifact-3/lambda"
    "$SCRIPT_DIR/artifact-3/scale-up"
    "$SCRIPT_DIR/artifact-3-profiling/comparison-chatalpaca"
    "$SCRIPT_DIR/artifact-3-profiling/comparison-mooncake"
)

TYPES=(
    script
    script
    script
    script
    script
    script
    script
    sbatch
    script
    script
    script
)

# Required sqsh images per experiment (checked before launching)
declare -A REQUIRED_IMAGES
REQUIRED_IMAGES["a1_trace_replay"]="usagi-ngc.sqsh guidellm.sqsh load-generator.sqsh"
REQUIRED_IMAGES["a1_scaling"]="usagi-ngc.sqsh guidellm.sqsh rust.sqsh"
REQUIRED_IMAGES["a1_poisson"]="usagi-ngc.sqsh guidellm.sqsh"
REQUIRED_IMAGES["a2_routing"]="usagi-ngc.sqsh rust.sqsh load-generator.sqsh vllm-router.sqsh"
REQUIRED_IMAGES["a3_ablation"]="usagi-ngc.sqsh magnet.sqsh guidellm-v0.3.1.sqsh"
REQUIRED_IMAGES["a3_chatalpaca"]="usagi-ngc.sqsh magnet.sqsh load-generator.sqsh vllm-router.sqsh vllm-router-0.1.17.sqsh proxy.sqsh"
REQUIRED_IMAGES["a3_mooncake"]="usagi-ngc.sqsh magnet.sqsh guidellm-v0.3.1.sqsh vllm-router.sqsh vllm-router-0.1.17.sqsh"
REQUIRED_IMAGES["a3_lambda"]="usagi-ngc.sqsh magnet.sqsh guidellm-v0.3.1.sqsh"
REQUIRED_IMAGES["a3_scaleup"]="usagi-ngc.sqsh magnet.sqsh load-generator.sqsh"
REQUIRED_IMAGES["a3p_chatalpaca"]="usagi-ngc.sqsh magnet.sqsh magnet-hotpath.sqsh magnet-wasm.sqsh magnet-memory.sqsh load-generator.sqsh"
REQUIRED_IMAGES["a3p_mooncake"]="usagi-ngc.sqsh magnet.sqsh magnet-hotpath.sqsh magnet-wasm.sqsh magnet-memory.sqsh guidellm-v0.3.1.sqsh"

# Indices grouped by artifact
A1_IDXS=(0 1 2)
A2_IDXS=(3)
A3_IDXS=(4 5 6 7 8)
A3P_IDXS=(9 10)

# --- Helpers ---

# Show a checklist of all experiments; echoes the raw dialog output
pick_experiments() {
    local title="$1"
    local prompt="$2"
    local items=()
    for i in "${!TAGS[@]}"; do
        items+=("${TAGS[$i]}" "${LABELS[$i]}" "on")
    done
    dialog --stdout \
        --backtitle "$BACKTITLE" \
        --title "$title" \
        --checklist "$prompt" \
        22 82 13 \
        "${items[@]}"
}

# Map a list of tag strings back to their indices
tags_to_idxs() {
    local result=()
    for tag in "$@"; do
        for i in "${!TAGS[@]}"; do
            if [ "${TAGS[$i]}" = "$tag" ]; then
                result+=("$i")
                break
            fi
        done
    done
    echo "${result[@]}"
}

# Check that all required sqsh files exist for the selected experiments.
# Skipped when $SCRATCH is not set (local/non-SLURM environment).
check_images() {
    local idxs=("$@")

    if [ -z "${SCRATCH:-}" ]; then
        return 0
    fi

    local missing=()
    for idx in "${idxs[@]}"; do
        local tag="${TAGS[$idx]}"
        local label="${LABELS[$idx]}"
        for img in ${REQUIRED_IMAGES[$tag]}; do
            if [ ! -f "$SCRATCH/ce-images/$img" ]; then
                missing+=("$img  (for $label)")
            fi
        done
    done

    if [ ${#missing[@]} -gt 0 ]; then
        local msg="\nThe following required images are missing from \$SCRATCH/ce-images/:\n\n"
        for m in "${missing[@]}"; do
            msg+="  \Z1·\Zn  $m\n"
        done
        msg+="\nUse the \Zb\"Build Images\"\Zn option from the main menu to generate them first."
        dialog --backtitle "$BACKTITLE" \
               --title "Missing Images" \
               --colors \
               --msgbox "$msg" $(( ${#missing[@]} + 13 )) 76
        return 1
    fi
    return 0
}

# --- Build flow ---

build_all_images() {
    local msg="\nThis will submit a single job to build \Zball 13 images\Zn required across all experiments:\n\n"
    msg+="  usagi-ngc  ·  magnet  ·  magnet-hotpath  ·  magnet-wasm  ·  magnet-memory  ·  magnet-dhat\n"
    msg+="  guidellm  ·  guidellm-0.3.1  ·  kv-cache-router  ·  load-generator  ·  vllm-router  ·  vllm-router-0.1.17  ·  vllm-router-proxy\n\n"
    msg+="The job runs on the \Zbnormal\Zn partition and takes up to 60 minutes.\n\nProceed?"

    dialog --backtitle "$BACKTITLE" \
           --title "Build All Images" \
           --colors \
           --yesno "$msg" 20 90
    local rc=$?
    [ $rc -ne 0 ] && { clear; echo "Cancelled."; exit 0; }

    mkdir -p "$SCRIPT_DIR/build_logs"

    dialog --backtitle "$BACKTITLE" \
           --title "Submitting Build Job" \
           --infobox "\nSubmitting build job to SLURM..." \
           5 50

    local job_id
    job_id=$(cd "$SCRIPT_DIR" && sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal scripts/build_images.sh)

    local result_msg="\nBuild job submitted to SLURM.\n\n"
    result_msg+="  \Zb\Z2✔\Zn  Job ID: $job_id\n\n"
    result_msg+="Wait for the job to complete before launching experiments.\n"
    result_msg+="Logs: \Zbbuild_logs/build_images_${job_id}.out\Zn"

    dialog --backtitle "$BACKTITLE" \
           --title "Build Job Submitted" \
           --colors \
           --msgbox "$result_msg" 13 76
    clear
}

# --- Launch flow ---

run_experiment() {
    local idx=$1
    local label="${LABELS[$idx]}"
    local dir="${DIRS[$idx]}"
    local type="${TYPES[$idx]}"
    local total=$2
    local current=$3

    dialog --backtitle "$BACKTITLE" \
           --title "Submitting Jobs  ($current/$total)" \
           --infobox "\n  $label\n\nSubmitting to SLURM..." \
           7 72

    if [ "$type" = "sbatch" ]; then
        (cd "$dir" && sbatch --parsable -A "$SBATCH_ACCOUNT" -p normal script/run_job_magnet.sh)
    else
        (cd "$dir" && bash scripts/launch_experiments.sh)
    fi
}

launch_set() {
    local idxs=("$@")
    local total=${#idxs[@]}
    local current=0
    local submitted=()

    for idx in "${idxs[@]}"; do
        current=$((current + 1))
        run_experiment "$idx" "$total" "$current"
        submitted+=("${LABELS[$idx]}")
    done

    local msg="\nAll $total experiment(s) have been submitted to SLURM.\n\n"
    for entry in "${submitted[@]}"; do
        msg+="  \Zb\Z2✔\Zn  $entry\n"
    done

    dialog --backtitle "$BACKTITLE" \
           --title "Submission Complete" \
           --colors \
           --msgbox "$msg" $(( total + 9 )) 76
    clear
}

confirm_and_launch() {
    local idxs=("$@")
    local count=${#idxs[@]}
    local msg="\nThe following $count experiment(s) will be submitted to SLURM on CSCS Clariden.Alps:\n\n"
    for idx in "${idxs[@]}"; do
        msg+="  \Zb·\Zn  ${LABELS[$idx]}\n"
    done
    msg+="\nProceed?"

    dialog --backtitle "$BACKTITLE" \
           --title "Confirm Submission" \
           --colors \
           --yesno "$msg" $(( count + 11 )) 76

    local rc=$?
    if [ $rc -ne 0 ]; then
        clear
        echo "Aborted."
        exit 0
    fi
    launch_set "${idxs[@]}"
}

# --- Main menu ---

CHOICE=$(dialog --stdout \
    --backtitle "$BACKTITLE" \
    --title "Experiment Launcher" \
    --colors \
    --menu "\nSelect action:\n" 19 82 8 \
    "build"  "Build images for selected experiments" \
    "all"    "Launch all experiments  (11 jobs across all artifacts)" \
    "a1"     "\ZbArtifact 1\Zn  —  Trace Replay, Scaling, Poisson Generation" \
    "a2"     "\ZbArtifact 2\Zn  —  Routing Strategies" \
    "a3"     "\ZbArtifact 3\Zn  —  Ablation, ChatAlpaca, Mooncake, Lambda, Scale-up" \
    "a3p"    "\ZbArtifact 3 (profiling)\Zn  —  ChatAlpaca, Mooncake Runtime Overhead" \
    "custom" "Custom selection  (pick individual experiments)")

clear
[ -z "$CHOICE" ] && { echo "Cancelled."; exit 0; }

# --- Build path ---
if [ "$CHOICE" = "build" ]; then
    build_all_images
    exit 0
fi

# --- Launch path: resolve selection ---
case "$CHOICE" in
    all)    SELECTED_IDXS=(0 1 2 3 4 5 6 7 8 9 10) ;;
    a1)     SELECTED_IDXS=("${A1_IDXS[@]}") ;;
    a2)     SELECTED_IDXS=("${A2_IDXS[@]}") ;;
    a3)     SELECTED_IDXS=("${A3_IDXS[@]}") ;;
    a3p)    SELECTED_IDXS=("${A3P_IDXS[@]}") ;;
    custom)
        RAW=$(pick_experiments "Custom Selection" "\nUse SPACE to toggle, ENTER to confirm:\n")
        clear
        [ -z "$RAW" ] && { echo "Cancelled."; exit 0; }
        read -ra SELECTED_IDXS <<< "$(tags_to_idxs $RAW)"
        ;;
esac

if [ ${#SELECTED_IDXS[@]} -eq 0 ]; then
    dialog --backtitle "$BACKTITLE" --title "Nothing Selected" \
           --msgbox "\nNo experiments were selected." 7 48
    clear
    exit 0
fi

# Check all required images exist before proceeding
check_images "${SELECTED_IDXS[@]}" || exit 1

confirm_and_launch "${SELECTED_IDXS[@]}"
