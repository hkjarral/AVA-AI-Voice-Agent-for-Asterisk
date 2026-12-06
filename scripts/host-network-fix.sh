#!/usr/bin/env bash
# Prepare this host's networking for AVA's optional containers (AVA Bot, WhatsApp).
#
#   sudo bash scripts/host-network-fix.sh           fix what is needed, then verify
#   sudo bash scripts/host-network-fix.sh --check   report only; exit 10 when a fix is needed
#
# Steps, each idempotent: (1) on FreePBX, trust the optional-service networks in the
# FreePBX firewall and restart it; (2) restart Docker when its network rules are
# missing (only with live-restore on and no active calls); (3) re-run the update
# storage preparation after a Docker restart; (4) verify and report.
# Admin runs this through the update helper on the host; it is also the fallback.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 2
root=$(pwd)

# Keep in step with PROFILES in admin_ui/backend/services/host_network_check.py.
OPTIONAL_NETWORKS="bot_bridge whatsapp_egress"

mode=fix job=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --check) mode=check ;;
        --job) job="${2:-}"; shift ;;
        *) echo "Usage: sudo bash scripts/host-network-fix.sh [--check]" >&2; exit 2 ;;
    esac
    shift
done

state="$root/.agent/host-network"
if [ -n "$job" ]; then
    [[ "$job" =~ ^[a-f0-9]{16}$ ]] || { echo "Invalid job id." >&2; exit 2; }
    mkdir -p "$state"
    exec > >(tee -a "$state/$job.log") 2>&1
fi

log() { echo "[host-network] $*"; }
finish() {
    local code=$1 status=failed
    case "$code" in 0) status=succeeded ;; 3) status=refused ;; 10) status=needs_fix ;; esac
    if [ -n "$job" ]; then
        printf '{"status": "%s", "exit": %d, "finished_at": %d}\n' "$status" "$code" "$(date +%s)" > "$state/$job.json.tmp" \
            && chmod 644 "$state/$job.json.tmp" "$state/$job.log" 2>/dev/null; mv -f "$state/$job.json.tmp" "$state/$job.json"
    fi
    exit "$code"
}
refuse() { log "Refused: $*"; finish 3; }

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: sudo bash scripts/host-network-fix.sh" >&2
    finish 3
fi

if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then compose=("$AAVA_COMPOSE_BIN"); else compose=(docker compose); fi

docker_ready() { docker info >/dev/null 2>&1; }
docker_ready || refuse "Docker is not running on this server."

# Docker needs its iptables chains to create a bridge; the FreePBX firewall flushes them.
# Not strictly read-only: it creates and removes one throwaway Docker bridge.
chains_missing() {
    local name="aava-netcheck-$$" out
    if out=$(docker network create --label aava.netcheck=1 "$name" 2>&1); then
        docker network rm "$name" >/dev/null 2>&1
        return 1
    fi
    grep -qiE 'iptables|DOCKER-FORWARD|DOCKER-ISOLATION|No chain/target/match' <<<"$out"
}

project() {
    if [ -n "${COMPOSE_PROJECT_NAME:-}" ]; then echo "$COMPOSE_PROJECT_NAME"; return; fi
    "${compose[@]}" config --format json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("name",""))' 2>/dev/null
}

# Subnets of the optional-service networks: existing networks first, else the configured one.
optional_subnets() {
    local name ids project_name configured
    project_name=$(project)
    configured=$("${compose[@]}" config --format json 2>/dev/null || true)
    for name in $OPTIONAL_NETWORKS; do
        filters=(--filter "label=com.docker.compose.network=$name")
        [ -z "$project_name" ] || filters+=(--filter "label=com.docker.compose.project=$project_name")
        ids=$(docker network ls -q "${filters[@]}" 2>/dev/null)
        if [ -n "$ids" ]; then
            # shellcheck disable=SC2086
            docker network inspect --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' $ids 2>/dev/null
        elif [ -n "$configured" ]; then
            python3 -c 'import json,sys
for item in ((json.loads(sys.argv[1]).get("networks") or {}).get(sys.argv[2]) or {}).get("ipam", {}).get("config") or []:
    print(item.get("subnet") or "")' "$configured" "$name" 2>/dev/null
        fi
    done | tr ' ' '\n' | grep -E '^[0-9.]+/[0-9]+$' | sort -u
}

# Each source prints its active call count, or nothing when it cannot be confirmed.
asterisk_calls() {
    local out
    out=$(asterisk -rx "core show channels count" 2>/dev/null) || return 0
    sed -nE 's/^([0-9]+) active calls?[[:space:]]*$/\1/p' <<<"$out" | head -1
}
engine_calls() {
    python3 - "${AAVA_ENGINE_HEALTH_URL:-http://127.0.0.1:15000/health}" <<'PY' 2>/dev/null
import json, sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=3) as response:
        calls = json.load(response)["active_calls"]
    if type(calls) is int and calls >= 0:
        print(calls)
except Exception:
    pass
PY
}

# Refuses unless every available source confirms zero calls. The engine must always
# answer (it may be mid-call); Asterisk must also agree when it runs on this host.
require_idle() {
    local engine pbx
    engine=$(engine_calls)
    [ -n "$engine" ] || refuse "AVA could not confirm the phone system is idle (the AVA engine health check did not answer), so Docker was not restarted. Run this again when no calls are active."
    [ "$engine" -eq 0 ] || refuse "The AVA engine reports $engine active calls. Run this again when no calls are active."
    command -v asterisk >/dev/null 2>&1 || return 0
    pbx=$(asterisk_calls)
    [ -n "$pbx" ] || refuse "AVA could not confirm the phone system is idle (Asterisk did not report its calls), so Docker was not restarted. Run this again when no calls are active."
    [ "$pbx" -eq 0 ] || refuse "Asterisk reports $pbx active calls. Run this again when no calls are active."
}

live_restore() { [ "$(docker info --format '{{json .LiveRestoreEnabled}}' 2>/dev/null)" = true ]; }

external_containerd() {
    local address
    address=$(docker info --format '{{json .}}' 2>/dev/null | python3 -c 'import json,sys; print((json.load(sys.stdin).get("Containerd") or {}).get("Address") or "")' 2>/dev/null)
    [ -n "$address" ] && [[ "$address" != */docker/containerd/containerd.sock ]]
}

freepbx() { command -v fwconsole >/dev/null 2>&1; }
# `fwconsole firewall list trusted` prints a header, then one indented CIDR per line.
trusted() {
    fwconsole firewall list trusted 2>/dev/null \
        | awk -v want="$1" '{ gsub(/^[ \t]+|[ \t\r]+$/, "") } $0 == want { found = 1 } END { exit !found }'
}

subnets=$(optional_subnets)
needs=()
if freepbx; then
    for subnet in $subnets; do trusted "$subnet" || needs+=("trust $subnet in the FreePBX firewall"); done
fi
chains_missing && needs+=("restart Docker to restore its network rules")

if [ "$mode" = check ]; then
    if [ "${#needs[@]}" -eq 0 ]; then log "Host network: ready."; finish 0; fi
    for item in "${needs[@]}"; do log "Needed: $item"; done
    finish 10
fi

log "Step 1/4: FreePBX firewall"
changed=0
if ! freepbx; then
    log "  not a FreePBX server; nothing to change."
elif [ -z "$subnets" ]; then
    log "  no optional-service network is configured yet; nothing to trust."
else
    for subnet in $subnets; do
        if trusted "$subnet"; then
            log "  $subnet is already trusted."
        elif fwconsole firewall trust "$subnet"; then
            log "  trusted $subnet."; changed=1
        else
            log "  could not trust $subnet."; finish 1
        fi
    done
    if [ "$changed" -eq 1 ]; then
        log "  restarting the FreePBX firewall."
        fwconsole firewall restart || { log "  the FreePBX firewall did not restart."; finish 1; }
    fi
fi

log "Step 2/4: Docker network rules"
restarted=0
if ! chains_missing; then
    log "  present."
else
    live_restore || refuse "Docker live-restore is off, so restarting Docker would stop AVA and drop calls. Restart Docker when no calls are active: sudo systemctl restart docker"
    require_idle
    log "  missing; restarting Docker (live-restore keeps containers running)."
    systemctl restart docker || { log "  Docker did not restart."; finish 1; }
    for _ in $(seq 1 45); do docker_ready && break; sleep 2; done
    docker_ready || { log "  Docker did not come back."; finish 1; }
    restarted=1
fi

log "Step 3/4: update storage preparation"
if ! external_containerd; then
    log "  not needed on this Docker setup."
elif python3 cli/internal/updatepreflight/probe.py --prepare-external-storage >/dev/null; then
    log "  prepared$([ "$restarted" -eq 1 ] && echo " again after the Docker restart")."
else
    log "  failed. Run: sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage"
    finish 1
fi

log "Step 4/4: verify"
problems=0
if chains_missing; then log "  Docker still cannot create networks."; problems=1; fi
if freepbx; then
    mkdir -p "$state" && : > "$state/trusted.tmp"
    for subnet in $subnets; do
        if trusted "$subnet"; then echo "$subnet" >> "$state/trusted.tmp"; else log "  $subnet is not trusted."; problems=1; fi
    done
    chmod 644 "$state/trusted.tmp" && mv -f "$state/trusted.tmp" "$state/trusted"
fi
if [ "$problems" -ne 0 ]; then log "Host network: still not ready."; finish 1; fi
log "Host network: ready."
finish 0
