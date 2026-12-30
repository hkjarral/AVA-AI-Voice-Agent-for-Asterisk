"""Closed release evidence parser. The caller reads the file from one resolved tree."""
import hashlib
import json
import re

READINESS_SCHEMA_VERSION = 1
EVIDENCE_PATH = 'updater/upgrade-readiness.json'
MAX_BYTES = 32768
NOTE_IDS = frozenset(('account_migration_not_included',))
MIGRATION_NOTE_IDS = {
    'included': 'account_migration_included',
    'not_included': 'account_migration_not_included',
}


def _version(value):
    if type(value) is not str or not re.fullmatch(r'(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})', value):
        raise ValueError('Invalid release evidence.')
    return tuple(map(int, value.split('.')))


def _observed_cli_version(value):
    """Order only stable and bounded alphaN/betaN/rcN CLI identities against stable floors."""
    if type(value) is not str:
        raise ValueError('Invalid observed CLI version.')
    match = re.fullmatch(r'((?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5}))(?:-(alpha|beta|rc)(?:0|[1-9][0-9]{0,5}))?', value)
    if match is None:
        raise ValueError('Invalid observed CLI version.')
    # Prereleases sort below the same stable core and above older cores.
    return _version(match.group(1)) + (0 if match.group(2) else 1,)


def _runtime_version(value):
    """Accept bounded vendor suffixes on observed Docker/Compose versions."""
    if type(value) is not str:
        raise ValueError('Invalid runtime version.')
    match = re.fullmatch(r'((?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5}))(?:[-+~][A-Za-z0-9._+~-]{1,48})?', value)
    if match is None:
        raise ValueError('Invalid runtime version.')
    return _version(match.group(1))


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Invalid release evidence.')
    return result


def parse_readiness(raw, *, target_commit, source_version, cli_version,
                    docker_version, compose_version, target_version='8.0.0'):
    """Return fixed reasons only; absent/malformed evidence never certifies a target.

    target_commit must be the exact SHA used by the caller to read EVIDENCE_PATH.
    The parser performs no Git, network or filesystem operations.
    """
    if type(target_commit) is not str or not re.fullmatch('[0-9a-f]{40}', target_commit):
        raise ValueError('An exact target commit is required.')
    unknown = dict(state='unknown', reason='target_readiness_unavailable',
                   evidence_sha256=None, account_migration=None, note_ids=[])
    try:
        if type(raw) is not bytes or len(raw) > MAX_BYTES:
            return unknown
        value = json.loads(raw, object_pairs_hook=_unique,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(value) is not dict or set(value) != {'schema_version', 'target_version',
                'min_source_version', 'account_migration', 'cli_min_version', 'docker_min',
                'compose_min', 'notes'}:
            return unknown
        if type(value['schema_version']) is not int or value['schema_version'] != READINESS_SCHEMA_VERSION:
            return unknown
        if value['target_version'] != target_version or target_version not in ('8.0.0', '8.0.1', '8.0.2', '8.0.3', '8.0.4', '8.0.5'):
            return unknown
        target = _version(value['target_version'])
        minimum = _version(value['min_source_version'])
        if minimum < (7, 7, 6) or minimum >= target:
            return unknown
        migration = value['account_migration']
        if type(migration) is not dict or set(migration) != {'state', 'note_id'}:
            return unknown
        if type(migration['state']) is not str or migration['state'] not in MIGRATION_NOTE_IDS:
            return unknown
        if migration['note_id'] != MIGRATION_NOTE_IDS[migration['state']]:
            return unknown
        notes = value['notes']
        if type(notes) is not list or any(type(n) is not str or n not in NOTE_IDS for n in notes) or len(notes) != len(set(notes)):
            return unknown
        floors = (minimum, _version(value['cli_min_version']) + (1,),
                  _version(value['docker_min']), _version(value['compose_min']))
        versions = (_version(source_version), _observed_cli_version(cli_version),
                    _runtime_version(docker_version), _runtime_version(compose_version))
        ready = all(current >= floor for current, floor in zip(versions, floors))
        return dict(state='pass' if ready else 'fail',
                    reason='target_readiness_available' if ready else 'target_prerequisites_not_met',
                    evidence_sha256=hashlib.sha256(raw).hexdigest(),
                    account_migration=migration['state'], note_ids=list(notes))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return unknown
