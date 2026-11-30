#!/usr/bin/env bash
# Reconcile just the optional bot. The caller decides whether failure is fatal.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then
    compose=("$AAVA_COMPOSE_BIN")
else
    compose=(docker compose)
fi
# Let Compose resolve the project from the environment, .env or manifest name.
# Read the one setting from the bot's own effective service definition, including
# Compose's standard shell/.env precedence. Do not source the operator's .env.
if ! enabled=$("${compose[@]}" config --format json ava_bot | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["ava_bot"]["environment"]["AVA_BOT_ENABLED"].lower())'); then
    echo "AVA Bot configuration could not be read." >&2
    exit 1
fi
case "$enabled" in
    false|0|off|no)
        "${compose[@]}" stop ava_bot
        echo "AVA Bot disabled."
        exit 0 ;;
    true|1|on|yes) ;;
    *) echo "AVA_BOT_ENABLED must be true or false." >&2; exit 1 ;;
esac

# Releases use the exact checkout tag. Development and unpacked source builds use
# their own code, so an older published image cannot silently replace the checkout.
tag=$(git describe --exact-match --tags HEAD 2>/dev/null || true)
if [[ "$tag" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
    export AVA_BOT_IMAGE_TAG="$tag"
    "${compose[@]}" pull ava_bot
else
    export AVA_BOT_IMAGE_TAG=source
    "${compose[@]}" build ava_bot
fi
# A rebuilt image under the same tag does not make Compose recreate a running container, so a
# refresh after an update would leave the bot on old code; recreate it every time.
"${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate ava_bot
echo "AVA Bot started."
