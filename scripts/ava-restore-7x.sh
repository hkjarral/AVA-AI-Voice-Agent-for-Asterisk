#!/usr/bin/env bash
# Execute the extracted versioned file; never paste, pipe or source it.
if [[ -z "${BASH_SOURCE[0]:-}" || ! -f "${BASH_SOURCE[0]:-}" ]]; then
    printf '%s\n' 'Recovery refused: execute the standalone saved script file, not a paste or pipe.' >&2
    exit 2
fi
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
    printf '%s\n' 'Recovery refused: execute the saved file; do not source it.' >&2
    return 2
fi
if [[ -L "${BASH_SOURCE[0]}" ]]; then
    printf '%s\n' 'Recovery refused: use the verified regular script file.' >&2
    exit 2
fi
set -euo pipefail
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]:?}")" && pwd -P)
for required in restore.py common.py images.py volumes.py; do
    if [[ ! -f "${SCRIPT_DIR:?}/upgrade_recovery/${required:?}" ]]; then
        printf '%s\n' 'Recovery refused: extract the complete verified recovery-tool bundle.' >&2
        exit 2
    fi
done
exec env PYTHONDONTWRITEBYTECODE=1 python3 -B "${SCRIPT_DIR:?}/upgrade_recovery/restore.py" "$@"
