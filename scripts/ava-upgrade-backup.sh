#!/usr/bin/env bash
# Run the extracted versioned file; do not paste its contents or pipe it into bash.
if [[ -z "${BASH_SOURCE[0]:-}" || ! -f "${BASH_SOURCE[0]:-}" ]]; then
    printf '%s\n' 'Stop: run this standalone script file from the verified recovery-tool bundle.' >&2
    exit 2
fi
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
    printf '%s\n' 'Stop: execute this standalone script file; do not source it.' >&2
    return 2
fi
if [[ -L "${BASH_SOURCE[0]}" ]]; then
    printf '%s\n' 'Stop: use the verified regular launcher file.' >&2
    exit 2
fi
set -euo pipefail
TOOL_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]:?}")" && pwd -P)
if [[ -L "${TOOL_DIR:?}/upgrade_recovery" ]]; then
    printf '%s\n' 'Stop: the recovery module directory must not be a symbolic link.' >&2
    exit 2
fi
for component in backup.py restore.py common.py volumes.py images.py host_command.py backup_receipt.py; do
    if [[ ! -f "${TOOL_DIR:?}/upgrade_recovery/${component:?}" || -L "${TOOL_DIR:?}/upgrade_recovery/${component:?}" ]]; then
        printf '%s\n' 'Stop: extract the complete verified scripts/upgrade_recovery bundle next to this launcher.' >&2
        exit 2
    fi
done
exec python3 -E -s -B "${TOOL_DIR:?}/upgrade_recovery/backup.py" "$@"
