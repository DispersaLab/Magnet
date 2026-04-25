#!/bin/bash

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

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
    "Artifact 1 — Trace Replay"
    "Artifact 1 — Scaling"
    "Artifact 1 — Poisson Generation"
    "Artifact 2 — Routing Strategies"
    "Artifact 3 — Ablation"
    "Artifact 3 — Comparison ChatAlpaca"
    "Artifact 3 — Comparison Mooncake"
    "Artifact 3 — Lambda"
    "Artifact 3 — Scale Up"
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
    local tag="${TAGS[$idx]}"
    local label="${LABELS[$idx]}"
    local dir="${DIRS[$idx]}"
    local type="${TYPES[$idx]}"

    echo ">>> Launching: $label"
    if [ "$type" = "sbatch" ]; then
        (cd "$dir" && sbatch --parsable -A a-g200 -p normal script/run_job_kvcache_listener.sh)
    else
        (cd "$dir" && bash scripts/launch_experiments.sh)
    fi
    echo ">>> Done: $label"
}

launch_set() {
    local idxs=("$@")
    for idx in "${idxs[@]}"; do
        run_experiment "$idx"
    done
}

confirm_and_launch() {
    local idxs=("$@")
    local msg="The following experiments will be submitted to SLURM:\n\n"
    for idx in "${idxs[@]}"; do
        msg+="  • ${LABELS[$idx]}\n"
    done
    msg+="\nProceed?"

    dialog --yesno "$msg" 20 60
    local rc=$?
    clear
    if [ $rc -ne 0 ]; then
        echo "Aborted."
        exit 0
    fi
    launch_set "${idxs[@]}"
}

# Build checklist items for custom selection
build_checklist() {
    local items=()
    for i in "${!TAGS[@]}"; do
        items+=("${TAGS[$i]}" "${LABELS[$i]}" "on")
    done
    echo "${items[@]}"
}

# Main menu
CHOICE=$(dialog --stdout --menu "Select experiments to launch:" 18 60 6 \
    "all"      "All experiments" \
    "a1"       "Artifact 1 only  (trace-replay, scaling, poisson)" \
    "a2"       "Artifact 2 only  (routing-strategies)" \
    "a3"       "Artifact 3 only  (ablation, chatalpaca, mooncake, lambda, scale-up)" \
    "custom"   "Custom selection")

clear
[ -z "$CHOICE" ] && { echo "Cancelled."; exit 0; }

case "$CHOICE" in
    all)
        SELECTED_IDXS=(0 1 2 3 4 5 6 7 8)
        ;;
    a1)
        SELECTED_IDXS=("${A1_IDXS[@]}")
        ;;
    a2)
        SELECTED_IDXS=("${A2_IDXS[@]}")
        ;;
    a3)
        SELECTED_IDXS=("${A3_IDXS[@]}")
        ;;
    custom)
        CHECKLIST_ITEMS=($(build_checklist))
        RAW=$(dialog --stdout --checklist "Select experiments:" 22 70 12 "${CHECKLIST_ITEMS[@]}")
        clear
        [ -z "$RAW" ] && { echo "Cancelled."; exit 0; }

        # Map selected tags back to indices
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
    echo "No experiments selected."
    exit 0
fi

confirm_and_launch "${SELECTED_IDXS[@]}"
