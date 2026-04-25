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

# Indices grouped by artifact
A1_IDXS=(0 1 2)
A2_IDXS=(3)
A3_IDXS=(4 5 6 7 8)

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

# Main menu
CHOICE=$(dialog --stdout \
    --backtitle "$BACKTITLE" \
    --title "Experiment Launcher" \
    --colors \
    --menu "\nSelect which experiments to submit to SLURM:\n" 17 82 6 \
    "all"    "All experiments  (9 jobs across all artifacts)" \
    "a1"     "\ZbArtifact 1\Zn  —  Trace Replay, Scaling, Poisson Generation" \
    "a2"     "\ZbArtifact 2\Zn  —  Routing Strategies" \
    "a3"     "\ZbArtifact 3\Zn  —  Ablation, ChatAlpaca, Mooncake, Lambda, Scale-up" \
    "custom" "Custom selection  (pick individual experiments)")

clear
[ -z "$CHOICE" ] && { echo "Cancelled."; exit 0; }

case "$CHOICE" in
    all)    SELECTED_IDXS=(0 1 2 3 4 5 6 7 8) ;;
    a1)     SELECTED_IDXS=("${A1_IDXS[@]}") ;;
    a2)     SELECTED_IDXS=("${A2_IDXS[@]}") ;;
    a3)     SELECTED_IDXS=("${A3_IDXS[@]}") ;;
    custom)
        CHECKLIST_ITEMS=()
        for i in "${!TAGS[@]}"; do
            CHECKLIST_ITEMS+=("${TAGS[$i]}" "${LABELS[$i]}" "on")
        done

        RAW=$(dialog --stdout \
            --backtitle "$BACKTITLE" \
            --title "Custom Selection" \
            --checklist "\nUse SPACE to toggle, ENTER to confirm:\n" \
            22 82 13 \
            "${CHECKLIST_ITEMS[@]}")
        clear
        [ -z "$RAW" ] && { echo "Cancelled."; exit 0; }

        SELECTED_IDXS=()
        for tag in $RAW; do
            for i in "${!TAGS[@]}"; do
                if [ "${TAGS[$i]}" = "$tag" ]; then
                    SELECTED_IDXS+=("$i")
                    break
                fi
            done
        done
        ;;
esac

if [ ${#SELECTED_IDXS[@]} -eq 0 ]; then
    dialog --backtitle "$BACKTITLE" --title "Nothing Selected" \
           --msgbox "\nNo experiments were selected." 7 48
    clear
    exit 0
fi

confirm_and_launch "${SELECTED_IDXS[@]}"
