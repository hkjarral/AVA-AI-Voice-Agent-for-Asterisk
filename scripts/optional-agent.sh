#!/usr/bin/env bash
# Install or reconcile just the optional agent. It never touches the bot.
# Waits until Core has admitted the agent (its bootstrap); on failure it stops the
# agent and puts the previous image back under the same tag. The caller (Admin)
# checks host networking and capacity before running it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then compose=("$AAVA_COMPOSE_BIN"); else compose=(docker compose); fi
docker_bin="${AAVA_DOCKER_BIN:-docker}"
timeout="${AAVA_AGENT_READY_TIMEOUT:-90}"
interval="${AAVA_AGENT_READY_INTERVAL:-3}"

# Releases use the exact checkout tag; development and source builds use their own code.
tag=$(git describe --exact-match --tags HEAD 2>/dev/null || true)
if [[ "$tag" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
    export AVA_AGENT_IMAGE_TAG="$tag"
else
    export AVA_AGENT_IMAGE_TAG=source
    tag=""
fi

# Read the setting and image from the agent's own effective service definition.
if ! settings=$("${compose[@]}" config --format json ava_agent | python3 -c 'import json,sys
s = json.load(sys.stdin)["services"]["ava_agent"]
print(s["environment"]["AVA_AGENT_ENABLED"].lower(), s["image"])'); then
    echo "AVA agent configuration could not be read." >&2
    exit 1
fi
read -r enabled image <<<"$settings"
case "$enabled" in
    false|0|off|no)
        "${compose[@]}" stop ava_agent
        echo "AVA agent disabled."
        exit 0 ;;
    true|1|on|yes) ;;
    *) echo "AVA_AGENT_ENABLED must be true or false." >&2; exit 1 ;;
esac

previous=$("$docker_bin" image inspect --format '{{.Id}}' "$image" 2>/dev/null || true)
started=0
rollback() {
    [ "$started" -eq 1 ] && { "${compose[@]}" stop ava_agent || true; }
    if [[ "$previous" =~ ^sha256:[0-9a-f]{64}$ ]]; then
        "$docker_bin" tag "$previous" "$image" || true
    fi
}
fail() { echo "$1" >&2; rollback; exit 1; }

if [ -n "$tag" ]; then
    "${compose[@]}" pull ava_agent || fail "The AVA agent image could not be downloaded."
else
    "${compose[@]}" build ava_agent || fail "The AVA agent image could not be built on this server."
fi

# A one-off container takes the agent's fixed bridge address, so a previous agent stops first.
started=1
"${compose[@]}" stop ava_agent || fail "The previous AVA agent could not be stopped."
# Volumes: key store private to uid 1000 (0700), public key 0755. Core owns the trust
# volume (mounted read-only here), so it is only checked to be readable.
# Only CHOWN and FOWNER are added back for this one-off root container.
"${compose[@]}" run --rm --no-deps --user 0:0 --cap-add CHOWN --cap-add FOWNER --entrypoint sh ava_agent -c \
    "chmod 0700 /var/lib/ava-agent && chmod 0755 /run/ava-agent-public && chown 1000:1000 /var/lib/ava-agent /run/ava-agent-public && test -r /run/ava-agent-trust -a -x /run/ava-agent-trust" \
    || fail "The AVA agent storage could not be prepared."

probe=("${compose[@]}" exec -T admin_ui python3 -m services.agent_readiness)
before=$("${probe[@]}" --generation) || fail "AVA could not read the agent state from the Admin service."
[[ "$before" =~ ^[0-9]+$ ]] || fail "AVA could not read the agent state from the Admin service."

# Recreate rather than restart: a rebuilt image under the same tag does not make Compose replace the container.
"${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate ava_agent || fail "The AVA agent could not be started."

waited=0
while :; do
    rc=0
    "${probe[@]}" --after "$before" || rc=$?
    case "$rc" in
        0) echo "AVA agent started."; exit 0 ;;
        4) fail "The AVA agent and AVA are not compatible versions." ;;
    esac
    [ "$waited" -ge "$timeout" ] && fail "AVA agent did not report ready within $timeout seconds."
    sleep "$interval"
    waited=$((waited + (interval > 0 ? interval : 1)))
done
