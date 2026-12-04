"""Immutable canonical receipt reader; all work runs inside preparation's child."""
from functools import lru_cache
import importlib.util
from pathlib import Path

@lru_cache(maxsize=1)
def canonical():
    backend = Path(__file__).resolve().parents[1]
    path = backend / 'upgrade_prep_receipt_canonical.py'
    if not path.is_file():
        path = backend.parent.parent / 'cli/internal/prepare8/receipt.py'
    spec = importlib.util.spec_from_file_location('_canonical_upgrade_receipt', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def read_receipts(root, expected, mapping, *, now):
    return canonical().read_receipts(root, expected, mapping, now=now)

def _proc_map(name):
    import os
    fd = os.open('/proc/self/' + name, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        raw = os.read(fd, 16385)
        if len(raw) > 16384:
            raise ValueError
        return raw.decode('ascii')
    finally:
        os.close(fd)

def collect_current(sources, observer, source_commit, tool_identity, *, now):
    """Producer-compatible current facts from the already owned installed observer.

    Unsupported/custom selections fail closed. Digests stay private. Raw source
    bytes remain in Sources and participate in its final identity recheck.
    """
    import hashlib
    import os
    import re
    import stat
    reader = canonical()
    b = reader.binding
    initial = observer.initial
    if not isinstance(source_commit, str) or re.fullmatch('[a-f0-9]{40}', source_commit) is None:
        raise ValueError
    if os.geteuid() != 1000 or os.getegid() != 1000:
        raise ValueError
    root_info = os.fstat(sources.directories[()][0])
    data_fd = sources.directory(('data',))
    if data_fd is None:
        raise ValueError
    data_info = os.fstat(data_fd)
    if root_info.st_mode & 2 or data_info.st_mode & 2 or root_info.st_dev != data_info.st_dev:
        raise ValueError
    siblings = initial['siblings']
    if not siblings:
        raise ValueError
    files, environment = siblings[0][2]
    if any((row[2] != [files, environment] for row in siblings)):
        raise ValueError
    if environment != ['.env']:
        raise ValueError
    selected = {'daemon_id': initial['daemon'], 'project': initial['project'], 'ordered_compose_files': files, 'ordered_environment_files': environment}
    selected['selection_sha256'] = b.digest_json({**selected, 'compose_environment': {}})
    services = {}
    for ident, image, state, name, oneoff in initial['receipt_runtime']:
        if not isinstance(name, str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,200}', name) or name in services or (not isinstance(image, str)) or (not re.fullmatch('sha256:[a-f0-9]{64}', image)) or (state not in ('running', 'exited', 'created')) or (str(oneoff).lower() not in ('false', 'none')):
            raise ValueError
        services[name] = [ident, image, state == 'running']
    if services.get('admin_ui', [None, None])[:2] != initial['admin'][:2] or services.get('ai_engine', [None, None])[:2] != initial['engine'][:2]:
        raise ValueError
    selected['prior_runtime_sha256'] = b.digest_json({'services': services, 'preserved_stopped': []})
    inventory = []
    total = 0

    def file(name):
        nonlocal total
        raw = sources.read(name, 1024 * 1024, selected=True)
        if raw is None:
            return
        total += len(raw)
        if total > 8 * 1024 * 1024:
            raise ValueError
        inventory.append({'path': name, 'type': 'file', 'sha256': hashlib.sha256(raw).hexdigest()})
    seen = set()

    def tree(parts):
        fd = sources.directory(parts)
        if fd is None:
            return
        names = []
        with os.scandir(fd) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > 256:
                    raise ValueError
        for name in sorted(names):
            if len(inventory) + len(seen) >= 256:
                raise ValueError
            relative = '/'.join(parts + (name,))
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if info.st_dev != root_info.st_dev:
                raise ValueError
            if stat.S_ISDIR(info.st_mode):
                seen.add(relative)
                tree(parts + (name,))
            elif name.endswith(('.db', '.sqlite', '.sqlite3', '-wal', '-shm', '-journal')):
                continue
            elif stat.S_ISREG(info.st_mode):
                file(relative)
            else:
                raise ValueError
    tree(('config',))
    done = {item['path'] for item in inventory}
    for name in sorted(set(files + environment + ['.env', 'config/ai-agent.yaml', 'config/ai-agent.local.yaml']) - done):
        file(name)
    configuration = b.configuration_binding(inventory, selected)
    result = {'install_path': initial['host_root'], 'source_commit': source_commit, 'daemon_id': initial['daemon'], 'project': initial['project'], 'selection_sha256': selected['selection_sha256'], 'prior_runtime_sha256': selected['prior_runtime_sha256'], 'configuration': configuration, 'tool_sha256': None}
    backup = reader.unavailable('unavailable')
    if tool_identity is not None:
        b._tool(tool_identity)
        result['tool_sha256'] = b.digest_json(tool_identity)
        expected = {'install_path': result['install_path'], 'source_commit': source_commit, 'tool': tool_identity, 'selection': selected, 'configuration': configuration}
        # Receipt UID provenance is advisory. The independently observed source,
        # configuration and Docker binding remain useful without this mapping.
        try:
            uid_map, gid_map = (_proc_map('uid_map'), _proc_map('gid_map'))
            reader._host(1000, uid_map)
            reader._host(1000, gid_map)
            backup = reader.read_receipts(sources.root, expected, {'uid_map': uid_map, 'gid_map': gid_map, 'reader_uid': 1000, 'reader_gid': 1000, 'device': root_info.st_dev}, now=now)
        except (OSError, ValueError, UnicodeError):
            backup = reader.unavailable('unavailable')
    return {'receipt_binding': result, 'backup': backup}

def validate_private(value):
    """Closed finite child-result boundary; never forwards raw tool/source bytes."""
    import re
    if not isinstance(value, dict) or set(value) != {'receipt_binding', 'backup'}:
        raise ValueError
    binding = value['receipt_binding']

    def digest(v):
        if not isinstance(v, str) or re.fullmatch('[a-f0-9]{64}', v) is None:
            raise ValueError
    if binding is not None:
        if not isinstance(binding, dict) or set(binding) != {'install_path', 'source_commit', 'daemon_id', 'project', 'selection_sha256', 'prior_runtime_sha256', 'configuration', 'tool_sha256'}:
            raise ValueError
        for key in ('selection_sha256', 'prior_runtime_sha256'):
            digest(binding[key])
        if binding['tool_sha256'] is not None:
            digest(binding['tool_sha256'])
        if not isinstance(binding['source_commit'], str) or re.fullmatch('[a-f0-9]{40}', binding['source_commit']) is None:
            raise ValueError
        if not isinstance(binding['install_path'], str) or not Path(binding['install_path']).is_absolute() or len(binding['install_path'].encode()) > 1024:
            raise ValueError
        for key, limit in (('daemon_id', 256), ('project', 201)):
            if not isinstance(binding[key], str) or not 0 < len(binding[key]) <= limit or any((ord(c) < 32 or ord(c) > 126 for c in binding[key])):
                raise ValueError
        config = binding['configuration']
        if not isinstance(config, dict) or set(config) != {'profile', 'files_count', 'sha256'} or config['profile'] != 'prep_config_generation_v1' or (type(config['files_count']) is not int) or (not 0 <= config['files_count'] <= 256):
            raise ValueError
        digest(config['sha256'])
    backup = value['backup']
    if not isinstance(backup, dict) or set(backup) != {'state', 'reason', 'receipt'} or backup['state'] not in ('verified', 'not_verified') or (backup['reason'] not in ('verified', 'invalid', 'not_found', 'unavailable', 'stale_or_changed', 'too_many_records', 'ambiguous')):
        raise ValueError
    receipt = backup['receipt']
    if backup['state'] == 'not_verified':
        if receipt is not None or backup['reason'] == 'verified':
            raise ValueError
    else:
        if binding is None or backup['reason'] != 'verified' or (not isinstance(receipt, dict)) or (set(receipt) != {'receipt_id', 'file_sha256', 'file_identity', 'completed_at', 'path', 'age_seconds', 'provenance'}):
            raise ValueError
        digest(receipt['file_sha256'])
        if not isinstance(receipt['receipt_id'], str) or re.fullmatch('[a-f0-9]{32}', receipt['receipt_id']) is None:
            raise ValueError
        if not isinstance(receipt['file_identity'], list) or len(receipt['file_identity']) != 8 or any((type(v) is not int or v < 0 for v in receipt['file_identity'])):
            raise ValueError
        if receipt['provenance'] not in ('distinct_uid', 'operator_trusted') or type(receipt['age_seconds']) is not int or (not 0 <= receipt['age_seconds'] <= 86400):
            raise ValueError
        from datetime import datetime
        if not isinstance(receipt['completed_at'], str) or len(receipt['completed_at']) > 40 or datetime.fromisoformat(receipt['completed_at'].replace('Z', '+00:00')).utcoffset().total_seconds() != 0:
            raise ValueError
        if not isinstance(receipt['path'], str) or not Path(receipt['path']).is_absolute() or len(receipt['path'].encode()) > 1024 or any((ord(c) < 32 or ord(c) == 127 for c in receipt['path'])):
            raise ValueError
    return value
