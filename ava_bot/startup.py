# SPDX-License-Identifier: Elastic-2.0
"""Read-only consumer of the installer's committed harness handoff.

P4 writes the receipt only after journal reconciliation. The package cannot read
that journal and never treats a content manifest, pairing binding or directory's
mere existence as permission to start. Every generation checks the handoff again.

.intent.json uses nested bot/agent installation facts; this consumer needs only
{"agent": {"installed": true}}. Other captured intent is preserved by the producer.
Receipt timestamps are positive Unix seconds; operation_id and install_id are
nonempty strings. All six marker identity fields match the receipt verbatim.
"""
import json
import math
import os
from pathlib import Path
import re

TRUE = frozenset({'true', '1', 'yes', 'on'})
IDENTITY = ('operation_id', 'kind', 'epoch', 'install_id', 'destination', 'manifest_sha256')


class StartupBlocked(ValueError):
    pass


def _read(path, label):
    try:
        with path.open() as source:
            value = json.load(source)
    except (OSError, ValueError, RecursionError):
        raise StartupBlocked(label + '_unreadable') from None
    if not isinstance(value, dict):
        raise StartupBlocked(label + '_invalid')
    return value


def harness_startup(state=None, *, enabled=None):
    """Return enabled/off; raise a fixed, non-sensitive reason if blocked."""
    state = Path(state or os.getenv('AVA_AGENT_STATE', '/var/lib/ava-bot/harness'))
    enabled = os.getenv('AVA_AGENT_ENABLED', 'true') if enabled is None else enabled
    if enabled.strip().lower() not in TRUE:
        return False
    intent = _read(state / '.intent.json', 'intent')
    agent = intent.get('agent')
    if not isinstance(agent, dict) or type(agent.get('installed')) is not bool:
        raise StartupBlocked('intent_invalid')
    if not agent['installed']:
        return False
    receipt = _read(state.parent / 'harness.ready.json', 'receipt')
    if type(receipt.get('receipt_version')) is not int or receipt['receipt_version'] != 1:
        raise StartupBlocked('receipt_version')
    if receipt.get('authoritative') != 'harness':
        raise StartupBlocked('receipt_authoritative')
    if receipt.get('destination') != str(state):
        raise StartupBlocked('receipt_destination')
    kind = receipt.get('kind')
    if kind not in {'initialize', 'migrate'} or receipt.get('direction') != 'forward':
        raise StartupBlocked('receipt_operation')
    if type(receipt.get('epoch')) is not int or receipt['epoch'] < 1:
        raise StartupBlocked('receipt_epoch')
    if any(not isinstance(receipt.get(key), str) or not receipt[key]
           for key in ('operation_id', 'install_id')):
        raise StartupBlocked('receipt_identity')
    for key in ('journal_completed_at', 'written_at'):
        value = receipt.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise StartupBlocked('receipt_timestamp')
    manifest = receipt.get('manifest_sha256')
    if (kind == 'initialize' and manifest is not None) or (kind == 'migrate' and
            (not isinstance(manifest, str) or not re.fullmatch('[a-f0-9]{64}', manifest))):
        raise StartupBlocked('receipt_manifest')
    marker = _read(state / ('.initialized.json' if kind == 'initialize' else '.migrated.json'), 'marker')
    if any(key not in marker or key not in receipt or marker[key] != receipt[key]
           or type(marker[key]) is not type(receipt[key]) for key in IDENTITY):
        raise StartupBlocked('marker_mismatch')
    return True
