#!/bin/bash

set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
[ $# -ge 1 ] || { sed -n '2,/^[^#]/{/^#/p}' "$0"; exit 2; }
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo (start.sh needs root)" >&2; exit 1; }
PROFILES=$1
shift
ROOT=${CHANNEL_RESULTS:-$HERE/results_channel}
case $ROOT in /*) ;; *) ROOT=$HERE/$ROOT ;; esac
for p in $PROFILES; do
    [ -f "$HERE/channel/$p.conf" ] || { echo "No channel profile channel/$p.conf" >&2; exit 2; }
done
PASSES=1
for a in "$@"; do [ "$a" = --replay-dir ] && PASSES=${CHANNEL_PASSES:-2}; done
CORE=(mysql oai-nrf oai-udr oai-udm oai-ausf oai-amf oai-smf oai-upf)
wait_core() {
    local i c bad
    for i in $(seq 60); do
        bad=
        for c in "${CORE[@]}"; do
            [ "$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)" = healthy ] || bad+=" $c"
        done
        [ -z "$bad" ] && return 0
        echo "[run_channels] waiting for the core:$bad" >&2
        sleep 10
    done
    return 1
}
for pass in $(seq "$PASSES"); do
    for p in $PROFILES; do
        echo "[run_channels] ===== channel $p -> $ROOT/$p (pass $pass/$PASSES)"
        mkdir -p "$ROOT/$p"
        wait_core || echo "[run_channels] core still unhealthy, trying anyway" >&2
        RESULTS_DIR=$ROOT/$p "$HERE/start.sh" --channel "$p" "$@" \
            || echo "[run_channels] channel $p: start.sh exited with $? (continuing with the next profile)" >&2
    done
done
echo "[run_channels] done: $ROOT/{$(echo "$PROFILES" | tr ' ' ',')}"
