#!/usr/bin/env bash
# Offline, disposable qualification only. Images must already be built locally.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec python3 tests/qualification/optional_package/run.py "$@"
