#!/usr/bin/env bash
# Compatibility entry point: the assistant lane now belongs to AVA Bot.
set -euo pipefail
exec bash "$(dirname "${BASH_SOURCE[0]}")/optional-bot.sh" --enable-harness "$@"
