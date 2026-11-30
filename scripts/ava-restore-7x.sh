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
if [[ -L "${SCRIPT_DIR:?}/upgrade_recovery" ]]; then
    printf '%s\n' 'Recovery refused: the recovery module directory must not be a symbolic link.' >&2
    exit 2
fi
for required in backup.py restore.py common.py images.py volumes.py host_command.py backup_receipt.py; do
    if [[ ! -f "${SCRIPT_DIR:?}/upgrade_recovery/${required:?}" || -L "${SCRIPT_DIR:?}/upgrade_recovery/${required:?}" ]]; then
        printf '%s\n' 'Recovery refused: extract the complete verified recovery-tool bundle.' >&2
        exit 2
    fi
done
exec python3 -E -s -B "${SCRIPT_DIR:?}/upgrade_recovery/restore.py" "$@"
