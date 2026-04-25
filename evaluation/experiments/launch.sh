#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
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
)

# Required sqsh images per experiment (checked before launching)
declare -A REQUIRED_IMAGES
REQUIRED_IMAGES["a1_trace_replay"]="usagi-ngc.sqsh guidellm.sqsh load-generator.sqsh"
REQUIRED_IMAGES["a1_scaling"]="usagi-ngc.sqsh guidellm.sqsh rust.sqsh"
REQUIRED_IMAGES["a1_poisson"]="usagi-ngc.sqsh guidellm.sqsh"
REQUIRED_IMAGES["a2_routing"]="usagi-ngc.sqsh rust.sqsh load-generator.sqsh vllm-router.sqsh"
REQUIRED_IMAGES["a3_ablation"]="usagi-ngc.sqsh listener.sqsh guidellm-v0.3.1.sqsh"
REQUIRED_IMAGES["a3_chatalpaca"]="usagi-ngc.sqsh listener.sqsh load-generator.sqsh vllm-router.sqsh proxy.sqsh"
REQUIRED_IMAGES["a3_mooncake"]="usagi-ngc.sqsh listener.sqsh guidellm-v0.3.1.sqsh vllm-router.sqsh"
REQUIRED_IMAGES["a3_lambda"]="usagi-ngc.sqsh listener.sqsh guidellm-v0.3.1.sqsh"
REQUIRED_IMAGES["a3_scaleup"]="usagi-ngc.sqsh listener.sqsh load-generator.sqsh"

# Indices grouped by artifact
A1_IDXS=(0 1 2)
A2_IDXS=(3)
A3_IDXS=(4 5 6 7 8)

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

build_experiments() {
    local idxs=("$@")
    local total=${#idxs[@]}
    local current=0
    local submitted=()

    for idx in "${idxs[@]}"; do
        current=$((current + 1))
        local label="${LABELS[$idx]}"
        local dir="${DIRS[$idx]}"

        dialog --backtitle "$BACKTITLE" \
               --title "Submitting Build Jobs  ($current/$total)" \
               --infobox "\n  $label\n\nSubmitting build job to SLURM..." \
               7 72

        mkdir -p "$dir/build_logs"
        (cd "$dir" && sbatch --parsable -A a-g200 -p normal scripts/build_images.sh)
        submitted+=("$label")
    done

    local msg="\n$total build job(s) submitted to SLURM.\n\n"
    for entry in "${submitted[@]}"; do
        msg+="  \Zb\Z2✔\Zn  $entry\n"
    done
    msg+="\nWait for the build jobs to complete before launching experiments."

    dialog --backtitle "$BACKTITLE" \
           --title "Build Jobs Submitted" \
           --colors \
           --msgbox "$msg" $(( total + 11 )) 76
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
        (cd "$dir" && sbatch --parsable -A a-g200 -p normal script/run_job_kvcache_listener.sh)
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
    --menu "\nSelect action:\n" 18 82 7 \
    "build"  "Build images for selected experiments" \
    "all"    "Launch all experiments  (9 jobs across all artifacts)" \
    "a1"     "\ZbArtifact 1\Zn  —  Trace Replay, Scaling, Poisson Generation" \
    "a2"     "\ZbArtifact 2\Zn  —  Routing Strategies" \
    "a3"     "\ZbArtifact 3\Zn  —  Ablation, ChatAlpaca, Mooncake, Lambda, Scale-up" \
    "custom" "Custom selection  (pick individual experiments)")

clear
[ -z "$CHOICE" ] && { echo "Cancelled."; exit 0; }

# --- Build path ---
if [ "$CHOICE" = "build" ]; then
    RAW=$(pick_experiments "Build Images" "\nSelect experiments to build images for:\n")
    clear
    [ -z "$RAW" ] && { echo "Cancelled."; exit 0; }

    read -ra BUILD_IDXS <<< "$(tags_to_idxs $RAW)"

    if [ ${#BUILD_IDXS[@]} -eq 0 ]; then
        dialog --backtitle "$BACKTITLE" --title "Nothing Selected" \
               --msgbox "\nNo experiments were selected." 7 48
        clear
        exit 0
    fi

    build_experiments "${BUILD_IDXS[@]}"
    exit 0
fi

# --- Launch path: resolve selection ---
case "$CHOICE" in
    all)    SELECTED_IDXS=(0 1 2 3 4 5 6 7 8) ;;
    a1)     SELECTED_IDXS=("${A1_IDXS[@]}") ;;
    a2)     SELECTED_IDXS=("${A2_IDXS[@]}") ;;
    a3)     SELECTED_IDXS=("${A3_IDXS[@]}") ;;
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
