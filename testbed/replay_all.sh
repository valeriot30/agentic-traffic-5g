#!/bin/bash
# Replay every trace of an Android-app dataset with start.sh, skipping the ones already done.
#
#   sudo ./replay_all.sh [DATASET_DIR] [MAX_DURATION]      defaults: ~/Dataset, 120 s
#   sudo ./replay_all.sh ~/Dataset 120 --yes               no confirmation prompt
#
# Before starting it prints, per app, the traces done and left (results/replay_done.txt, the same
# resume list start.sh uses), an estimate of the run time, and stops if MAX_DURATION differs from the
# one used by earlier replay sessions (traces of different length would not be comparable).
# Extra environment (UE_MTU, RESULTS_DIR, ...) is passed on to start.sh.
set -euo pipefail
export LC_ALL=C   # decimal points from capinfos/bc whatever the system locale

HERE=$(cd "$(dirname "$0")" && pwd)
RUN_USER=${SUDO_USER:-$USER}
USER_HOME=$(getent passwd "$RUN_USER" | cut -d: -f6)
DATASET=$(realpath "${1:-$USER_HOME/Dataset}")
MAX_DURATION=${2:-120}
YES=0; [ "${3:-}" = --yes ] && YES=1
RESULTS=${RESULTS_DIR:-$HERE/results}
DONE_FILE=$RESULTS/replay_done.txt
OVERHEAD_S=40   # RAN restart, recorder, gaps: measured on the server

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo (start.sh needs root)" >&2; exit 1; }
[ -d "$DATASET" ] || { echo "No such directory: $DATASET" >&2; exit 2; }

# Same max duration as the replay sessions recorded so far.
# (sessions from before the session.json fix wrote "mode": "replay<dir>")
PREVIOUS=$(grep -h '"mode": "replay' "$RESULTS"/*/session.json 2>/dev/null \
    | grep -o '"max_duration": [0-9]*' | awk '{print $2}' | sort -u | tr '\n' ' ' || true)   # none yet: empty
if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$MAX_DURATION " ]; then
    echo "Earlier replay sessions used max_duration: $PREVIOUS- this run: $MAX_DURATION." >&2
    echo "Use the same value, or a new RESULTS_DIR for a separate dataset." >&2
    exit 1
fi

# Traces and their group name, as start.sh derives it from {App}_{Scenario}_{Trace}_Final.pcap.
declare -A TOTAL LEFT
N_TOTAL=0 N_LEFT=0 LEFT_S=0
while IFS= read -r -d '' pcap; do
    name=$(basename "$pcap")
    if [[ $name =~ ^(.+)_([A-Za-z])_([0-9]+)_Final\.pcap(ng)?$ ]]; then
        app=${BASH_REMATCH[1]} group="${BASH_REMATCH[1]}_${BASH_REMATCH[2]}_${BASH_REMATCH[3]}"
    else
        app=$(basename "$(dirname "$pcap")") group="${app}_-_${name%.*}"
    fi
    app=${app//,/_} group=${group//,/_}
    TOTAL[$app]=$(( ${TOTAL[$app]:-0} + 1 )); N_TOTAL=$((N_TOTAL + 1))
    if ! grep -qxF "$group" "$DONE_FILE" 2>/dev/null; then
        LEFT[$app]=$(( ${LEFT[$app]:-0} + 1 )); N_LEFT=$((N_LEFT + 1))
        dur=$(capinfos -u -T -r "$pcap" 2>/dev/null | cut -f2 | cut -d. -f1 || true)   # empty for JSON: MAX_DURATION
        dur=${dur:-$MAX_DURATION}
        [ "$MAX_DURATION" -gt 0 ] && [ "$dur" -gt "$MAX_DURATION" ] && dur=$MAX_DURATION
        LEFT_S=$((LEFT_S + dur + OVERHEAD_S))
    fi
done < <(find "$DATASET" -type f \( -iname '*.pcap' -o -iname '*.pcapng' -o -iname '*mirage*.json' \) -print0)

[ "$N_TOTAL" -gt 0 ] || { echo "No pcaps under $DATASET (archives must be extracted first)" >&2; exit 1; }
printf '%-32s %6s %6s\n' app traces left
while IFS= read -r app; do
    printf '%-32s %6d %6d\n' "$app" "${TOTAL[$app]}" "${LEFT[$app]:-0}"
done < <(printf '%s\n' "${!TOTAL[@]}" | sort)
printf '\n%d apps, %d traces, %d left: about %.1f h at max_duration %s s\n' \
    "${#TOTAL[@]}" "$N_TOTAL" "$N_LEFT" "$(echo "$LEFT_S / 3600" | bc -l)" "$MAX_DURATION"
[ "$N_LEFT" -gt 0 ] || { echo "Nothing left to replay."; exit 0; }
in_tmux() {  # $TMUX does not survive sudo: look for a tmux among the ancestors instead
    local pid=$$
    while [ "$pid" -gt 1 ]; do
        [[ $(ps -o comm= -p "$pid") == tmux* ]] && return 0
        pid=$(ps -o ppid= -p "$pid" | tr -d ' ')
    done
    return 1
}
in_tmux || echo "WARNING: not inside tmux: the run stops if this terminal or the SSH session closes."

if [ "$YES" -eq 0 ]; then
    read -r -p "Start? [y/N] " answer
    [[ $answer =~ ^[yY]$ ]] || exit 0
fi
cd "$HERE"
exec ./start.sh --replay-dir "$DATASET" --max-duration "$MAX_DURATION" --mac-kpm
