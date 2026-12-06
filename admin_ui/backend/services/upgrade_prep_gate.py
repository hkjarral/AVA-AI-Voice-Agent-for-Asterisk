"""Preparation authority bound to one server-owned selection and exact target tree."""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from fastapi import HTTPException
CHANGED = 'Something changed since this check. Check again.'
EXPIRED = 'This check has expired. Check again.'
UNAVAILABLE = 'AVA 8.0 is not available yet.'

@lru_cache(maxsize=3)
def canonical(name):
    backend = Path(__file__).resolve().parents[1]
    path = backend / ('upgrade_prep_' + name + '.py')
    if not path.is_file():
        path = backend.parent.parent / 'cli/internal/prepare8' / (name + '.py')
    spec = importlib.util.spec_from_file_location('_prep_gate_' + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()

def validate_selection(value):
    from api.system import _validate_git_ref, _is_semver_tag
    if type(value) is not dict or set(value) != {'schema_version', 'mode', 'ref'} or type(value['schema_version']) is not int or (value['schema_version'] != 1) or (value['mode'] not in ('stable', 'main', 'advanced')) or (type(value['ref']) is not str):
        raise HTTPException(422, 'Choose an update source again.')
    ref = _validate_git_ref(value['ref'])
    if value['mode'] == 'main' and ref != 'main' or (value['mode'] == 'stable' and (not _is_semver_tag(ref))):
        raise HTTPException(422, 'Choose an update source again.')
    return dict(schema_version=1, mode=value['mode'], ref=ref)

def selection_digest(value):
    return digest(validate_selection(value))

def scoped_directory(root, relative, *, create=False, private=False):
    root = Path(os.path.abspath(root))
    current = Path(root.anchor)
    try:
        for part in root.parts[1:]:
            current = current / part
            if not stat.S_ISDIR(current.lstat().st_mode):
                raise ValueError
        for part in Path(relative).parts:
            current = current / part
            if create:
                try:
                    current.mkdir(mode=448 if private else 488)
                except FileExistsError:
                    pass
            info = current.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError
        if private and (info.st_uid != os.geteuid() or info.st_mode & 18):
            raise ValueError
        return current
    except (OSError, ValueError):
        raise HTTPException(409, 'AVA cannot save this check safely. Check the installation folder permissions, then try again.') from None

def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_state(path, limit=16384):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid() or info.st_mode & 63 or (info.st_size > limit):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if file_identity(before) != file_identity(info):
            raise ValueError
        data = os.read(fd, limit + 1)
        if len(data) > limit or file_identity(os.fstat(fd)) != file_identity(before) or file_identity(path.lstat()) != file_identity(before):
            raise ValueError
        return data
    finally:
        os.close(fd)

def _selection_directory(root, *, create=False):
    """Open every component with nofollow; retain identities through publication."""
    absolute = Path(os.path.abspath(root)) / '.agent/updates'
    fd = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY)
    witnesses = []
    try:
        for component in absolute.parts[1:]:
            if create:
                try:
                    os.mkdir(component, mode=488, dir_fd=fd)
                except FileExistsError:
                    pass
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            witnesses.append((os.dup(fd), component, os.fstat(next_fd)))
            os.close(fd)
            fd = next_fd
        return (fd, witnesses)
    except BaseException:
        os.close(fd)
        for parent, _, _ in witnesses:
            os.close(parent)
        raise

def _selection_stable(witnesses):
    for parent, component, identity in witnesses:
        current = os.stat(component, dir_fd=parent, follow_symlinks=False)
        if current.st_dev != identity.st_dev or current.st_ino != identity.st_ino or (not stat.S_ISDIR(current.st_mode)):
            raise ValueError

def _close_selection(fd, witnesses):
    if fd is not None:
        os.close(fd)
    for parent, _, _ in witnesses:
        os.close(parent)

def _read_selection_at(fd):
    before = os.stat('preparation-selection.json', dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.geteuid() or before.st_mode & 63 or (before.st_size > 16384):
        raise ValueError
    file_fd = os.open('preparation-selection.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        raw = os.read(file_fd, 16385)
        if len(raw) > 16384 or file_identity(os.fstat(file_fd)) != file_identity(before) or file_identity(os.stat('preparation-selection.json', dir_fd=fd, follow_symlinks=False)) != file_identity(before):
            raise ValueError
        return (raw, before)
    finally:
        os.close(file_fd)

def load_selection(root):
    fd, witnesses = (None, [])
    try:
        fd, witnesses = _selection_directory(root)
        raw, _ = _read_selection_at(fd)
        value = validate_selection(canonical('record')._decode(raw))
        _selection_stable(witnesses)
        return value
    except (OSError, ValueError, HTTPException):
        return None
    finally:
        _close_selection(fd, witnesses)

def save_selection(root, value):
    value = validate_selection(value)
    fd, witnesses = (None, [])
    temporary = '.selection-' + os.urandom(16).hex()
    replaced = False
    try:
        fd, witnesses = _selection_directory(root, create=True)
        try:
            _, previous = _read_selection_at(fd)
        except FileNotFoundError:
            previous = None
        file_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384, dir_fd=fd)
        with os.fdopen(file_fd, 'wb') as stream:
            stream.write(json.dumps(value, separators=(',', ':')).encode())
            stream.flush()
            os.fsync(stream.fileno())
        _selection_stable(witnesses)
        try:
            current = os.stat('preparation-selection.json', dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        if (file_identity(current) if current is not None else None) != (file_identity(previous) if previous is not None else None):
            raise ValueError
        os.replace(temporary, 'preparation-selection.json', src_dir_fd=fd, dst_dir_fd=fd)
        replaced = True
        os.fsync(fd)
        _selection_stable(witnesses)
        return value
    except (OSError, ValueError):
        detail = 'Saving the update source is unconfirmed. Check again before continuing.' if replaced else 'AVA cannot save this check safely. Check the installation folder permissions, then try again.'
        raise HTTPException(409, detail) from None
    finally:
        if fd is not None:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
        _close_selection(fd, witnesses)

def _git(root, args, *, maximum=32768):
    """Drain bounded stdout and kill/reap the owned process on timeout or overflow."""
    import selectors
    import signal
    import time
    command = ['git', '-c', 'safe.directory=' + str(root), '-C', str(root), *args]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    output = bytearray()
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + 10
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise ValueError
            chunk = os.read(process.stdout.fileno(), min(65536, maximum + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > maximum:
                raise ValueError
        if process.wait(timeout=max(0.001, deadline - time.monotonic())) != 0:
            raise ValueError
        return bytes(output)
    finally:
        selector.close()
        process.stdout.close()
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()

def read_tree_file(root, commit, path, maximum):
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError
    size = int(_git(root, ['cat-file', '-s', commit + ':' + path], maximum=32))
    if size > maximum:
        raise ValueError
    return _git(root, ['show', commit + ':' + path], maximum=maximum)

def has_8_tag(root):
    try:
        tags = _git(root, ['tag', '--list', 'v8.*'], maximum=32768).decode('ascii').splitlines()
        return any((re.fullmatch('v8\\.(?:0|[1-9][0-9]*)\\.(?:0|[1-9][0-9]*)(?:-(?:alpha|beta|rc)[0-9.-]*)?', tag) for tag in tags))
    except (OSError, ValueError, subprocess.SubprocessError):
        return False

def extract_source_version(raw, version_raw=None):
    """Read the one literal FastAPI application version without executing target code."""
    import ast
    try:
        if isinstance(raw, bytes):
            raw = raw.decode('utf-8')
        tree = ast.parse(raw)
        versions = []
        imported = any(isinstance(node, ast.ImportFrom) and node.module == 'src' and any(alias.name == '__version__' and alias.asname is None for alias in node.names) for node in tree.body)
        source_version = None
        if imported and version_raw is not None:
            metadata = ast.parse(version_raw.decode('utf-8') if isinstance(version_raw, bytes) else version_raw)
            assignments = [node for node in metadata.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
            if len(assignments) == 1 and len(assignments[0].targets) == 1 and isinstance(assignments[0].value, ast.Constant):
                source_version = assignments[0].value.value
            if any(isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name) and node.target.id == '__version__' for node in metadata.body):
                source_version = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI':
                for argument in node.keywords:
                    if argument.arg == 'version':
                        versions.append(argument.value.value if isinstance(argument.value, ast.Constant) else source_version if isinstance(argument.value, ast.Name) and argument.value.id == '__version__' else None)
        if len(versions) == 1 and isinstance(versions[0], str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', versions[0]):
            return versions[0]
    except (SyntaxError, ValueError, UnicodeError, RecursionError):
        pass
    return None


def resolve_target(root, selection, resolver):
    unknown = dict(state='unknown', ref=None, commit=None, reason='target_unavailable', version=None, readiness_raw=None)
    if selection is None:
        return unknown
    try:
        ref = validate_selection(selection)['ref']
        commit = resolver(ref)
        if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40}', commit):
            return unknown
        raw = read_tree_file(root, commit, 'admin_ui/backend/main.py', 256 * 1024)
        version = extract_source_version(raw)
        if version is None:
            try:
                version = extract_source_version(raw, read_tree_file(root, commit, 'src/__init__.py', 16384))
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        if version is None:
            return unknown
        readiness = None
        if version.startswith('8.') and has_8_tag(root):
            try:
                readiness = read_tree_file(root, commit, 'updater/upgrade-readiness.json', 32768)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        return dict(state='resolved', ref=ref, commit=commit, reason='target_resolved', version=version, readiness_raw=readiness)
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError):
        return unknown

def tool_identity():
    """Read the release-generated descriptor packaged beside immutable Admin code."""
    try:
        from services import upgrade_prep_receipt
        binding = upgrade_prep_receipt.canonical().binding
        raw = binding._read(Path('/app/upgrade_prep_tool_identity.json'), 16384)
        value = json.loads(raw, object_pairs_hook=binding._unique)
        binding._keys(value, ('schema_version', 'release', 'commit', 'modules_sha256'))
        binding._require(type(value['schema_version']) is int and value['schema_version'] == 1)
        tool = {name: value[name] for name in ('release', 'commit', 'modules_sha256')}
        binding._tool(tool)
        return tool
    except (OSError, ValueError):
        return None


def prerequisite_versions(source_commit=None):
    """Observe Web helper CLI metadata for the installed source, plus Docker/Compose."""
    import main
    helper = source_helper(source_commit) if source_commit else None
    result = dict(source_version=main.app.version, cli_version=helper['cli_version'] if helper else None, docker_version=None, compose_version=None, _helper=helper)
    for key, args in (('docker_version', ['docker', 'version', '--format', '{{.Server.Version}}']), ('compose_version', ['docker', 'compose', 'version', '--short'])):
        try:
            value = subprocess.run(args, capture_output=True, timeout=3)
            text = value.stdout.decode().strip().lstrip('v')
            if value.returncode == 0 and len(text) < 64:
                canonical('readiness')._runtime_version(text)
                result[key] = text
        except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
            pass
    return result

def source_helper(source_commit):
    """Inspect one existing helper built from the installed source; pin its immutable ID."""
    from api import system
    client = None
    try:
        client = system.docker.from_env(timeout=2)
        image = client.images.get(system._updater_image_tag_for_sha(source_commit))
        labels = getattr(image, 'labels', None) or {}
        if source_commit not in (labels.get('aava.updater.sha'), labels.get('org.opencontainers.image.revision')):
            return None
        value = labels.get('org.ava.cli.version')
        if isinstance(value, str) and value.startswith('v'):
            value = value[1:]
        identity = getattr(image, 'id', None)
        if (not isinstance(value, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value)
                or not isinstance(identity, str) or not re.fullmatch('sha256:[0-9a-f]{64}', identity)):
            return None
        return dict(image_id=identity, cli_version=value, source_commit=source_commit)
    except Exception:
        return None
    finally:
        if client is not None:
            system._close_update_client(client)


def updater_cli_version(source_commit):
    helper = source_helper(source_commit)
    return helper['cli_version'] if helper else None


def record_directory(root, *, create=False):
    return scoped_directory(root, 'data/upgrade-prep', create=create, private=True)

def current_record(root, binding, stamp):
    record = canonical('record')
    public = dict(id=None, expires_at=None, state='absent')
    value = None
    try:
        directory = record_directory(root)
        value = record.read_record(directory, owner_uid=os.geteuid(), now=stamp)
        public = dict(id=value['record_id'], expires_at=value['expires_at'], state='valid' if value['binding'] == binding else 'changed')
    except (ValueError, HTTPException):
        try:
            value = record._decode(_read_state(Path(root) / 'data/upgrade-prep/8.0.json'))
            record.validate_record(value, now=value['created_at'])
            public = dict(id=value['record_id'], expires_at=value['expires_at'], state='expired')
        except (OSError, ValueError, KeyError, TypeError):
            value = None
    return (value, public)

def record_jobs(root, record_id):
    from services import update_job_control
    directory = Path(root) / '.agent/updates/jobs'
    result = []
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError
        entries = list(directory.iterdir())
        if len(entries) > 4096:
            raise ValueError
        for path in entries:
            if path.suffix != '.json' or not re.fullmatch('[0-9a-f]{32}', path.stem):
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024:
                raise ValueError
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                value = json.loads(os.read(fd, 1024 * 1024 + 1))
                if file_identity(os.fstat(fd)) != file_identity(info) or file_identity(path.lstat()) != file_identity(info):
                    raise ValueError
            finally:
                os.close(fd)
            if value.get('prep_record_id') == record_id:
                result.append(value)
        if len(result) > 1:
            raise ValueError
        return result
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError):
        raise HTTPException(409, 'AVA cannot confirm the previous update. Check Recent Runs before continuing.') from None

async def collect(root, database, users, engine_profile, *, selection=None, target=None, fresh=False):
    import asyncio
    from api import system
    from services import upgrade_prep
    initial = load_selection(root) if selection is None else selection
    target = target or await system._update_docker_io(resolve_target, root, initial, system._resolve_update_ref_sha)
    source = await system._update_docker_io(system._current_project_head_sha)
    tool = await system._update_docker_io(tool_identity)
    value = await upgrade_prep.read_installed_preparation_observations(root, database, users, engine_profile=engine_profile, source_commit=source, tool_identity=tool)
    versions = await system._update_docker_io(prerequisite_versions, source)
    helper = versions.pop('_helper', None)
    readiness = canonical('readiness').parse_readiness(target['readiness_raw'], target_commit=target['commit'], **versions) if target['commit'] else dict(state='unknown', reason='target_readiness_unavailable', evidence_sha256=None)
    observations = dict(value['observations'])
    from services import update_preflight
    server_ok = False
    resource_preflight = None
    host_root = None
    try:
        host_root = await system._update_docker_io(system._project_host_root_from_admin_ui_container)
        policy = update_preflight.check if fresh else update_preflight.preview
        profile_context = ({'source_commit': source, 'target_commit': target['commit']}
                           if target['commit'] is not None else {})
        measured = await system._update_docker_io(policy, host_root, ('installed',), **profile_context)
        from services.upgrade_prep_capacity import project as project_capacity
        resource_preflight = project_capacity(measured)
        server_ok = True
    except HTTPException as error:
        from services.upgrade_prep_capacity import project as project_capacity
        resource_preflight = project_capacity(getattr(error, 'resource_preflight', None))
    # A record is created after collection: its observations must not be newer
    # than the report timestamp when awaited work crosses a second boundary.
    server_stamp = now()
    observations['server'] = dict(state='pass' if server_ok else 'not_observed', reason='server_available' if server_ok else 'server_unavailable', checked_at=server_stamp)
    from services.upgrade_prep_ownership import observe as observe_ownership
    ownership = await system._update_docker_io(observe_ownership, root)
    observations['ownership'] = dict(ownership, checked_at=now())
    stamp = now()
    observations['target'] = dict(state='pass' if readiness['state'] == 'pass' else 'not_observed' if readiness['state'] == 'unknown' else 'fail', reason=readiness['reason'], checked_at=stamp)
    backup = value.get('backup') or dict(state='not_verified', reason='backup_unavailable', receipt=None, path=None, completed_at=None, age_seconds=None, provenance='none')
    observations['backup'] = dict(state='pass' if backup['state'] == 'verified' else 'not_observed', reason='backup_verified' if backup['state'] == 'verified' else 'backup_unavailable', checked_at=stamp)
    binding = None
    try:
        binding = dict(value['receipt_binding'], target_ref=target['ref'], target_commit=target['commit'], readiness_evidence_sha256=readiness['evidence_sha256'])
        binding['selection_sha256'] = digest(dict(schema_version=1, updates=initial, compose_selection_sha256=binding['selection_sha256']))
        canonical('record').validate_binding(binding)
    except (KeyError, ValueError, TypeError):
        binding = None
    stable = initial == load_selection(root)
    projected = upgrade_prep._canonical().build_report(observations)
    required = {'server', 'ownership', 'accounts', 'config_agents', 'active_calls', 'target'}
    valid = bool(binding and helper and stable and readiness['state'] == 'pass' and all(item['state'] == 'pass' for item in projected['items'] if item['id'] in required))
    existing, public_record = current_record(root, binding, stamp)
    if existing is not None:
        jobs = await system._update_docker_io(record_jobs, root, existing['record_id'])
        if jobs:
            public_record['state'] = 'admitted'
    generation = canonical('record').generation(binding) if binding else digest(dict(schema_version=1, selection=initial, target={k: target[k] for k in ('state', 'ref', 'commit')}, source=source))
    receipt = backup.get('receipt') or {}
    public_backup = dict(state=backup['state'], reason=backup['reason'],
                         path=receipt.get('path'), completed_at=receipt.get('completed_at'),
                         age_seconds=receipt.get('age_seconds'), provenance=receipt.get('provenance', 'none'))
    if existing is not None and public_record['state'] == 'valid' and existing['backup']['state'] == 'own' and backup['state'] != 'verified':
        public_backup.update(state='own_backup', reason='own_backup_acknowledged')
    notes = ('account_migration_not_included',) if readiness.get('account_migration') == 'not_included' else ()
    report = upgrade_prep._canonical().build_report_v2(observations, checked_at=stamp, generation=generation, target=target, backup=public_backup, record=public_record, can_record=valid, target_note_ids=notes)
    report['resource_preflight'] = resource_preflight
    return dict(report=report, binding=binding, observations=observations, backup=backup, existing=existing, selection=initial, target=target, source_helper=helper)

def refusal_for(context):
    if context['observations'].get('active_calls', {}).get('reason') == 'calls_active':
        return 'Wait for active calls to finish, then check again.'
    if context['observations'].get('target', {}).get('reason') == 'target_readiness_unavailable':
        return UNAVAILABLE
    return 'The preparation checks need attention. Check again.'


async def create_record(root, database, users, engine_profile, request):
    from api import system
    import asyncio
    record = canonical('record')
    context = await collect(root, database, users, engine_profile, fresh=True)
    if request['generation'] != context['report']['generation']:
        raise HTTPException(409, CHANGED)
    if not context['report']['can_record']:
        raise HTTPException(409, refusal_for(context))
    existing = context['existing']
    if existing and existing['request_id'] == request['request_id']:
        try:
            record.make_record(request, context['binding'], existing['readiness'], existing['backup'], now=context['report']['checked_at'], existing=existing)
        except record.VerifiedBackupConflict as error:
            raise HTTPException(409, str(error)) from None
        except ValueError:
            raise HTTPException(409, CHANGED) from None
        return context['report']['record']
    await system._update_docker_io(system._reserve_update_job)
    if existing and await system._update_docker_io(record_jobs, root, existing['record_id']):
        if existing['request_id'] == request['request_id']:
            return context['report']['record']
    private_backup = context['backup'].get('receipt') if context['backup']['state'] == 'verified' else dict(state='none')
    if private_backup:
        private_backup = {k: private_backup[k] for k in ('receipt_id', 'file_sha256', 'file_identity', 'completed_at')} | {'state': 'verified'} if context['backup']['state'] == 'verified' else private_backup
    try:
        value = record.make_record(request, context['binding'], {name: {k: entry[k] for k in ('state', 'reason', 'checked_at')} for name, entry in context['observations'].items()}, private_backup, now=context['report']['checked_at'], existing=existing)
        directory = record_directory(root, create=True)
        await system._update_docker_io(record.write_record, directory, value, owner_uid=os.geteuid(), now=context['report']['checked_at'])
    except record.VerifiedBackupConflict as error:
        raise HTTPException(409, str(error)) from None
    except record.Conflict:
        raise HTTPException(409, CHANGED) from None
    except (OSError, ValueError):
        raise HTTPException(409, 'Saving this check is unconfirmed. Check again before continuing.') from None
    return dict(id=value['record_id'], expires_at=value['expires_at'], state='valid')

async def update_target(root, ref):
    import asyncio
    from api import system
    selection = load_selection(root)
    if selection is None or selection['ref'] != ref:
        selection = dict(schema_version=1, mode='advanced', ref=ref)
    return await system._update_docker_io(resolve_target, root, selection, system._resolve_update_ref_sha)

def source_version(root, commit):
    raw = read_tree_file(root, commit, 'admin_ui/backend/main.py', 256 * 1024)
    value = extract_source_version(raw)
    if value is None:
        value = extract_source_version(raw, read_tree_file(root, commit, 'src/__init__.py', 16384))
    return value

async def bridge_required(root, target):
    from api import system
    if target.get('state') != 'resolved' or not target.get('version'):
        raise HTTPException(409, 'AVA could not verify the selected update version. Refresh the update preview, then try again.')
    major = int(target['version'].split('.')[0])
    if major < 8:
        return False
    if major != 8:
        raise HTTPException(409, 'This AVA version cannot prepare the selected major upgrade. Follow its published upgrade guide.')
    source = await system._update_docker_io(system._current_project_head_sha)
    try:
        version = await system._update_docker_io(source_version, root, source)
        parts = tuple(int(part) for part in version.split('.'))
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        raise HTTPException(409, 'AVA could not verify the installed source version. Check the installation before updating.') from None
    if parts[0] == 8:
        return False
    if parts[0] != 7 or parts < (7, 7, 7):
        raise HTTPException(409, 'Update to AVA 7.7.7 first, then run Prepare for 8.0 before selecting this upgrade.')
    return True

async def admit_update(root, target, body):
    """Called under control.lock, before reserving or preparing any updater image."""
    import asyncio
    from api import upgrade_prep
    if target['state'] != 'resolved':
        raise HTTPException(409, 'AVA could not verify the selected update version. Refresh the update preview, then try again.')
    if not await bridge_required(root, target):
        return None
    selected = upgrade_prep._selection()
    selection = load_selection(root)
    if selection is None or selection['ref'] != target['ref']:
        raise HTTPException(409, CHANGED)
    context = await collect(*selected, selection=selection, target=target, fresh=True)
    existing = context['existing']
    if existing is None:
        raise HTTPException(409, 'Run Prepare for 8.0 before updating.')
    jobs = await asyncio.to_thread(record_jobs, root, existing['record_id'])
    body_digest = digest(body)
    if jobs:
        job = jobs[0]
        if job.get('prep_submission_sha256') == body_digest and job.get('target_commit') == target['commit'] and (job.get('prep_request_id') == existing['request_id']):
            return dict(replay_job_id=job['job_id'])
        raise HTTPException(409, 'This check has already been used. Check Recent Runs, then prepare again for a new update.')
    if context['report']['record']['state'] == 'expired':
        raise HTTPException(409, EXPIRED)
    if context['report']['record']['state'] != 'valid':
        raise HTTPException(409, CHANGED)
    if not context['report']['can_record']:
        raise HTTPException(409, refusal_for(context))
    if existing['backup']['state'] == 'verified':
        current_backup = context['backup'].get('receipt') or {}
        bound = {key: value for key, value in existing['backup'].items() if key != 'state'}
        if context['backup']['state'] != 'verified' or any(current_backup.get(key) != value for key, value in bound.items()):
            raise HTTPException(409, CHANGED)
    return dict(prep_record_id=existing['record_id'], prep_request_id=existing['request_id'], prep_mode=selection['mode'], updater_image_id=context['source_helper']['image_id'], source_commit=existing['binding']['source_commit'], target_commit=target['commit'], backup_state=existing['backup']['state'], preparation_generation=context['report']['generation'], prep_submission_sha256=body_digest)


async def replay_update(root, body):
    """Reconcile original authority before resolving mutable refs or reobserving migrated config."""
    import asyncio
    from api import system
    existing, _ = await system._update_docker_io(current_record, root, None, now())
    if existing is None:
        return None
    jobs = await system._update_docker_io(record_jobs, root, existing['record_id'])
    if not jobs:
        return None
    job = jobs[0]
    binding = existing['binding']
    source = await system._update_docker_io(system._current_project_head_sha)
    valid = (job.get('prep_submission_sha256') == digest(body)
             and job.get('prep_request_id') == existing['request_id']
             and job.get('source_commit') == binding['source_commit']
             and job.get('target_commit') == binding['target_commit']
             and source in (binding['source_commit'], binding['target_commit']))
    if not valid:
        # Only an exact retry can reuse old authority. A different submission
        # still passes target-specific admission and the active-job reservation.
        return None
    return job['job_id']
