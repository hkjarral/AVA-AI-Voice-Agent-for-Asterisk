#!/usr/bin/env bash
# Supervised only. No network, operator checkout, Asterisk config or Docker socket in either container.
set -euo pipefail
umask 077
[[ ${1:-} == websocket || ${1:-} == audiosocket ]] || exit 2
[[ ${PILOT_HEAD:-} =~ ^[0-9a-f]{40}$ && $(git rev-parse HEAD) == "$PILOT_HEAD" ]] || exit 2
[[ ${PILOT_ENGINE:-} =~ ^sha256:[0-9a-f]{64}$ && ${PILOT_LOCAL:-} =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
[[ -n ${PILOT_MODELS:-} && -n ${PILOT_DAEMON:-} ]] || exit 2
# Use the verified local Unix daemon, never an implicit remote context.
daemon() { docker --host unix:///var/run/docker.sock "$@"; }
[[ $(daemon info --format '{{.ID}}') == "$PILOT_DAEMON" ]] || exit 2
models=$(realpath -e "$PILOT_MODELS")
[[ $models != *,* && -d $models/stt/faster_whisper_cache && -f $models/tts/en_US-lessac-medium.onnx ]] || exit 2
# Serialize sessions on this host, even across separate source checkouts.
exec 9</usr/sbin/asterisk
flock -n 9 || exit 2
# Refuse to overlap an interrupted pilot while its independent watchdog is running.
active=$(daemon ps -q --filter label=ava.sip-pilot)
[[ -z $active ]] || exit 2
out=$(mktemp -d /tmp/ava-sip.XXXXXXXX)
echo "Private pilot evidence in $out"
printf '%s\n' "$PILOT_HEAD" "$PILOT_ENGINE" "$PILOT_LOCAL" "$1" > "$out/identity"
git archive "$PILOT_HEAD" src main.py config/ai-agent.golden-local-hybrid.yaml tests/qualification/sip_pilot > "$out/source.tar"
pbx=
local_ai=
model_pid=
cleanup() {
    status=$?
    trap - EXIT
    set +e
    if [[ -n $pbx ]]; then
        daemon exec "$pbx" tar -cf - -C /app logs config/ai-agent.yaml > "$out/evidence.tar" || status=1
        daemon exec "$pbx" cat /app/logs/receipts.jsonl > "$out/receipts.jsonl" || status=1
    fi
    for id in "$local_ai" "$pbx"; do
        if [[ -n $id ]]; then
            daemon logs "$id" > "$out/$id.log" 2>&1 || status=1
            daemon stop -t 5 "$id" >/dev/null || status=1
        fi
    done
    if [[ -n $model_pid ]]; then
        # Stopping the container also closes the attached exec stream.
        wait "$model_pid" || true
    fi
    for _ in {1..10}; do
        remaining=$(daemon ps -aq --filter "label=ava.sip-pilot=${out##*/}") || status=1
        [[ -z $remaining ]] && break
        sleep 1
    done
    if [[ -n $remaining ]]; then echo "Check remaining pilot containers" >&2; status=1; fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
# Both PID 1 deadlines also apply if the supervisor disappears.
limits=(--rm --pull never -d --user 1000:1000 --read-only --cap-drop ALL
        --security-opt=no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=96m,mode=1777
        --pids-limit 220 --cpus 2 --memory 1800m --label "ava.sip-pilot=${out##*/}")
pbx=$(daemon run "${limits[@]}" --network none --workdir /app \
    --tmpfs /app:rw,nosuid,nodev,size=150m,uid=1000,gid=1000 \
    --tmpfs /mnt/asterisk_media:rw,nosuid,nodev,size=64m,uid=1000,gid=1000 \
    --mount type=bind,src=/usr/lib/x86_64-linux-gnu,dst=/pbxlib,readonly \
    --mount type=bind,src=/usr/sbin/asterisk,dst=/usr/sbin/asterisk,readonly \
    --mount type=bind,src=/var/lib/asterisk/documentation,dst=/tmpdocs,readonly \
    --entrypoint sleep "$PILOT_ENGINE" 600)
daemon exec -i "$pbx" tar -xmf - -C /app < "$out/source.tar"
local_ai=$(daemon run "${limits[@]}" --network "container:$pbx" \
    --mount "type=bind,src=$models/tts,dst=/app/models/tts,readonly" \
    --mount "type=bind,src=$models/stt/faster_whisper_cache,dst=/app/models/stt/faster_whisper_cache,readonly" \
    -e HF_HUB_OFFLINE=1 -e LOCAL_AI_MODE=minimal -e LOCAL_STT_BACKEND=faster_whisper \
    -e FASTER_WHISPER_MODEL=tiny.en -e FASTER_WHISPER_COMPUTE_TYPE=int8 -e LOCAL_TTS_BACKEND=piper \
    -e LOCAL_TOOL_GATEWAY_ENABLED=0 -e OMP_NUM_THREADS=2 -e HOME=/tmp \
    --entrypoint sleep "$PILOT_LOCAL" 580)
printf '%s\n' "$pbx" "$local_ai" >> "$out/identity"
# Attach before starting Python so even an immediate model load failure is
# captured. PID 1 stays alive for inspection until cleanup or its own deadline.
daemon exec "$local_ai" timeout -k 5 570 python -u main.py > "$out/local-ai.log" 2>&1 &
model_pid=$!
daemon exec "$pbx" timeout -k 10 500 bash tests/qualification/sip_pilot/inside.sh "$1"
