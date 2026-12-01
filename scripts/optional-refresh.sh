#!/usr/bin/env bash
# Refresh one already-installed optional package last; Core remains independent.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 0
if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then compose=("$AAVA_COMPOSE_BIN"); else compose=(docker compose); fi
# Compose no longer defines ava_agent. Discover old containers by project labels
# through the coordinator's read-only selector, never by a container name.
if ! installed=$(python3 scripts/optional_install.py --installed 2>/dev/null); then
    echo "Optional installation discovery failed; existing services unchanged."
    exit 0
fi
if [[ "$installed" != true ]]; then
    echo "AVA Bot is not installed; an update never installs it."
    exit 0
fi
output=$(bash scripts/optional-bot.sh 2>&1)
rc=$?
printf '%s\n' "$output"
printf '%s\n' "$output" | "${compose[@]}" exec -T --user 1000:1000 admin_ui python3 -m services.optional_install_record bot "$rc" >/dev/null 2>&1 \
    || echo "Could not record the optional outcome; Retry remains available."
[ "$rc" -eq 0 ] || echo "AVA Bot was not refreshed; Core keeps working. Retry from the AVA Bot page."
exit 0
