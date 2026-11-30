#!/usr/bin/env bash
# Final, non-blocking step of an update or rollback: rebuild and restart the optional
# services that are already installed (AVA Bot, AVA agent) so they do not stay on old
# code. It never installs a service that is not installed, and it always exits 0: each
# outcome is recorded for the AVA Bot page, where Retry is offered. Core keeps answering.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 0
if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then compose=("$AAVA_COMPOSE_BIN"); else compose=(docker compose); fi

installed() {
    local ids
    ids=$("${compose[@]}" ps -a -q "$1" 2>/dev/null) || return 1
    [ -n "$ids" ]
}

record() {  # service, exit code, output on stdin
    # exec enters the container as root; the Admin state is private to the Admin user (uid 1000).
    "${compose[@]}" exec -T --user 1000:1000 admin_ui python3 -m services.optional_install_record "$1" "$2" >/dev/null 2>&1 \
        || echo "Could not record the $1 outcome in AVA; the AVA Bot page shows it after its next check."
}

for pair in "ava_bot:bot:optional-bot.sh" "ava_agent:agent:optional-agent.sh"; do
    IFS=: read -r service name script <<<"$pair"
    if ! installed "$service"; then
        echo "$service is not installed; an update never installs it."
        continue
    fi
    echo "Refreshing $service."
    output=$(bash "scripts/$script" 2>&1)
    rc=$?
    printf '%s\n' "$output"
    printf '%s\n' "$output" | record "$name" "$rc"
    [ "$rc" -eq 0 ] || echo "$service was not refreshed; AVA keeps working. Retry it from the AVA Bot page."
done
exit 0
