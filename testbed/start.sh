#!/bin/bash
# Start gNB + UE (rfsim) and run GAIA tasks with the agent, or replay traces, capturing at the gNB.
#
#   sudo ./start.sh [--split validation|test] [--first N] [--count N] [--level 1|2|3|all] [--mac-kpm] [--channel PROFILE]
#   sudo ./start.sh --replay-dir DIR [--max-duration S] [--mac-kpm] [--channel PROFILE] [--background-dir BGDIR]
#
# Other options: --question, --proxy, --reuse-ran, --no-ue-pcap, --gap, --remote-llm/--remote-key, --apps,
# --dapp-model, --restart-ran, --background. See README.md.
{
set -eEuo pipefail
trap 'echo "[start.sh] line $LINENO: \"$BASH_COMMAND\" failed (exit $?)" >&2' ERR

HERE=$(cd "$(dirname "$0")" && pwd)
OAI_BUILD=${OAI_BUILD:-$HERE/../../openairinterface5g/cmake_targets/ran_build/build}
OAI_CONF=$OAI_BUILD/../../../targets/PROJECTS/GENERIC-NR-5GC/CONF
GNB_CONF=${GNB_CONF:-$OAI_CONF/gnb.sa.band78.fr1.106PRB.usrpb210.conf}
UE_CONF=${UE_CONF:-$OAI_CONF/ue.conf}
UE_IMSI=${UE_IMSI:-001010000000001}   # subscriber in oai-cn5g/database/oai_db.sql
GNB_EXTRA_ARGS=${GNB_EXTRA_ARGS:-}
if [ "${OAI_RT:-0}" = 1 ]; then RAN_PRIV=(); else RAN_PRIV=(setpriv --inh-caps=-sys_nice --bounding-set=-sys_nice); fi
UE_IF=oaitun_ue1
NETNS=ue1
DNS_SERVER=${DNS_SERVER:-8.8.8.8}
N3_IF=oai-cn5g
OPT_PORT=9999
GNB_N3_IP=192.168.70.129
LLM_IP=192.168.70.140
LLM_PORT=11434
PROXY_IP=192.168.70.141
LLM_MODEL=${LLM_MODEL:-qwen3-vl:30b-a3b-instruct}
REMOTE_LLM= REMOTE_KEY=
REMOTE_LLM_TARGET=${REMOTE_LLM_TARGET:-192.168.70.140:11434}
PROXY_URL=
MAX_STEPS=${MAX_STEPS:-10}
VISION=${VISION:-0}
# 1440 + 58 bytes of Eth/IP/UDP/GTP-U fit the 1500-byte N3 bridge: no fragmentation on N3.
UE_MTU=${UE_MTU:-1440}
DN_CONTAINER=oai-ext-dn
DN_IP=192.168.70.135
REPLAY_MODE=${REPLAY_MODE:-abs}
DAPP_DIR=${DAPP_DIR:-$HERE/../../dApp-library}
ML_DIR=${ML_DIR:-$HERE/../ml}   # for --dapp-model
DAPP_PYTHON=${DAPP_PYTHON:-$DAPP_DIR/venv/bin/python}
DAPP_STRIDE=${DAPP_STRIDE:-1} DAPP_MODEL=
CHANNEL= CHANNEL_CONF=

FIRST=0 COUNT=1 SPLIT=validation LEVEL=1 QUESTION= REUSE_RAN=0 UE_PCAP=1 GAP=5
REPLAY_DIR= REPLAY_APPS= MAX_DURATION=300 MAC_KPM=0 RESTART_RAN=1
BACKGROUND=() BG_LEAD=${BG_LEAD:-10} BG_DIR= BG_LEAD_REPLAY=${BG_LEAD_REPLAY:-5}
ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
    case $1 in
        --first) FIRST=$2; shift ;;
        --count) COUNT=$2; shift ;;
        --split) SPLIT=$2; shift ;;
        --level) LEVEL=$2; shift ;;
        --question) QUESTION=$2; shift ;;
        --proxy) PROXY_URL=http://$PROXY_IP:8080 ;;
        --reuse-ran) REUSE_RAN=1 ;;
        --no-ue-pcap) UE_PCAP=0 ;;
        --gap) GAP=$2; shift ;;
        --remote-llm) REMOTE_LLM=$2; shift ;;
        --remote-key) REMOTE_KEY=$2; shift ;;
        --replay-dir) REPLAY_DIR=$(realpath "$2"); shift ;;
        --apps) REPLAY_APPS=$2; shift ;;
        --max-duration) MAX_DURATION=$2; shift ;;
        --mac-kpm) MAC_KPM=1 ;;
        --dapp-model) DAPP_MODEL=$(realpath "$2"); MAC_KPM=1; shift ;;
        --restart-ran) RESTART_RAN=$2; shift ;;
        --channel)
            if [ -f "$2" ]; then CHANNEL_CONF=$(realpath "$2"); else CHANNEL_CONF=$HERE/channel/$2.conf; fi
            [ -f "$CHANNEL_CONF" ] || { echo "No channel profile $2 (channel/*.conf: $(ls "$HERE/channel" 2>/dev/null | sed -n 's/\.conf$//p' | tr '\n' ' '))" >&2; exit 2; }
            CHANNEL=$(basename "$CHANNEL_CONF" .conf); shift ;;
        --background) [ -f "$2" ] || { echo "No such trace: $2" >&2; exit 2; }; BACKGROUND+=("$(realpath "$2")"); shift ;;
        --background-dir) BG_DIR=$(realpath "$2"); shift ;;
        -h|--help) sed -n '2,/^[^#]/{/^#/p}' "$0"; exit 0 ;;
        *) echo "Unknown option $1" >&2; exit 2 ;;
    esac
    shift
done
[ "$LEVEL" = all ] && LEVEL=
if [ -n "$REMOTE_LLM" ]; then
    LLM_PORT=11435
    [ -n "$REMOTE_KEY" ] && REMOTE_KEY=$(realpath "$REMOTE_KEY")
fi
LLM_URL=http://$LLM_IP:$LLM_PORT/v1
MODE=agent
if [ -n "$REPLAY_DIR" ]; then
    MODE=replay
    [ -d "$REPLAY_DIR" ] || { echo "No such directory: $REPLAY_DIR" >&2; exit 2; }
    REPLAY_DATASET=${REPLAY_DATASET:-$(basename "$REPLAY_DIR")}
fi
[ "$REUSE_RAN" -eq 1 ] && RESTART_RAN=0
if [ -n "$CHANNEL" ] && [ "$REUSE_RAN" -eq 1 ]; then
    echo "--channel needs our own gNB/UE: not with --reuse-ran" >&2; exit 2
fi
if [ ${#BACKGROUND[@]} -gt 0 ] && [ -n "$REPLAY_DIR" ]; then
    echo "--background is for agent runs, not with --replay-dir (per-trace backgrounds: --background-dir)" >&2; exit 2
fi
if [ -n "$BG_DIR" ]; then
    [ -n "$REPLAY_DIR" ] || { echo "--background-dir is for replay mode (--replay-dir)" >&2; exit 2; }
    [ -d "$BG_DIR" ] || { echo "No such directory: $BG_DIR" >&2; exit 2; }
    case $BG_DIR/ in "$REPLAY_DIR"/*)
        echo "--background-dir must be outside --replay-dir (its pcaps would be replayed as traces)" >&2; exit 2 ;;
    esac
fi

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo (gNB, UE, netns and tcpdump need root)" >&2; exit 1; }
# no suspend or idle sleep during the run
if [ -z "${AGENT_INHIBITED:-}" ] && command -v systemd-inhibit >/dev/null; then
    AGENT_INHIBITED=1 exec systemd-inhibit --what=sleep:idle:handle-lid-switch --who=agent_gaia \
        --why="5G agent traffic capture" --mode=block "$0" "${ORIG_ARGS[@]}"
fi
RUN_USER=${SUDO_USER:-root}
as_user() { sudo -u "$RUN_USER" -H "$@"; }
in_ue() { ip netns exec "$NETNS" "$@"; }

SESSION=$(date +%Y%m%d-%H%M%S)
RESULTS_ROOT=${RESULTS_DIR:-$HERE/results}
OUT=$RESULTS_ROOT/$SESSION
mkdir -p "$OUT"
chown "$RUN_USER": "$OUT" "$(dirname "$OUT")"
RAN_LOGS=$(mktemp -d /tmp/agent-ran.XXXXXX)
log() { echo "[$(date +%T)] $*" | tee -a "$OUT/session.log"; }

GNB_PID= UE_PID= SETUP_PID= CONTROL_DIR= NETNS_MOVED=0 UE_IP= UE_PREFIX= UE_MTU_ORIG=
REPLAY_SERVER_PID= MAC_KPM_PID= MAC_KPM_OUT= EXTRACT_DIR=
TCPDUMP_PIDS=() BG_SERVER_PIDS=() BG_CLIENT_PIDS=() BG_RUN_DIR=

stop_captures() {
    for pid in "${TCPDUMP_PIDS[@]}"; do kill -INT "$pid" 2>/dev/null || true; done
    for pid in "${TCPDUMP_PIDS[@]}"; do wait "$pid" 2>/dev/null || true; done
    TCPDUMP_PIDS=()
}

start_mac_kpm() {
    MAC_KPM_OUT=$1
    local mode=()
    [ -n "$DAPP_MODEL" ] && mode=(--mode deploy --model "$DAPP_MODEL" --agent-gaia "$ML_DIR" --stride "$DAPP_STRIDE")
    as_user "$DAPP_PYTHON" -u "$DAPP_DIR/examples/mac_kpm_recorder.py" "${mode[@]}" --out "$1" < /dev/null > "$1/mac_kpm.log" 2>&1 &
    MAC_KPM_PID=$!
    wait_for "grep -q 'recording to' '$1/mac_kpm.log'" "$MAC_KPM_PID" 30 "MAC-KPM recorder (see $1/mac_kpm.log)"
}

stop_mac_kpm() {
    [ -n "$MAC_KPM_PID" ] || return 0
    local pattern="^$DAPP_PYTHON -u $DAPP_DIR/examples/mac_kpm_recorder.py .*--out $MAC_KPM_OUT\$"
    pkill -INT -f -- "$pattern" 2>/dev/null || true
    for _ in $(seq 1 150); do kill -0 "$MAC_KPM_PID" 2>/dev/null || break; sleep 0.1; done
    pkill -KILL -f -- "mac_kpm_recorder.py .*--out $MAC_KPM_OUT" 2>/dev/null || true
    wait "$MAC_KPM_PID" 2>/dev/null || true
    MAC_KPM_PID= MAC_KPM_OUT=
}

start_background() {
    local i
    BG_CLIENT_PIDS=() BG_RUN_DIR=$1
    for i in "${!BACKGROUND[@]}"; do
        in_ue sudo -u "$RUN_USER" -H "$PYTHON" -u "$HERE/replay.py" client "${BACKGROUND[$i]}" \
            --mode abs --server "$DN_IP" --port-offset $((10 * (i + 1))) --duration 0 --max-ip-len "$UE_MTU" \
            --log "$1/background_$i.jsonl" < /dev/null > "$1/background_$i.log" 2>&1 &
        BG_CLIENT_PIDS+=($!)
    done
}

stop_background() {
    [ ${#BG_CLIENT_PIDS[@]} -gt 0 ] || return 0
    pkill -TERM -f -- "replay.py client .* --log $BG_RUN_DIR/background_" 2>/dev/null || true
    local pid
    for pid in "${BG_CLIENT_PIDS[@]}"; do
        for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
    BG_CLIENT_PIDS=() BG_RUN_DIR=
}

cleanup() {
    stop_background
    stop_captures
    stop_mac_kpm
    if [ -n "$REPLAY_SERVER_PID" ]; then kill "$REPLAY_SERVER_PID" 2>/dev/null || true; wait "$REPLAY_SERVER_PID" 2>/dev/null || true; fi
    for pid in "${BG_SERVER_PIDS[@]}"; do kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; done
    [ -n "$EXTRACT_DIR" ] && rm -rf "$EXTRACT_DIR"
    if [ -n "$CONTROL_DIR" ]; then
        pkill -TERM -f -- "set_up.py .*$CONTROL_DIR" 2>/dev/null || true
    fi
    if [ -n "$SETUP_PID" ]; then kill "$SETUP_PID" 2>/dev/null || true; wait "$SETUP_PID" 2>/dev/null || true; fi
    [ -n "$CONTROL_DIR" ] && rm -rf "$CONTROL_DIR"
    declare -F stop_ran >/dev/null && stop_ran
    if [ -n "$REMOTE_LLM" ]; then
        pkill -TERM -f -- "ssh -N .*0.0.0.0:$LLM_PORT:" 2>/dev/null || true
    fi
    rm -rf "$RAN_LOGS"
    chown -R "$RUN_USER": "$OUT" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

wait_for() {
    local check=$1 pid=$2 timeout=$3 what=$4
    for _ in $(seq 1 $((timeout * 10))); do
        eval "$check" && return 0
        if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
            log "ERROR: $what: process exited"; return 1
        fi
        sleep 0.1
    done
    log "ERROR: timeout waiting for $what"; return 1
}

ran_failed() {
    for f in "$RAN_LOGS"/*.log; do [ -f "$f" ] && { echo "--- $f" >&2; tail -20 "$f" >&2; }; done
    exit 1
}

# ---------------------------------------------------------------- pre-checks
CORE=(mysql oai-nrf oai-udr oai-udm oai-ausf oai-amf oai-smf oai-upf); [ -z "$REPLAY_DIR" ] && CORE+=(llm-net)
for c in "${CORE[@]}"; do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)" = healthy ] \
        || { echo "Core container $c is not healthy (still starting? docker compose -f oai-cn5g/docker-compose.yaml ps)" >&2; exit 1; }
done
wait_core() {
    local deadline=$((SECONDS + $1)) c bad
    while :; do
        bad=
        for c in "${CORE[@]}"; do
            [ "$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)" = healthy ] || bad+=" $c"
        done
        [ -z "$bad" ] && return 0
        [ $SECONDS -ge $deadline ] && { log "core not healthy:$bad"; return 1; }
        log "waiting for the core:$bad"
        sleep 10
    done
}
LOCAL_LLM=llm; [ -n "$REMOTE_LLM" ] || [ -n "$REPLAY_DIR" ] && LOCAL_LLM=
DN=; { [ -n "$REPLAY_DIR" ] || [ ${#BACKGROUND[@]} -gt 0 ]; } && DN=$DN_CONTAINER
for c in $LOCAL_LLM ${PROXY_URL:+proxy} $DN; do
    [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = true ] \
        || { echo "Container $c is not running" >&2; exit 1; }
done
if ip netns list | grep -qw "$NETNS" && [ "$REUSE_RAN" -eq 0 ]; then
    echo "Network namespace $NETNS already exists (stale run?): ip netns del $NETNS" >&2; exit 1
fi
if [ -n "$REMOTE_LLM" ]; then
    LLM_NS_PID=$(docker inspect -f '{{.State.Pid}}' llm-net)
    log "SSH tunnel: $LLM_IP:$LLM_PORT (llm-net) -> $REMOTE_LLM -> $REMOTE_LLM_TARGET"
    nsenter -t "$LLM_NS_PID" -n sudo -u "$RUN_USER" -H ssh -N ${REMOTE_KEY:+-i "$REMOTE_KEY"} \
        -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o StrictHostKeyChecking=accept-new \
        -L "0.0.0.0:$LLM_PORT:$REMOTE_LLM_TARGET" "$REMOTE_LLM" > "$OUT/ssh_tunnel.log" 2>&1 &
    wait_for "curl -sf --max-time 3 http://$LLM_IP:$LLM_PORT/v1/models >/dev/null" "$!" 60 \
        "SSH tunnel to $REMOTE_LLM (see $OUT/ssh_tunnel.log)" || exit 1
fi
if [ -n "$REPLAY_DIR" ] || [ ${#BACKGROUND[@]} -gt 0 ]; then
    command -v tshark >/dev/null || { echo "Replay needs tshark (replay.py reads the pcaps with it)" >&2; exit 1; }
fi
if [ "$MAC_KPM" -eq 1 ]; then
    [ -x "$DAPP_PYTHON" ] && [ -f "$DAPP_DIR/examples/mac_kpm_recorder.py" ] \
        || { echo "--mac-kpm needs DAPP_DIR=$DAPP_DIR with venv (DAPP_PYTHON=$DAPP_PYTHON)" >&2; exit 1; }
    if [ -n "$DAPP_MODEL" ]; then
        [ -f "$DAPP_MODEL/meta.json" ] || { echo "--dapp-model: no meta.json in $DAPP_MODEL (export_detector.py)" >&2; exit 1; }
        as_user env PYTHONPATH="$ML_DIR" "$DAPP_PYTHON" -c "import mac_kpm_detector as d; d.Detector('$DAPP_MODEL')" \
            || { echo "--dapp-model: the detector does not load with $DAPP_PYTHON (see above)" >&2; exit 1; }
    fi
fi
UV=${UV:-$(getent passwd "$RUN_USER" | cut -d: -f6)/.local/bin/uv}
[ -x "$UV" ] || UV=$(command -v uv) \
    || { echo "uv not found: curl -LsSf https://astral.sh/uv/install.sh | sh (as $RUN_USER)" >&2; exit 1; }
log "Syncing Python environment"
as_user "$UV" sync --project "$HERE" --quiet
PYTHON=$HERE/.venv/bin/python

# ---------------------------------------------------------------- gNB + UE
start_ran() {
    if [ "$REUSE_RAN" -eq 1 ]; then
        log "Reusing running gNB/UE"
    else
        if pgrep -x nr-softmodem >/dev/null || pgrep -x nr-uesoftmodem >/dev/null; then
            echo "A gNB/UE is already running: stop it or use --reuse-ran" >&2; exit 1
        fi
        # --channel: configs with the channel profile included
        local gnb_conf=$GNB_CONF ue_conf=$UE_CONF chan_args=()
        if [ -n "$CHANNEL_CONF" ]; then
            cp "$CHANNEL_CONF" "$RAN_LOGS/channelmod_profile.conf"
            { cat "$GNB_CONF"; printf '\n@include "channelmod_profile.conf"\n'; } > "$RAN_LOGS/gnb_channel.conf"
            { sed '/^[[:space:]]*@include.*channelmod/d' "$UE_CONF"; printf '\n@include "channelmod_profile.conf"\n'; } \
                > "$RAN_LOGS/ue_channel.conf"
            gnb_conf=$RAN_LOGS/gnb_channel.conf ue_conf=$RAN_LOGS/ue_channel.conf
            chan_args=(--rfsimulator.[0].options chanmod)
        fi
        cd "$OAI_BUILD"
        E3_ARGS=(); [ "$MAC_KPM" -eq 1 ] && E3_ARGS=(--E3Configuration.link zmq --E3Configuration.transport ipc)
        log "Starting gNB (MAC trace to 127.0.0.1:$OPT_PORT${E3_ARGS:+, E3 for MAC-KPM}${CHANNEL:+, channel $CHANNEL})"
        # shellcheck disable=SC2086
        "${RAN_PRIV[@]}" ./nr-softmodem -O "$gnb_conf" --gNBs.[0].min_rxtxtime 6 --rfsim "${chan_args[@]}" \
            --opt.type wireshark --opt.ip 127.0.0.1 "${E3_ARGS[@]}" $GNB_EXTRA_ARGS < /dev/null > "$RAN_LOGS/gnb.log" 2>&1 &
        GNB_PID=$!
        cd "$HERE"
        wait_for "grep -q 'Received NGSetupResponse' '$RAN_LOGS/gnb.log'" "$GNB_PID" 60 "gNB NG setup" || return 1
        log "Starting UE"
        cd "$OAI_BUILD"
        "${RAN_PRIV[@]}" ./nr-uesoftmodem -r 106 --numerology 1 --band 78 -C 3619200000 -O "$ue_conf" --uicc0.imsi "$UE_IMSI" --rfsim \
            "${chan_args[@]}" < /dev/null > "$RAN_LOGS/ue.log" 2>&1 &
        UE_PID=$!
        cd "$HERE"
        wait_for "ip -4 addr show $UE_IF 2>/dev/null | grep -q inet" "$UE_PID" 120 "UE PDU session ($UE_IF)" || return 1
    fi
    setup_netns
}

setup_netns() {
    if ip netns list | grep -qw "$NETNS" && in_ue ip link show "$UE_IF" >/dev/null 2>&1; then
        log "Reusing namespace $NETNS"
    else
        ip -4 addr show "$UE_IF" 2>/dev/null | grep -q inet || { log "ERROR: $UE_IF has no IPv4 address"; return 1; }
        read -r UE_IP UE_PREFIX < <(ip -4 -o addr show "$UE_IF" | awk '{split($4, a, "/"); print a[1], a[2]}')
        UE_MTU_ORIG=$(cat "/sys/class/net/$UE_IF/mtu")
        ip netns del "$NETNS" 2>/dev/null || true
        ip netns add "$NETNS"
        NETNS_MOVED=1
        ip link set "$UE_IF" netns "$NETNS"
        in_ue ip link set lo up
        in_ue ip addr add "$UE_IP/$UE_PREFIX" dev "$UE_IF"
        in_ue ip link set "$UE_IF" mtu "$UE_MTU" up
        in_ue ip route add default dev "$UE_IF"
        # plain DNS through the UE, without systemd-resolved
        mkdir -p "/etc/netns/$NETNS"
        echo "nameserver $DNS_SERVER" > "/etc/netns/$NETNS/resolv.conf"
        sed -E 's/^hosts:.*/hosts:          files dns/' /etc/nsswitch.conf > "/etc/netns/$NETNS/nsswitch.conf"
    fi
    UE_IP=$(in_ue ip -4 -o addr show "$UE_IF" | awk '{print $4}' | cut -d/ -f1)
    log "UE up: $UE_IF $UE_IP in netns $NETNS (default route via the RAN)"
}

stop_ran() {
    if [ "$NETNS_MOVED" -eq 1 ] && [ "$REUSE_RAN" -eq 1 ]; then
        in_ue ip link set "$UE_IF" netns 1 2>/dev/null || true
        ip addr add "$UE_IP/$UE_PREFIX" dev "$UE_IF" 2>/dev/null || true
        ip link set "$UE_IF" mtu "$UE_MTU_ORIG" up 2>/dev/null || true
    fi
    for pid in $UE_PID $GNB_PID; do
        kill -INT "$pid" 2>/dev/null || true
        for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
    UE_PID= GNB_PID=
    if [ "$NETNS_MOVED" -eq 1 ]; then
        ip netns del "$NETNS" 2>/dev/null || true
        rm -rf "/etc/netns/$NETNS"
        NETNS_MOVED=0
    fi
}

ran_healthy() {
    local target=$LLM_IP i
    [ -n "$REPLAY_DIR" ] && target=$DN_IP
    if [ "$REUSE_RAN" -eq 0 ]; then
        kill -0 "$GNB_PID" 2>/dev/null || { log "health: gNB process exited"; return 1; }
        kill -0 "$UE_PID" 2>/dev/null || { log "health: UE process exited"; return 1; }
    fi
    for i in $(seq 1 15); do
        in_ue ping -c 1 -W 1 "$target" >/dev/null 2>&1 && return 0
    done
    log "health: $target unreachable via $UE_IF: $(in_ue ping -c 1 -W 1 "$target" 2>&1 | tail -2 | tr '\n' ' ')"
    log "health: $(in_ue ip -br addr show "$UE_IF" 2>&1); route: $(in_ue ip route 2>&1 | tr '\n' ' ')"
    return 1
}

restart_ran() {
    local attempt
    for attempt in 1 2 3; do
        stop_ran
        sleep 3
        wait_core 300 || continue
        if start_ran && ran_healthy; then return 0; fi
        log "RAN restart attempt $attempt failed"
    done
    return 1
}

RAN_RUNS=0
ran_cycle() {
    local need=0
    [ "$RESTART_RAN" -gt 0 ] && [ "$RAN_RUNS" -ge "$RESTART_RAN" ] && need=1
    if [ "$need" -eq 0 ] && ! ran_healthy; then
        log "RAN unhealthy before $1"
        [ "$REUSE_RAN" -eq 1 ] && { log "ERROR: --reuse-ran: restart gNB/UE yourself, then rerun"; exit 1; }
        need=1
    fi
    if [ "$need" -eq 1 ]; then
        log "Restarting gNB + UE for $1"
        restart_ran || { log "ERROR: cannot restart the RAN; rerun later"; ran_failed; }
        RAN_RUNS=0
    fi
    RAN_RUNS=$((RAN_RUNS + 1))
}

keep_ran_logs() {
    if [ "$REUSE_RAN" -eq 0 ] && [ "$RESTART_RAN" -eq 1 ]; then
        gzip -c "$RAN_LOGS/gnb.log" > "$1/gnb.log.gz"; gzip -c "$RAN_LOGS/ue.log" > "$1/ue.log.gz"
    fi
}

if [ "$REUSE_RAN" -eq 1 ]; then
    start_ran || ran_failed
elif ! { start_ran && ran_healthy; }; then
    # the first attach can fail: two more attempts
    log "First RAN start failed: restarting"
    restart_ran || ran_failed
fi

if [ -n "$REPLAY_DIR" ]; then
    DN_PID=$(docker inspect -f '{{.State.Pid}}' "$DN_CONTAINER")
    pkill -f -- "[r]eplay.py server" 2>/dev/null && { log "Stopped a stale replay server"; sleep 1; } || true
    nsenter -t "$DN_PID" -n "$PYTHON" -u "$HERE/replay.py" server < /dev/null > "$OUT/replay_server.log" 2>&1 &
    REPLAY_SERVER_PID=$!
    wait_for "nsenter -t $DN_PID -n ss -ltn | grep -q ':5300 '" "$REPLAY_SERVER_PID" 10 "replay server in $DN_CONTAINER" || exit 1
    in_ue ping -c 3 -W 2 "$DN_IP" >/dev/null || { log "ERROR: $DN_IP unreachable via UE"; exit 1; }
    log "Replay server up in $DN_CONTAINER ($DN_IP)"
else  # agent
in_ue curl -sf --max-time 20 "http://$LLM_IP:$LLM_PORT/v1/models" >/dev/null || { log "ERROR: LLM unreachable via UE"; exit 1; }
if [ -n "$PROXY_URL" ]; then
    in_ue curl -sf --max-time 30 -o /dev/null -x "$PROXY_URL" https://duckduckgo.com || log "WARNING: Internet via proxy failed"
else
    in_ue curl -sf --max-time 30 -o /dev/null https://duckduckgo.com \
        || log "WARNING: Internet via UE failed (UPF enable_snat? DNS $DNS_SERVER?)"
fi
log "Warming up $LLM_MODEL"
LLM_BASE=http://$LLM_IP:$LLM_PORT
if curl -sf --max-time 5 "$LLM_BASE/api/version" >/dev/null; then
    # ollama: load the model with no expiry, read its context
    curl -sf --max-time 600 "$LLM_BASE/api/generate" \
        -d "{\"model\":\"$LLM_MODEL\",\"keep_alive\":-1}" >/dev/null || { log "ERROR: cannot load $LLM_MODEL"; exit 1; }
    CTX=$(curl -sf --max-time 10 "$LLM_BASE/api/ps" | python3 -c '
import json, sys
print(next((m.get("context_length", 0) for m in json.load(sys.stdin)["models"] if m["name"] == sys.argv[1]), 0))' "$LLM_MODEL" || true)
else
    # llama-server or another OpenAI-compatible server
    curl -sf --max-time 600 "$LLM_BASE/v1/chat/completions" -H 'Content-Type: application/json' \
        -d "{\"model\":\"$LLM_MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],\"max_tokens\":1}" \
        >/dev/null || { log "ERROR: $LLM_BASE/v1/chat/completions failed"; exit 1; }
    CTX=$(curl -sf --max-time 10 "$LLM_BASE/props" | python3 -c '
import json, sys
p = json.load(sys.stdin)
print(p.get("n_ctx") or p.get("default_generation_settings", {}).get("n_ctx", 0))' || true)
fi
[ "${CTX:-0}" -ge 16384 ] || log "WARNING: LLM context is ${CTX:-?} tokens: agent prompts will be truncated"
log "LLM context: ${CTX:-?} tokens"
fi  # agent

if [ ${#BACKGROUND[@]} -gt 0 ] || [ -n "$BG_DIR" ]; then
    DN_PID=$(docker inspect -f '{{.State.Pid}}' "$DN_CONTAINER")
    [ -z "$BG_DIR" ] && { pkill -f -- "[r]eplay.py server" 2>/dev/null && { log "Stopped a stale replay server"; sleep 1; } || true; }
    N_BG=${#BACKGROUND[@]}; [ -n "$BG_DIR" ] && N_BG=1
    for i in $(seq 0 $((N_BG - 1))); do
        off=$((10 * (i + 1)))
        nsenter -t "$DN_PID" -n "$PYTHON" -u "$HERE/replay.py" server --port-offset "$off" \
            < /dev/null > "$OUT/background_server_$i.log" 2>&1 &
        BG_SERVER_PIDS+=($!)
        wait_for "nsenter -t $DN_PID -n ss -ltn | grep -q ':$((5300 + off)) '" "$!" 10 "background replay server $i" || exit 1
    done
    in_ue ping -c 3 -W 2 "$DN_IP" >/dev/null || { log "ERROR: $DN_IP unreachable via UE"; exit 1; }
    if [ -n "$BG_DIR" ]; then
        log "Background: one per trace from $BG_DIR, server up in $DN_CONTAINER, lead ${BG_LEAD_REPLAY}s"
    else
        log "Background: ${#BACKGROUND[@]} traces, servers up in $DN_CONTAINER, lead ${BG_LEAD}s: ${BACKGROUND[*]}"
    fi
fi
BG_JSON=$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "${BACKGROUND[@]}")
GENERATION=live; [ ${#BACKGROUND[@]} -gt 0 ] && GENERATION=live_bg

OAI_SRC=$(cd "$OAI_BUILD/../../.." && pwd)
OAI_REPO=$(as_user git -C "$OAI_SRC" remote get-url origin 2>/dev/null || echo unknown)
OAI_COMMIT=$(as_user git -C "$OAI_SRC" rev-parse --short HEAD 2>/dev/null || echo unknown)
OAI_BRANCH=$(as_user git -C "$OAI_SRC" branch --show-current 2>/dev/null || echo unknown)
cat > "$OUT/session.json" <<EOF
{"session": "$SESSION", "split": "$SPLIT", "level": "${LEVEL:-all}", "first": $FIRST, "count": $COUNT,
 "model": "$LLM_MODEL", "max_steps": $MAX_STEPS, "vision": $VISION, "ue_ip": "$UE_IP",
 "gnb_n3_ip": "$GNB_N3_IP", "llm_url": "$LLM_URL", "remote_llm": "$REMOTE_LLM", "proxy": "$PROXY_URL", "dns": "$DNS_SERVER", "ue_mtu": $UE_MTU,
 "gnb_conf": "$(basename "$GNB_CONF")", "oai_repo": "$OAI_REPO", "oai_branch": "$OAI_BRANCH", "oai_commit": "$OAI_COMMIT", "gnb_extra_args": "$GNB_EXTRA_ARGS",
 "mode": "$MODE", "replay_dir": "$REPLAY_DIR", "replay_mode": "$REPLAY_MODE", "max_duration": $MAX_DURATION, "mac_kpm": $MAC_KPM, "dapp_model": "$DAPP_MODEL", "dapp_stride": $DAPP_STRIDE, "channel": "${CHANNEL:-ideal}", "restart_ran": $RESTART_RAN,
 "background": $BG_JSON, "background_lead_s": $BG_LEAD, "background_dir": "$BG_DIR", "background_lead_replay_s": $BG_LEAD_REPLAY}
EOF
if [ -n "$CHANNEL_CONF" ]; then cp "$CHANNEL_CONF" "$OUT/channel.conf"; fi
LABELS=$OUT/labels.csv
echo "run_id,t_start,t_end,ue_ip,is_agent,class,source,generation,group,exit_status" > "$LABELS"
label() { local IFS=,; echo "$*" >> "$LABELS"; }

# ---------------------------------------------------------------- task loop
start_capture() {
    ${4:+ip netns exec "$4"} tcpdump -i "$1" -U --immediate-mode -w "$3" "$2" 2> "$3.log" &
    TCPDUMP_PIDS+=($!)
    wait_for "grep -q 'listening on' '$3.log'" "$!" 10 "tcpdump on $1"
}

# ---------------------------------------------------------------- replay loop
replay_one() {
    local pcap=$1 name app scen trace group status=0 limit
    local lab_agent=0 lab_class lab_source lab_group lab_file
    name=$(basename "$pcap")
    if [[ $name =~ ^(.+)_([A-Za-z])_([0-9]+)_Final\.pcap(ng)?$ ]]; then
        app=${BASH_REMATCH[1]} scen=${BASH_REMATCH[2]} trace=${BASH_REMATCH[3]}
    else
        app=$(basename "$(dirname "$pcap")") scen=- trace=${name%.*}
    fi
    app=${app//,/_} trace=${trace//,/_}
    if [ -n "$REPLAY_APPS" ] && [[ ",$REPLAY_APPS," != *",$app,"* ]]; then return 0; fi
    group="${app}_${scen}_${trace}"
    # label.csv next to the trace (stage_channel_subset.py): the labels of the original run
    lab_class=$app lab_source="$REPLAY_DATASET/$scen/$app/$trace" lab_group=$group
    lab_file=$(dirname "$pcap")/label.csv
    if [ -f "$lab_file" ]; then
        IFS=, read -r lab_agent lab_class lab_source lab_group < "$lab_file"
        group=$(basename "$(dirname "$pcap")")
    fi
    if [ "${REPLAY_RESUME:-1}" = 1 ] && grep -qxF "$group" "$DONE_FILE" 2>/dev/null; then
        log "Skipping $group (in $DONE_FILE)"; return 0
    fi
    local bg=
    if [ -n "$BG_DIR" ]; then
        bg=$BG_DIR/$group.pcap
        [ -f "$bg" ] || { log "ERROR: no background $bg for $group; skipping (not marked done)"; return 0; }
    fi
    ran_cycle "$group"
    REPLAY_N=$((REPLAY_N + 1))
    RUN_DIR=$OUT/${group// /_}
    [ -e "$RUN_DIR" ] && RUN_DIR=$RUN_DIR.$REPLAY_N
    mkdir -p "$RUN_DIR"; chown "$RUN_USER": "$RUN_DIR"
    log "Replay $REPLAY_N: $group ($name)"
    if [ "$MAC_KPM" -eq 1 ] && ! start_mac_kpm "$RUN_DIR"; then
        log "Replay $REPLAY_N: MAC-KPM recorder failed"; exit 1
    fi
    start_capture lo "udp port $OPT_PORT" "$RUN_DIR/gnb_mac.pcap"
    if [ -n "$bg" ]; then
        BACKGROUND=("$bg")
        start_background "$RUN_DIR"
        sleep "$BG_LEAD_REPLAY"
    fi
    T_START=$(date +%s.%N)
    limit=$(( MAX_DURATION > 0 ? MAX_DURATION + 120 : 6 * 3600 ))
    in_ue sudo -u "$RUN_USER" -H timeout "$limit" "$PYTHON" -u "$HERE/replay.py" client "$pcap" \
        --mode "$REPLAY_MODE" --server "$DN_IP" --duration "$MAX_DURATION" --max-ip-len "$UE_MTU" \
        --log "$RUN_DIR/replay.jsonl" < /dev/null > "$RUN_DIR/replay.log" 2>&1 || status=$?
    T_END=$(date +%s.%N)
    sleep 2
    stop_background
    stop_captures
    stop_mac_kpm
    BACKGROUND=()
    cat > "$RUN_DIR/replay.json" <<EOF
{"pcap": "$pcap", "app": "$app", "scenario": "$scen", "trace": "$trace", "dataset": "$REPLAY_DATASET",
 "mode": "$REPLAY_MODE", "max_duration": $MAX_DURATION, "max_ip_len": $UE_MTU,
 "fresh_ran": $(( RAN_RUNS == 1 )), "ue_ip": "$UE_IP",
 "capture_start": $T_START, "replay_end": $T_END, "exit_status": $status,
 "background": "$bg", "background_lead_s": $BG_LEAD_REPLAY}
EOF
    keep_ran_logs "$RUN_DIR"
    label "$SESSION/$(basename "$RUN_DIR")" "$T_START" "$T_END" "$UE_IP" "$lab_agent" "$lab_class" \
        "$lab_source" "replay_$REPLAY_MODE${bg:+_bg}" "$lab_group" "$status"
    chown -R "$RUN_USER": "$RUN_DIR"
    if [ "$status" -eq 0 ]; then
        echo "$group" >> "$DONE_FILE"
        log "Replay $REPLAY_N done: $(tail -1 "$RUN_DIR/replay.log")"
    else
        log "Replay $REPLAY_N failed (exit $status, see $RUN_DIR/replay.log); continuing"
    fi
    sleep "$GAP"
}

if [ -n "$REPLAY_DIR" ]; then
    DONE_FILE=$RESULTS_ROOT/replay_done.txt
    REPLAY_N=0
    mapfile -d '' SOURCES < <(find "$REPLAY_DIR" -type f \( -iname '*.pcap' -o -iname '*.pcapng' -o -iname '*mirage*.json' -o -iname '*.zip' \
        -o -iname '*.tar' -o -iname '*.tar.gz' -o -iname '*.tgz' -o -iname '*.tar.xz' \) -print0 | sort -z)
    log "Replay: ${#SOURCES[@]} pcaps/archives under $REPLAY_DIR${REPLAY_APPS:+ (apps: $REPLAY_APPS)}, first ${MAX_DURATION}s of each ($REPLAY_MODE)"
    for SRC in "${SOURCES[@]}"; do
        case ${SRC,,} in
            *.pcap|*.pcapng|*.json) replay_one "$SRC" ;;
            *)
                if [ -n "$REPLAY_APPS" ]; then
                    BASE=$(basename "$SRC"); KEEP=0
                    IFS=, read -ra WANT <<< "$REPLAY_APPS"
                    for A in "${WANT[@]}"; do [[ $BASE == "$A"* ]] && KEEP=1; done
                    [ "$KEEP" -eq 1 ] || continue
                fi
                EXTRACT_DIR=$(mktemp -d /tmp/replay-extract.XXXXXX)
                log "Extracting $(basename "$SRC")"
                if [[ ${SRC,,} == *.zip ]]; then X=("$PYTHON" -m zipfile -e "$SRC" "$EXTRACT_DIR")
                else X=(tar -xf "$SRC" -C "$EXTRACT_DIR"); fi
                if "${X[@]}" < /dev/null > "$EXTRACT_DIR.log" 2>&1; then
                    mapfile -d '' PCAPS < <(find "$EXTRACT_DIR" -type f \( -iname '*.pcap' -o -iname '*.pcapng' -o -iname '*mirage*.json' \) -print0 | sort -z)
                    for P in "${PCAPS[@]}"; do replay_one "$P"; done
                else
                    log "ERROR: cannot extract $SRC (see $EXTRACT_DIR.log); skipping"
                fi
                rm -rf "$EXTRACT_DIR" "$EXTRACT_DIR.log"; EXTRACT_DIR=
                ;;
        esac
    done
    log "Session finished: $OUT"
    exit
fi

ANSWERS=$OUT/agent_answers.jsonl
for INDEX in $(seq "$FIRST" $((FIRST + COUNT - 1))); do
    RUN_DIR=$OUT/task_$(printf %03d "$INDEX")
    mkdir -p "$RUN_DIR"
    CONTROL_DIR=$(mktemp -d /tmp/agent-control.XXXXXX)
    chown "$RUN_USER": "$RUN_DIR" "$CONTROL_DIR"
    log "Task $INDEX: preparing"

    # 1) host namespace: GAIA files and models are downloaded here
    PREP=("$INDEX" --attachment-dir "$CONTROL_DIR/attachments" --split "$SPLIT")
    [ -n "$LEVEL" ] && PREP+=(--level "$LEVEL")
    [ -n "$QUESTION" ] && PREP+=(--question "$QUESTION")
    if ! as_user env HF_TOKEN="${HF_TOKEN:-}" GAIA_DIR="${GAIA_DIR:-}" "$PYTHON" "$HERE/prepare_prompt.py" "${PREP[@]}" \
            > "$CONTROL_DIR/prepared.json" 2> "$RUN_DIR/prepare.log"; then
        log "Task $INDEX: prepare failed (see $RUN_DIR/prepare.log)"
        rm -rf "$CONTROL_DIR"; CONTROL_DIR=
        continue
    fi

    ran_cycle "task $INDEX"

    # 2) UE namespace: build the agent, then wait for the capture to start
    in_ue sudo -u "$RUN_USER" -H env LLM_MODEL="$LLM_MODEL" LLM_URL="$LLM_URL" PROXY_URL="$PROXY_URL" \
        MAX_STEPS="$MAX_STEPS" VISION="$VISION" HF_HUB_OFFLINE=1 LLM_TIMEOUT="${LLM_TIMEOUT:-1800}" \
        LLM_MAX_TOKENS="${LLM_MAX_TOKENS:-4096}" MAX_PRINT_CHARS="${MAX_PRINT_CHARS:-4000}" \
        "$PYTHON" -u "$HERE/set_up.py" "$INDEX" "$COUNT" "$CONTROL_DIR" \
        --run-dir "$RUN_DIR" --answers "$ANSWERS" > "$RUN_DIR/agent.log" 2>&1 &
    SETUP_PID=$!
    if ! wait_for "[ -f '$CONTROL_DIR/ready' ]" "$SETUP_PID" 600 "task $INDEX setup"; then
        tail -20 "$RUN_DIR/agent.log" >&2
        wait "$SETUP_PID" 2>/dev/null || true
        SETUP_PID=; rm -rf "$CONTROL_DIR"; CONTROL_DIR=
        continue
    fi

    if [ "$MAC_KPM" -eq 1 ] && ! start_mac_kpm "$RUN_DIR"; then
        log "Task $INDEX: MAC-KPM recorder failed"; exit 1
    fi
    start_capture lo "udp port $OPT_PORT" "$RUN_DIR/gnb_mac.pcap"
    start_capture "$N3_IF" "host $GNB_N3_IP and (udp port 2152 or (ip[6:2] & 0x1fff != 0))" "$RUN_DIR/gnb_n3.pcap"
    [ "$UE_PCAP" -eq 1 ] && start_capture "$UE_IF" "ip or ip6" "$RUN_DIR/ue_tun.pcap" "$NETNS"
    T_START=$(date +%s.%N)
    if [ ${#BACKGROUND[@]} -gt 0 ]; then
        start_background "$RUN_DIR"
        log "Task $INDEX: background started (${#BACKGROUND[@]} traces), agent in ${BG_LEAD}s"
        sleep "$BG_LEAD"
    fi
    T_AGENT=$(date +%s.%N)

    log "Task $INDEX: running agent (tail -f $RUN_DIR/agent.log)"
    touch "$CONTROL_DIR/start"
    while [ ! -f "$CONTROL_DIR/agent_done" ] && kill -0 "$SETUP_PID" 2>/dev/null; do
        sleep 0.01
    done
    T_END=$(date +%s.%N)
    sleep 2
    stop_background
    stop_captures
    stop_mac_kpm
    touch "$CONTROL_DIR/capture_stopped"

    RUN_STATUS=0
    wait "$SETUP_PID" || RUN_STATUS=$?
    SETUP_PID=
    echo "{\"index\": $INDEX, \"capture_start\": $T_START, \"agent_start\": $T_AGENT, \"agent_end\": $T_END, \"exit_status\": $RUN_STATUS, \"fresh_ran\": $(( RAN_RUNS == 1 )), \"ue_ip\": \"$UE_IP\"}" \
        > "$RUN_DIR/capture.json"
    if [ ${#BACKGROUND[@]} -gt 0 ]; then
        echo "{\"traces\": $BG_JSON, \"lead_s\": $BG_LEAD, \"port_offsets\": [$(seq -s, 10 10 $((10 * ${#BACKGROUND[@]})))], \"dn_ip\": \"$DN_IP\"}" \
            > "$RUN_DIR/background.json"
    fi
    keep_ran_logs "$RUN_DIR"
    label "$SESSION/$(basename "$RUN_DIR")" "$T_START" "$T_END" "$UE_IP" 1 agent \
        "gaia-$SPLIT/smolagents/${LLM_MODEL//,/_}" "$GENERATION" "gaia_$(basename "$RUN_DIR")" "$RUN_STATUS"
    rm -rf "$CONTROL_DIR"; CONTROL_DIR=
    chown -R "$RUN_USER": "$RUN_DIR"
    if [ "$RUN_STATUS" -ne 0 ]; then
        log "Task $INDEX failed (exit $RUN_STATUS); continuing"
    else
        log "Task $INDEX done: MAC $(du -h "$RUN_DIR/gnb_mac.pcap" | cut -f1), N3 $(du -h "$RUN_DIR/gnb_n3.pcap" | cut -f1)"
    fi
    sleep "$GAP"
done

log "Session finished: $OUT"
exit
}
