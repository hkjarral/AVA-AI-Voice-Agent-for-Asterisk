#!/usr/bin/env bash
# All install, retry, updater and copy-back paths serialize on this project lock.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
# Keep the descriptor across exec. Re-entry stops installer-labelled orphan
# workers before reconciling a killed coordinator's transaction.
exec 9>.ava-optional.lock
flock -x 9
exec python3 scripts/optional_install.py "$@"
