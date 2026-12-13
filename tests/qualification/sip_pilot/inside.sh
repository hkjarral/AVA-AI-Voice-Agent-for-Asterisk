#!/usr/bin/env bash
# Run only inside the disposable fixture. The outer container timeout is the watchdog.
set -euo pipefail
umask 077
pilot=tests/qualification/sip_pilot
export PYTHONPATH=/app HOME=/tmp LOG_FORMAT=json LOG_LEVEL=INFO
export ASTERISK_ARI_USERNAME=pilot ASTERISK_ARI_PASSWORD=isolated-fixture-only
export ASTERISK_MEDIA_WS_PASSWORD=isolated-fixture-only OPENAI_API_KEY=offline-fixture-only
python "$pilot/prepare.py" "$1"
pids=()
cleanup() {
    for pid in "${pids[@]}"; do kill -TERM "$pid" 2>/dev/null || true; done
    wait
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

ast() { LD_LIBRARY_PATH=/pbxlib /usr/sbin/asterisk -C /app/pbx/asterisk.conf "$@"; }
LD_LIBRARY_PATH=/pbxlib /usr/sbin/asterisk -C /app/pbx/asterisk.conf -f -n -vvv >logs/pbx 2>&1 &
pids+=("$!")
python -u "$pilot/llm.py" >logs/llm 2>&1 &
pids+=("$!")

# Wait for the PBX and both offline endpoints before the engine validates its adapters.
for i in {1..45}; do
    if ast -rx 'core show channels count' 2>/dev/null | grep -qx '0 active channels' &&
       (: >/dev/tcp/127.0.0.1/18442) 2>/dev/null &&
       (: >/dev/tcp/127.0.0.1/8765) 2>/dev/null; then break; fi
    if [[ $i == 45 ]]; then echo 'Pilot dependencies unavailable' >&2; exit 1; fi
    sleep 1
done
ast -V
python main.py >logs/engine 2>&1 &
pids+=("$!")
for i in {1..45}; do
    if grep -q 'Engine started and listening for calls' logs/engine; then break; fi
    if [[ $i == 45 ]]; then echo 'Pilot engine unavailable' >&2; exit 1; fi
    sleep 1
done
python -u "$pilot/caller.py" >logs/caller 2>&1
