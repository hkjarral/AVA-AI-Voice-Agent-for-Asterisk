"""Trusted host-side preparation collector and existing updater-job admission.

This file runs from the CLI's private embedded bundle. Native Go adapters own
YAML/dotenv decoding through a bounded private pipe. No installed Python code is
imported and no archive is opened. prepare-8 never changes application settings
or call data; its report may create the private preparation directory.
"""
import argparse
import ast
import base64
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
import pwd
from pathlib import Path
import re
import secrets
import selectors
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import urllib.request


def module(name):
    spec = importlib.util.spec_from_file_location('_host_prepare_' + name, Path(__file__).with_name(name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


record = module('record')
readiness = module('readiness')
receipt = module('receipt')
report = module('report')
PREFIX = 'com.docker.compose.'
SHA = re.compile('[0-9a-f]{40}')
CONTROL_FD = None
SAFE_ITEMS = ('server', 'ownership', 'accounts', 'config_agents', 'active_calls')
REQUIRED_ITEMS = ('server', 'ownership', 'accounts', 'active_calls')


class Refused(ValueError):
    pass


class DataOwnerMismatch(Refused):
    pass


def installer_data(info):
    # install.sh shares the setgid directory with the host Asterisk account.
    # Do not guess its numeric group or extend this exception to remapped IDs.
    if (stat.S_ISDIR(info.st_mode) and info.st_uid == 1000 and info.st_gid > 0
            and stat.S_IMODE(info.st_mode) == 0o2775):
        try:
            return pwd.getpwnam('asterisk').pw_gid == info.st_gid
        except (KeyError, OSError):
            pass
    return False


def check_data_owner(info, admin_ids):
    if admin_ids == [info.st_uid, info.st_gid]:
        return
    if admin_ids == [1000, 1000] and installer_data(info):
        return
    raise DataOwnerMismatch('Check data/ ownership. Expected the Admin user and group or the standard '
                            'installer layout with the Asterisk group. See the upgrade guide.')


class AdmissionUncertain(Refused):
    def __init__(self):
        super().__init__('Update admission is unconfirmed. Check Recent Runs before continuing.')


def require(condition, message='Preparation is unavailable. Check the server and try again.'):
    if not condition:
        raise Refused(message)


def stamp():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def command(args, *, maximum=1024*1024, timeout=5, cwd=None):
    """Bounded owned subprocess; no child output or argv becomes operator prose."""
    process = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
    selector = selectors.DefaultSelector()
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            require(remaining > 0 and selector.select(remaining))
            part = os.read(process.stdout.fileno(), min(65536, maximum+1-len(output)))
            if not part:
                break
            output.extend(part)
            require(len(output) <= maximum)
        require(process.wait(timeout=max(.001, deadline-time.monotonic())) == 0)
        return bytes(output)
    finally:
        selector.close()
        process.stdout.close()
        if process.poll() is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        process.wait()


def git(root, *args, maximum=32768):
    return command(['git', '-c', 'safe.directory='+str(root), *args], maximum=maximum, cwd=str(root))


def read_tree(root, commit, path, maximum):
    require(type(commit) is str and SHA.fullmatch(commit))
    reference = commit + ':' + path
    size = int(git(root, 'cat-file', '-s', reference, maximum=32))
    require(0 <= size <= maximum)
    return git(root, 'show', reference, maximum=maximum)


def declared_version(raw, read_metadata):
    """Resolve only a literal or the declared src version, without executing code."""
    tree = ast.parse(raw)
    values = [key.value for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI'
              for key in node.keywords if key.arg == 'version']
    if len(values) != 1:
        raise ValueError('ambiguous application version')
    value = values[0]
    if isinstance(value, ast.Name) and value.id == '__version__':
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == 'src'
                   for alias in node.names if alias.name == '__version__' and alias.asname is None]
        if len(imports) != 1 or any(isinstance(node, ast.Name) and node.id == '__version__' and isinstance(node.ctx, ast.Store) for node in ast.walk(tree)):
            raise ValueError('unverified application version binding')
        metadata = ast.parse(read_metadata())
        assignments = [node for node in metadata.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
        if len(assignments) != 1 or len(assignments[0].targets) != 1:
            raise ValueError('ambiguous source version')
        value = assignments[0].value
    text = getattr(value, 's', getattr(value, 'value', None)) if isinstance(value, getattr(ast, 'Str', getattr(ast, 'Constant', ()))) else None
    if not isinstance(text, str) or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', text) is None:
        raise ValueError('unverified application version')
    return text


def tree_version(root, commit):
    try:
        return declared_version(read_tree(root, commit, 'admin_ui/backend/main.py', 256*1024),
            lambda: read_tree(root, commit, 'src/__init__.py', 4096))
    except (ValueError, SyntaxError):
        raise Refused('Cannot verify the selected application version.') from None


def cli_meets_floor(actual, minimum):
    try:
        return readiness._observed_cli_version(actual) >= readiness._version(minimum) + (1,)
    except ValueError:
        return False


def require_source(version):
    require((7, 7, 7) <= readiness._version(version) < (8, 0, 0),
            'This server runs AVA '+version+'. Update to 7.7.7 first, run Prepare for 8.0, then update to 8.0. Use Updates → Advanced → release/7.7 or `agent update --ref v7.7.7`. Nothing was changed.')


def can_admit(observations, target_state, *, skip_prepare=False):
    return ((target_state == 'pass' or skip_prepare)
            and all(observations.get(name, {}).get('state') == 'pass' for name in REQUIRED_ITEMS))


def adapter(kind, **values):
    """The Go parent accepts only these fixed requests and never prints them."""
    request = dict(schema_version=1, kind=kind, **values)
    raw = json.dumps(request, separators=(',', ':'), allow_nan=False).encode()
    require(len(raw) <= 2*1024*1024)
    sys.stdout.buffer.write(raw+b'\n')
    sys.stdout.buffer.flush()
    raw = sys.stdin.buffer.readline(512*1024+1)
    require(len(raw) <= 512*1024 and raw.endswith(b'\n'))
    result = json.loads(raw)
    require(type(result) is dict)
    return result


class Sources:
    """Retained no-follow handles bracket source bytes and absent witnesses."""
    def __init__(self, root):
        self.root = Path(root)
        require(self.root.is_absolute() and self.root.resolve(strict=True) == self.root)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.directories = {(): (fd, os.fstat(fd))}
        self.files = {}
        self.missing = set()
        self.database_directories = set()
        self.total = 0
        require(not os.fstat(fd).st_mode & 0o002)

    def directory(self, parts):
        parts = tuple(parts)
        if parts in self.directories:
            return self.directories[parts][0]
        parent = self.directory(parts[:-1])
        if parent is None:
            return None
        try:
            before = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            self.missing.add(parts)
            return None
        require(stat.S_ISDIR(before.st_mode) and len(self.directories)+len(self.files) < 384)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        require(receipt.identity(os.fstat(fd)) == receipt.identity(before))
        self.directories[parts] = (fd, before)
        return fd

    def read(self, name, maximum=1024*1024, *, selected=False):
        parts = tuple(Path(name).parts)
        require(parts and len(parts) <= 10 and not Path(name).is_absolute()
                and all(p not in ('', '.', '..') for p in parts))
        if parts in self.files:
            return self.files[parts][2]
        require(len(self.files) < 256)
        parent = self.directory(parts[:-1])
        if parent is None:
            return None
        try:
            before = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            self.missing.add(parts)
            return None
        require(stat.S_ISREG(before.st_mode) and before.st_size <= maximum)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        self.files[parts] = (fd, before, None)
        require(receipt.identity(os.fstat(fd)) == receipt.identity(before))
        raw = bytearray()
        while len(raw) <= maximum:
            chunk = os.read(fd, min(65536, maximum+1-len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
        self.total += len(raw)
        require(len(raw) == before.st_size and len(raw) <= maximum and self.total <= 8*1024*1024)
        self.files[parts] = (fd, before, bytes(raw))
        return bytes(raw)

    def inventory(self, selected):
        names = set(selected)
        def tree(parts):
            fd = self.directory(parts)
            if fd is None:
                return
            entries = sorted(os.listdir(fd))
            require(len(entries) <= 256)
            for name in entries:
                path = parts+(name,)
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                require(info.st_dev == self.directories[()][1].st_dev)
                if stat.S_ISDIR(info.st_mode):
                    tree(path)
                elif name.endswith(('.db', '.sqlite', '.sqlite3', '-wal', '-shm', '-journal')):
                    continue
                else:
                    require(stat.S_ISREG(info.st_mode))
                    names.add('/'.join(path))
                require(len(names) <= 256)
        tree(('config',))
        result = []
        for name in sorted(names):
            raw = self.read(name)
            if raw is not None:
                result.append(dict(path=name, type='file', sha256=hashlib.sha256(raw).hexdigest()))
        return result

    def check(self):
        require(receipt.identity(os.lstat(self.root)) == receipt.identity(self.directories[()][1]))
        for parts, (fd, before) in self.directories.items():
            # The canonical SQLite family witness permits empty WAL/SHM
            # housekeeping. Pin its parent ownership/name edges, not mtime.
            def identity(info):
                value = receipt.identity(info)
                return value[:5] if parts in self.database_directories else value
            require(identity(os.fstat(fd)) == identity(before))
            if parts:
                require(identity(os.stat(parts[-1], dir_fd=self.directories[parts[:-1]][0], follow_symlinks=False)) == identity(before))
        for parts, (fd, before, _) in self.files.items():
            require(receipt.identity(os.fstat(fd)) == receipt.identity(before) and receipt.identity(os.stat(parts[-1], dir_fd=self.directories[parts[:-1]][0], follow_symlinks=False)) == receipt.identity(before))
        for parts in self.missing:
            parent = self.directory(parts[:-1])
            if parent is not None:
                try:
                    os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise Refused('Something changed since this check. Check again.')

    def close(self):
        for fd, _, _ in self.files.values():
            os.close(fd)
        for fd, _ in self.directories.values():
            os.close(fd)


def docker(*args, maximum=1024*1024):
    return json.loads(command(['docker', *args], maximum=maximum))


def environment(rows):
    require(type(rows) is list and len(rows) <= 4096)
    result = {}
    for row in rows:
        require(type(row) is str and '=' in row)
        key, value = row.split('=', 1)
        require(key not in result)
        result[key] = value
    return result


def snapshot(root, *, host_processes=True):
    endpoint = os.environ.get('DOCKER_HOST', 'unix:///var/run/docker.sock')
    require(endpoint.startswith('unix:///') and '?' not in endpoint and '#' not in endpoint)
    require(stat.S_ISSOCK(os.stat(endpoint[7:]).st_mode))
    info = docker('info', '--format', '{{json .}}')
    require(info.get('OSType') == 'linux' and 'docker desktop' not in str(info.get('OperatingSystem', '')).lower())
    daemon = info.get('ID')
    require(type(daemon) is str and 0 < len(daemon) <= 256)
    def ids(label):
        raw = command(['docker', 'ps', '-a', '--filter', 'label='+label, '--format', '{{.ID}}'], maximum=32768)
        rows = raw.decode('ascii').splitlines()
        require(0 < len(rows) <= 128 and all(re.fullmatch('[0-9a-f]{12,64}', row) for row in rows))
        return rows
    first = docker('inspect', *ids(PREFIX+'project.working_dir='+str(root)))
    require(type(first) is list and first)
    projects = {row.get('Config', {}).get('Labels', {}).get(PREFIX+'project') for row in first}
    require(len(projects) == 1)
    project = projects.pop()
    require(type(project) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,200}', project))
    rows = docker('inspect', *ids(PREFIX+'project='+project))
    require(type(rows) is list and 0 < len(rows) <= 128)
    services = {}
    files = envfiles = None
    for row in rows:
        label = row.get('Config', {}).get('Labels', {})
        require(label.get(PREFIX+'project') == project and label.get(PREFIX+'project.working_dir') == str(root))
        selected = []
        for raw in (label.get(PREFIX+'project.config_files'), label.get(PREFIX+'project.environment_file') or str(root)+'/.env'):
            require(type(raw) is str and len(raw) <= 16384)
            paths = raw.split(',')
            require(0 < len(paths) <= 16 and len(paths) == len(set(paths)))
            require(all(path.startswith(str(root)+'/') and os.path.normpath(path) == path for path in paths))
            selected.append([path[len(str(root))+1:] for path in paths])
        if files is not None:
            require(selected == [files, envfiles])
        files, envfiles = selected
        name = label.get(PREFIX+'service')
        require(type(name) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,200}', name)
                and name not in services and str(label.get(PREFIX+'oneoff')).lower() in ('false', 'none'))
        require(re.fullmatch('[0-9a-f]{64}', row.get('Id', '')) and re.fullmatch('sha256:[0-9a-f]{64}', row.get('Image', '')))
        require(row.get('State', {}).get('Status') in ('running', 'exited', 'created'))
        # Docker may reorder inspect Mounts between reads of the same
        # container. Preserve every record and duplicate. Other lists such
        # as Compose file order remain significant for admission.
        if isinstance(row.get('Mounts'), list):
            row['Mounts'] = sorted(row['Mounts'], key=lambda mount: json.dumps(mount, sort_keys=True))
        services[name] = row
    require(envfiles == ['.env'] and 'admin_ui' in services and 'ai_engine' in services)
    if not host_processes:
        require(services['ai_engine'].get('Name') == '/ai_engine')
    for name, destination in (('admin_ui', '/app/project'), ('ai_engine', '/app/config')):
        row = services[name]
        require(row['State'].get('Running') is True and row.get('HostConfig', {}).get('NetworkMode') == 'host')
        pid = row['State'].get('Pid')
        require(type(pid) is int and pid > 0)
        mounts = [m for m in row.get('Mounts', []) if m.get('Destination') == destination]
        expected = str(root) if name == 'admin_ui' else str(root/'config')
        require(len(mounts) == 1 and mounts[0].get('Type') == 'bind' and mounts[0].get('Source') == expected)
        if host_processes:
            observed = os.stat('/proc/'+str(pid)+'/root'+destination)
            local = os.stat(expected)
            require((observed.st_dev, observed.st_ino) == (local.st_dev, local.st_ino))
            require(os.stat('/proc/'+str(pid)+'/ns/net').st_ino == os.stat('/proc/self/ns/net').st_ino)
    selection = dict(daemon_id=daemon, project=project, ordered_compose_files=files, ordered_environment_files=envfiles)
    selection['selection_sha256'] = receipt.binding.digest_json(dict(selection, compose_environment={}))
    selection['prior_runtime_sha256'] = receipt.binding.digest_json(dict(services={
        name:[row['Id'],row['Image'],row['State']['Running']] for name,row in services.items()}, preserved_stopped=[]))
    maps = {}
    host_ids = None
    if host_processes:
        pid = services['admin_ui']['State']['Pid']
        with open('/proc/'+str(pid)+'/status', 'rb') as stream:
            status = stream.read(65537)
        require(len(status) <= 65536)
        uid = re.search(rb'^Uid:\s+[0-9]+\s+([0-9]+)', status, re.MULTILINE)
        gid = re.search(rb'^Gid:\s+[0-9]+\s+([0-9]+)', status, re.MULTILINE)
        require(uid and gid)
        host_ids = [int(uid[1]),int(gid[1])]
        # Namespace mapping qualifies receipt provenance only. Its absence
        # cannot invalidate independently observed source/runtime ownership.
        try:
            for name in ('uid_map', 'gid_map'):
                with open('/proc/'+str(pid)+'/'+name, 'rb') as stream:
                    raw = stream.read(16385)
                require(len(raw) <= 16384)
                maps[name] = raw.decode('ascii')
        except (OSError,ValueError,UnicodeError):
            maps = {}
    return dict(selection=selection, services=services, maps=maps,
                admin_host_ids=host_ids,docker_version=info.get('ServerVersion'))


def source_metadata(sources):
    result = {'schema_version': 1}
    references = {}
    for role, name in (('main', 'config/ai-agent.yaml'), ('local', 'config/ai-agent.local.yaml')):
        raw = sources.read(name)
        result[role] = (dict(schema_version=1, source_state='missing') if raw is None else
                        adapter('yaml_metadata', source=base64.b64encode(raw).decode('ascii')))
        if raw is not None:
            paths=adapter('credential_paths',source=base64.b64encode(raw).decode('ascii'))
            for provider,fields in paths.items():
                require(type(fields) is dict)
                for field,path in fields.items():
                    references[(provider,field)]=(role,path)
    contexts = []
    directory = sources.directory(('config', 'contexts'))
    if directory is not None:
        names = sorted(os.listdir(directory))
        require(len(names) <= 256)
        for name in names:
            if name.startswith('.') or not name.endswith(('.yaml', '.yml')):
                continue
            raw = sources.read('config/contexts/'+name)
            value = adapter('context_metadata', source=base64.b64encode(raw).decode('ascii'))
            require(value.get('source_state') == 'observed')
            if value.get('context') is not None:
                contexts.append(value['context'])
    result['external'] = dict(schema_version=1, source_state='observed', contexts=contexts)
    return result,references


def credential_files(sources,inputs,references,required):
    require(len(required)<=128)
    for entry in required:
        role,raw=references[(entry['provider'],entry['field'])]
        require(type(raw) is str and len(raw)<=4096 and '$' not in raw)
        raw=raw.strip()
        present=False
        if raw:
            prefix='/app/project/secrets/'
            require(raw.startswith(prefix) and os.path.normpath(raw)==raw and '\x00' not in raw)
            data=sources.read('secrets/'+raw[len(prefix):],64*1024)
            present=bool(data.decode('utf-8').strip()) if data is not None else False
        selected=next(item['fields'] for item in inputs[role]['providers'] if item['name']=={'value':entry['provider']})
        selected[entry['field']]={'file_state':'present' if present else 'missing'}


def agents_database(root, runtime, sources):
    """Translate both inspected runtime DB paths through their actual bind mounts.

    Default and relocated files are supported only inside this installation's
    data directory. A shadow mount, disagreement or unsafe path is unknown.
    """
    data = root/'data'
    resolved = []
    for service in ('admin_ui', 'ai_engine'):
        row = runtime['services'][service]
        configured = environment(row['Config']['Env']).get('AGENTS_DB_PATH', '/app/data/operator/agents.db')
        require(type(configured) is str and 0 < len(configured) <= 4096
                and os.path.isabs(configured) and os.path.normpath(configured) == configured
                and not any(ord(char) < 32 for char in configured))
        candidates = []
        mounts = row.get('Mounts')
        require(type(mounts) is list and len(mounts) <= 128)
        for mount in mounts:
            destination = mount.get('Destination')
            require(type(destination) is str and os.path.isabs(destination)
                    and os.path.normpath(destination) == destination)
            if configured == destination or configured.startswith(destination.rstrip('/')+'/'):
                candidates.append(mount)
        require(bool(candidates))
        length = max(len(mount['Destination']) for mount in candidates)
        selected = [mount for mount in candidates if len(mount['Destination']) == length]
        require(len(selected) == 1)
        mount = selected[0]
        source = mount.get('Source')
        require(mount.get('Type') == 'bind' and mount.get('RW') is True
                and type(source) is str and os.path.isabs(source) and os.path.normpath(source) == source)
        path = Path(source)/Path(configured).relative_to(mount['Destination'])
        try:
            require(bool(path.relative_to(data).parts))
        except ValueError:
            raise Refused() from None
        relative = path.relative_to(root)
        require(2 <= len(relative.parts) <= 10)
        for depth in range(1, len(relative.parts)):
            parts = relative.parts[:depth]
            fd = sources.directory(parts)
            require(fd is not None)
            info = os.fstat(fd)
            require(info.st_dev == sources.directories[()][1].st_dev and not info.st_mode & 0o002)
            sources.database_directories.add(parts)
        resolved.append(path)
    require(resolved[0] == resolved[1])
    return resolved[0]


def collect(root, *, target_ref, target_commit, cli_version, selection, tool_identity=None):
    """One bracket of source/runtime observations, shared canonical assessment."""
    root = Path(root)
    checked = stamp()
    source = git(root, 'rev-parse', 'HEAD', maximum=64).decode('ascii').strip()
    require(SHA.fullmatch(source))
    source_version = tree_version(root, source)
    observations = {name:dict(state='not_observed', reason={
        'server':'server_unavailable', 'ownership':'ownership_unavailable', 'accounts':'accounts_unavailable',
        'config_agents':'config_inputs_unavailable', 'active_calls':'calls_unavailable'}[name], checked_at=checked) for name in SAFE_ITEMS}
    backup = receipt.unavailable('unavailable')
    current_binding = None
    sources = None
    runtime = None
    configuration_engine_dependent = False
    runtime_changed = False
    handles = []
    family = None
    database = None
    try:
        sources = Sources(root)
        runtime = snapshot(root)
        data_fd = sources.directory(('data',))
        require(data_fd is not None)
        data_info = os.fstat(data_fd)
        require(data_info.st_dev == os.fstat(sources.directories[()][0]).st_dev and not data_info.st_mode & 0o002)
        check_data_owner(data_info, runtime['admin_host_ids'])
        observations['server'] = dict(state='pass', reason='server_available', checked_at=checked)
        observations['ownership'] = dict(state='pass', reason='ownership_matches', checked_at=checked)
        admin_env = environment(runtime['services']['admin_ui']['Config']['Env'])
        users = admin_env.get('USERS_PATH', '/app/project/config/users.json')
        require(users == '/app/project/config/users.json')
        raw_users = sources.read('config/users.json', 256*1024)
        if raw_users is not None:
            observations['accounts'] = report.assess_accounts(json.loads(raw_users), checked_at=checked)
        inputs,references = source_metadata(sources)
        database = agents_database(root, runtime, sources)
        connection = None
        try:
            family = report._family_witness(database, handles)
            connection = sqlite3.connect(database.as_uri()+'?mode=ro', uri=True, timeout=.25, isolation_level=None)
            deadline = time.monotonic()+report.COLLECTION_SECONDS
            reason, counts = report._agent_rows(connection, deadline)
            if reason in ('agents_readable', 'agents_missing'):
                facts = report._agent_configuration(connection, deadline)
                baseline = report.assess_configuration(dict(inputs, schema_version=2,
                    environment=dict(schema_version=2, source_state='observed', process_profile='engine_container',
                        process={}, file=dict(schema_version=1, source_state='observed',
                            parser_profile='go_cli_first_binding', values={}))), facts, checked_at=checked)
                engine_independent = baseline['reason'] in report.ENGINE_INDEPENDENT_REASONS
                if engine_independent:
                    # An early static conclusion still needs its source/DB bracket.
                    try:
                        sources.check()
                    except (OSError, ValueError):
                        raise report._ChangedInput from None
                    report._check_family(database, family, handles)
                    observations['config_agents'] = baseline
                required = report.configuration_requirements(inputs, facts)
                if required.get('source_state') == 'too_large':
                    raise report._OversizedInput
                if required.get('source_state') == 'changed':
                    raise report._ChangedInput
                require(required.get('source_state') == 'observed')
                credential_files(sources,inputs,references,required['file_fields'])
                names = required['environment_names']
                env = sources.read('.env', 256*1024) or b''
                file_presence = adapter('env_metadata', source=base64.b64encode(env).decode('ascii'), names=names)
                engine_env = environment(runtime['services']['ai_engine']['Config']['Env'])
                process = adapter('process_presence', names=names,
                    environment={name:engine_env.get(name) for name in names})
                inputs = dict(inputs, schema_version=2, environment=dict(schema_version=2, source_state='observed',
                    process_profile='engine_container', process=process, file=file_presence))
                observations['config_agents'] = report.assess_configuration(inputs, facts, checked_at=checked)
                configuration_engine_dependent = not engine_independent
            else:
                observations['config_agents'] = report._observation(reason, checked, counts)
            report._check_family(database, family, handles)
        finally:
            if connection is not None:
                connection.close()
        # Calls and receipt availability are independent of configuration.
        try:
            engine_env = environment(runtime['services']['ai_engine']['Config']['Env'])
            inspected_env = runtime['services']['ai_engine']['Config']['Env']
            main_yaml = report.expand_listener_yaml((sources.read('config/ai-agent.yaml') or b'').decode('utf-8'), inspected_env).encode()
            local_yaml = report.expand_listener_yaml((sources.read('config/ai-agent.local.yaml') or b'').decode('utf-8'), inspected_env).encode()
            listener = adapter('health_listener', main=base64.b64encode(main_yaml).decode('ascii'),
                               local=base64.b64encode(local_yaml).decode('ascii'),
                               environment={name:engine_env.get(name) for name in ('HEALTH_BIND_HOST','HEALTH_BIND_PORT')})
            port = listener.get('port')
            require(type(port) is int and 1 <= port <= 65535)
            token = engine_env.get('HEALTH_API_TOKEN', '')
            require(type(token) is str and len(token) <= 4096 and all(32 <= ord(c) < 127 for c in token))
            headers = {'Authorization':'Bearer '+token} if token else {}
            request = urllib.request.Request('http://127.0.0.1:'+str(port)+'/sessions/stats', headers=headers)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=2) as response:
                value = json.loads(response.read(65537))
            count = value.get('active_calls')
            require(type(count) is int and 0 <= count <= 10000 and type(value.get('sessions')) is list and len(value['sessions']) == count)
            require(all(type(value.get(k)) is int and value[k] >= 0 for k in ('active_playbacks','provider_sessions')))
            observations['active_calls'] = dict(state='pass' if count == 0 else 'attention', reason='calls_idle' if count == 0 else 'calls_active', checked_at=checked, reachable=True, counts={'active_calls':count})
            chosen = runtime['selection']
            inventory = sources.inventory(chosen['ordered_compose_files']+chosen['ordered_environment_files']+['.env','config/ai-agent.yaml','config/ai-agent.local.yaml'])
            configuration = receipt.binding.configuration_binding(inventory, chosen)
            if tool_identity is not None:
                receipt.binding._tool(tool_identity)
                maps = runtime['maps']
                expected = dict(install_path=str(root), source_commit=source, tool=tool_identity, selection=chosen, configuration=configuration)
                if set(maps)=={'uid_map','gid_map'}:
                    backup = receipt.read_receipts(root, expected, dict(maps, reader_uid=1000, reader_gid=1000,
                        device=data_info.st_dev, visibility='host'), now=datetime.now(timezone.utc))
                current_binding = dict(install_path=str(root), source_commit=source, target_ref=target_ref, target_commit=target_commit,
                    daemon_id=chosen['daemon_id'], project=chosen['project'],
                    selection_sha256=receipt.binding.digest_json(dict(schema_version=1, updates=selection, compose_selection_sha256=chosen['selection_sha256'])),
                    prior_runtime_sha256=chosen['prior_runtime_sha256'], configuration=configuration,
                    tool_sha256=receipt.binding.digest_json(tool_identity))
        except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, subprocess.SubprocessError,
                report._ChangedInput, report._OversizedInput, report._UnavailableInput):
            current_binding = None
            backup = receipt.unavailable('unavailable')
            observations['active_calls'] = dict(state='not_observed', reason='calls_unavailable', checked_at=checked)
            observations['ownership'] = dict(state='not_observed', reason='ownership_unavailable', checked_at=checked)
    except DataOwnerMismatch:
        raise
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, sqlite3.Error, subprocess.SubprocessError,
            report._ChangedInput, report._OversizedInput, report._UnavailableInput) as error:
        current_binding = None
        backup = receipt.unavailable('unavailable')
        if isinstance(error, report._OversizedInput):
            observations['config_agents'] = report._unchecked('input_too_large')
        elif isinstance(error, report._ChangedInput):
            observations['config_agents'] = report._unchecked('input_changed')
        elif configuration_engine_dependent:
            observations['config_agents'] = report._observation('config_inputs_unavailable',checked)
        # Never preserve a previous call/ownership result outside its bracket.
        observations['active_calls'] = dict(state='not_observed', reason='calls_unavailable', checked_at=checked)
        observations['ownership'] = dict(state='not_observed', reason='ownership_unavailable', checked_at=checked)
    finally:
        # These witnesses must close even when calls, receipts or discovery fail.
        configuration_bracket_failed = False
        final_bracket_failed = False
        try:
            if sources is not None:
                try:
                    sources.check()
                except (OSError, ValueError):
                    raise report._ChangedInput from None
            if family is not None:
                report._check_family(database, family, handles)
        except report._OversizedInput:
            observations['config_agents'] = report._unchecked('input_too_large')
            configuration_bracket_failed = final_bracket_failed = True
        except (report._ChangedInput, OSError):
            observations['config_agents'] = report._unchecked('input_changed')
            configuration_bracket_failed = final_bracket_failed = True
        except (report._UnavailableInput, ValueError, TypeError, KeyError, sqlite3.Error):
            observations['config_agents'] = report._observation('config_inputs_unavailable',checked)
            configuration_bracket_failed = final_bracket_failed = True
        if runtime is not None:
            try:
                runtime_changed = runtime != snapshot(root)
                require(not runtime_changed)
            except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError, subprocess.SubprocessError):
                if configuration_engine_dependent and not configuration_bracket_failed:
                    observations['config_agents'] = (report._unchecked('input_changed') if runtime_changed else
                        report._observation('config_inputs_unavailable',checked))
                final_bracket_failed = True
            try:
                current_source = git(root, 'rev-parse', 'HEAD', maximum=64).decode('ascii').strip()
                if source != current_source:
                    observations['config_agents'] = report._unchecked('input_changed')
                    final_bracket_failed = True
            except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
                if (configuration_engine_dependent and not configuration_bracket_failed
                        and observations['config_agents']['reason'] not in ('input_changed','input_too_large')):
                    observations['config_agents'] = report._observation('config_inputs_unavailable',checked)
                final_bracket_failed = True
        if final_bracket_failed:
            current_binding = None
            backup = receipt.unavailable('unavailable')
            observations['active_calls'] = dict(state='not_observed', reason='calls_unavailable', checked_at=checked)
            observations['ownership'] = dict(state='not_observed', reason='ownership_unavailable', checked_at=checked)
        for fd in handles:
            os.close(fd)
        if sources is not None:
            sources.close()
    raw = None
    target_version = None
    try:
        target_version = tree_version(root, target_commit) if target_commit else None
        if target_version and target_version.startswith('8.'):
            tags = git(root, 'tag', '--list', 'v8.*').decode('ascii').splitlines()
            if any(re.fullmatch(r'v8\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)[0-9.-]*)?', tag) for tag in tags):
                raw = read_tree(root, target_commit, readiness.EVIDENCE_PATH, readiness.MAX_BYTES)
    except (OSError, ValueError, TypeError, UnicodeError, subprocess.SubprocessError):
        pass
    compose_version = None
    try:
        compose_version = command(['docker','compose','version','--short'], maximum=64).decode('ascii').strip().lstrip('v')
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        pass
    target_readiness = (readiness.parse_readiness(raw, target_commit=target_commit, target_version=target_version,
        source_version=source_version,
        cli_version=cli_version, docker_version=runtime['docker_version'] if runtime else None, compose_version=compose_version)
        if target_commit else dict(state='unknown', reason='target_readiness_unavailable', evidence_sha256=None))
    if current_binding is not None:
        current_binding['readiness_evidence_sha256'] = target_readiness['evidence_sha256'] or hashlib.sha256(raw or b'').hexdigest()
    observations['target'] = dict(state='pass' if target_readiness['state']=='pass' else 'not_observed' if target_readiness['state']=='unknown' else 'fail', reason=target_readiness['reason'], checked_at=checked)
    observations['backup'] = dict(state='pass' if backup['state']=='verified' else 'not_observed', reason='backup_verified' if backup['state']=='verified' else 'backup_unavailable', checked_at=checked)
    public_backup = receipt.public_backup(backup)
    public_record = dict(id=None, expires_at=None, state='absent')
    generation = record.generation(current_binding) if current_binding else receipt.binding.digest_json(dict(schema_version=1, source=source, selection=selection, target=target_commit))
    target = dict(state='resolved' if target_commit else 'unknown', ref=target_ref if target_commit else None,
                  commit=target_commit, reason='target_resolved' if target_commit else 'target_unavailable')
    can_record = bool(current_binding and can_admit(observations, target_readiness['state']))
    public = report.build_report_v2(observations, checked_at=checked, generation=generation, target=target,
        backup=public_backup, record=public_record, can_record=can_record,
        target_note_ids=report.migration_note_ids(target_readiness))
    return dict(report=public, binding=current_binding, observations=observations, backup=backup,
                readiness=target_readiness, readiness_raw=raw, source_version=source_version)


def state_directory(root, relative, owner_uid, *, create=False, leaf_mode=0o755, leaf_gid=None):
    """Open/validate existing spool paths; only newly created dirs get ownership."""
    current = Path(root)
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        current = current/part
        created = False
        if create:
            try:
                current.mkdir(mode=leaf_mode if index == len(parts)-1 else 0o755)
                created = True
            except FileExistsError:
                pass
        info = current.lstat()
        require(stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o002)
        private_leaf = index == len(parts)-1 and leaf_gid is not None
        if created and os.geteuid() == 0 and (private_leaf or info.st_uid != owner_uid):
            os.chown(current, owner_uid, leaf_gid if private_leaf else -1, follow_symlinks=False)
            info = current.lstat()
        if private_leaf:
            require(info.st_uid == owner_uid and info.st_gid == leaf_gid,
                    'Check data/upgrade-prep ownership. Its user and group must match data/.')
        else:
            require(info.st_uid in (owner_uid, 0))
    return current


def read_job(path, owner_uid):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid in (owner_uid,0)
            and not info.st_mode & 0o022 and info.st_size <= 1024*1024)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(receipt.identity(os.fstat(fd)) == receipt.identity(info))
        raw = os.read(fd, 1024*1024+1)
        require(len(raw) <= 1024*1024 and receipt.identity(os.fstat(fd)) == receipt.identity(info) and receipt.identity(path.lstat()) == receipt.identity(info))
        value = json.loads(raw, object_pairs_hook=record._unique)
        require(type(value) is dict and value.get('job_id') == path.stem)
        return value
    finally:
        os.close(fd)


def write_job(directory, value, owner_uid):
    require(type(value.get('job_id')) is str and re.fullmatch('[0-9a-f]{32}', value['job_id']))
    fd = record._directory(directory, directory.stat().st_uid)
    temporary = '.job-'+secrets.token_hex(16)
    path = directory/(value['job_id']+'.json')
    try:
        try:
            read_job(path, owner_uid)
            previous = path.lstat()
        except FileNotFoundError:
            previous = None
        output = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(output, 'wb') as stream:
            if os.geteuid() == 0:
                os.fchown(stream.fileno(), owner_uid, -1)
            stream.write(json.dumps(value, allow_nan=False, separators=(',', ':')).encode())
            stream.flush()
            os.fsync(stream.fileno())
        try:
            current = path.lstat()
        except FileNotFoundError:
            current = None
        require((receipt.identity(current) if current is not None else None)
                == (receipt.identity(previous) if previous is not None else None))
        record._check_directory(directory, fd, directory.stat().st_uid)
        os.replace(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        record._check_directory(directory, fd, directory.stat().st_uid)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def scan_jobs(root, owner_uid):
    directory = state_directory(root, '.agent/updates/jobs', owner_uid, create=True)
    entries = list(directory.iterdir())
    require(len(entries) <= 4096)
    result = []
    for path in entries:
        if path.suffix != '.json' or not re.fullmatch('[0-9a-f]{32}', path.stem):
            continue
        result.append(read_job(path, owner_uid))
    return directory, result


def control(root, owner_uid):
    directory = state_directory(root, '.agent/updates', owner_uid, create=True)
    path = directory/'control.lock'
    fd = (os.dup(CONTROL_FD) if CONTROL_FD is not None else
          os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644))
    try:
        info = os.fstat(fd)
        data = (Path(root)/'data').lstat()
        # Admin creates control.lock outside setgid data/ with its own group.
        group_ok = info.st_gid in (0, data.st_gid) or (
            info.st_uid == info.st_gid == owner_uid == 1000 and installer_data(data))
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid in (0,owner_uid)
                and not info.st_mode & 0o002 and group_ok
                and receipt.identity(path.lstat()) == receipt.identity(info))
        deadline = time.monotonic()+5
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                require(time.monotonic()<deadline, 'Another update is pending. Check Recent Runs before continuing.')
                time.sleep(.05)
    except BaseException:
        os.close(fd)
        raise


def private_backup(context):
    value = context['backup']
    if value['state'] != 'verified':
        return dict(state='none')
    return dict(state='verified', **{key:value['receipt'][key] for key in
                ('receipt_id','file_sha256','file_identity','completed_at')})


def admit(root, *, target_ref, target_commit, cli_version, selection, tool_identity,
          own_backup=False, skip_prepare=False):
    """Create fresh CLI authority under control, then acquire Go's update lease."""
    require(readiness._version(tree_version(root, target_commit))[0] == 8,
            "This updater does not support the selected future major release.")
    source = git(root, 'rev-parse', 'HEAD', maximum=64).decode('ascii').strip()
    require_source(tree_version(root, source))
    data = (Path(root)/'data').lstat()
    require(stat.S_ISDIR(data.st_mode) and not data.st_mode & 0o002)
    owner_uid = data.st_uid
    lock = control(root, owner_uid)
    try:
        directory, jobs = scan_jobs(root, owner_uid)
        require(not any(job.get('status') in ('starting','running','unknown') for job in jobs),
                'Another update is pending. Check Recent Runs before continuing.')
        context = collect(root, target_ref=target_ref, target_commit=target_commit,
                          cli_version=cli_version, selection=selection, tool_identity=tool_identity)
        require_source(context['source_version'])
        if context['readiness_raw'] is not None and context['readiness']['state'] != 'unknown':
            evidence = json.loads(context['readiness_raw'], object_pairs_hook=record._unique)
            minimum = evidence['cli_min_version']
            require(cli_meets_floor(cli_version, minimum), 'Update the agent command-line tool to '+minimum+' first.')
        def safe(value):
            return value['binding'] is not None and can_admit(value['observations'],
                value['readiness']['state'], skip_prepare=skip_prepare)
        require(safe(context),
                'AVA 8.0 is not available yet.' if context['readiness']['state']=='unknown' and not skip_prepare
                else 'Preparation needs action. Run agent prepare-8 and resolve the listed items.')
        request = dict(schema_version=1,generation=record.generation(context['binding']),
                       own_backup_acknowledged=bool(own_backup),request_id=secrets.token_hex(16))
        value = record.make_record(request, context['binding'], {name:{key:entry[key] for key in
            ('state','reason','checked_at')} for name,entry in context['observations'].items()},
            private_backup(context),now=context['report']['checked_at'])
        prep = state_directory(root, 'data/upgrade-prep', owner_uid, create=True,
                               leaf_mode=0o700, leaf_gid=data.st_gid)
        record.write_record(prep, value, owner_uid=owner_uid, now=context['report']['checked_at'])
        ident = secrets.token_hex(16)
        job = dict(job_id=ident,status='starting',started_at=stamp(),finished_at=None,exit_code=None,
                   ref=target_ref,repo_root=str(root),prep_record_id=value['record_id'],prep_request_id=value['request_id'],
                   source_commit=value['binding']['source_commit'],target_commit=target_commit,
                   resolved_target_commit=target_commit,backup_state=value['backup']['state'],
                   preparation_generation=request['generation'],preparation_skipped=bool(skip_prepare),
                   origin='host_cli',prep_mode=selection['mode'])
        write_job(directory,job,owner_uid)
        try:
            try:
                acknowledgement = adapter('acquire_update_lock')
            except (OSError, ValueError, EOFError):
                raise AdmissionUncertain() from None
            if (type(acknowledgement) is not dict or set(acknowledgement) != {'ok'}
                    or type(acknowledgement['ok']) is not bool):
                raise AdmissionUncertain()
            require(acknowledgement['ok'],
                    'Another update is running. Check Recent Runs before continuing.')
            fresh = collect(root, target_ref=target_ref, target_commit=target_commit,
                            cli_version=cli_version, selection=selection, tool_identity=tool_identity)
            require(fresh['binding'] == context['binding'] and safe(fresh),
                    'Something changed since this check. Check Recent Runs before continuing.')
            require(private_backup(fresh) == private_backup(context))
        except AdmissionUncertain:
            # A lost handoff cannot prove whether the parent retained a lease.
            # Keep the reservation for the existing reconciliation procedure.
            raise
        except Refused as error:
            # No admission result has reached Go, so checkout cannot have begun.
            # Preserve terminal evidence rather than stranding known refusals.
            try:
                require(read_job(directory/(ident+'.json'), owner_uid) == job)
                failed = dict(job, status='failed', finished_at=stamp(), exit_code=2,
                              failed_stage='preparation_admission', failure_reason=str(error))
                write_job(directory, failed, owner_uid)
            except (OSError, ValueError, TypeError):
                raise AdmissionUncertain() from None
            raise
        return dict(job_id=ident,record_id=value['record_id'],target_commit=target_commit,
                    source_commit=value['binding']['source_commit'],preparation_skipped=bool(skip_prepare),backup_state=value['backup']['state'])
    finally:
        os.close(lock)


def runner(root, *, target_ref, target_commit, cli_version, selection, tool_identity, job_id, record_id):
    """Consumed Web authority uses Docker transport, not host PID/net namespaces.

    The existing shell runner already owns control.lock. Adopt its same open
    file description, hand the update lease to Go, then recheck pre-hop binding.
    Go performs its existing fresh active-call checks through Docker transport.
    """
    require(readiness._version(tree_version(root, target_commit))[0] == 8,
            "This updater does not support the selected future major release.")
    data = (Path(root)/'data').lstat()
    require(stat.S_ISDIR(data.st_mode) and not data.st_mode & 0o002)
    owner_uid = data.st_uid
    lock = control(root,owner_uid)
    try:
        _, jobs = scan_jobs(root,owner_uid)
        require(type(job_id) is str and re.fullmatch('[0-9a-f]{32}',job_id))
        matches = [job for job in jobs if job['job_id']==job_id]
        require(len(matches)==1)
        job=matches[0]
        require(job.get('status') in ('starting','running','unknown')
                and job.get('prep_record_id')==record_id and job.get('target_commit')==target_commit)
        prep=Path(root)/'data/upgrade-prep'
        fd=record._directory(prep,owner_uid)
        try:
            raw,_=record._read_at(fd,owner_uid)
            record._check_directory(prep,fd,owner_uid)
        finally:
            os.close(fd)
        existing=record._decode(raw)
        record.validate_record(existing,now=existing['created_at'])
        binding=existing['binding']
        require(job.get('prep_mode') in ('stable','main','advanced') and selection['mode']==job['prep_mode'])
        require(existing['record_id']==record_id and existing['request_id']==job.get('prep_request_id')
                and binding['source_commit']==job.get('source_commit') and binding['target_commit']==target_commit
                and binding['target_ref']==target_ref
                and sum(other.get('prep_record_id')==record_id for other in jobs)==1)
        require_source(tree_version(root,binding['source_commit']))
        require(adapter('acquire_update_lock').get('ok') is True,
                'Another update is running. Check Recent Runs before continuing.')
        current=git(root,'rev-parse','HEAD',maximum=64).decode('ascii').strip()
        require(current in (binding['source_commit'],target_commit))
        sources=Sources(root)
        try:
            runtime=snapshot(Path(root),host_processes=False)
            if current==binding['source_commit']:
                require(job.get('prep_mode') in ('stable','main','advanced')
                        and selection['mode']==job['prep_mode'])
                selection=dict(schema_version=1,mode=job['prep_mode'],ref=target_ref)
                chosen=runtime['selection']
                inventory=sources.inventory(chosen['ordered_compose_files']+chosen['ordered_environment_files']
                    +['.env','config/ai-agent.yaml','config/ai-agent.local.yaml'])
                require(tool_identity is not None)
                receipt.binding._tool(tool_identity)
                evidence=None
                try:
                    evidence=read_tree(root,target_commit,readiness.EVIDENCE_PATH,readiness.MAX_BYTES)
                except (OSError,ValueError,subprocess.SubprocessError):
                    pass
                observed=dict(install_path=str(root),source_commit=current,target_ref=target_ref,target_commit=target_commit,
                    daemon_id=chosen['daemon_id'],project=chosen['project'],
                    selection_sha256=receipt.binding.digest_json(dict(schema_version=1,updates=selection,
                        compose_selection_sha256=chosen['selection_sha256'])),
                    prior_runtime_sha256=chosen['prior_runtime_sha256'],
                    configuration=receipt.binding.configuration_binding(inventory,chosen),
                    tool_sha256=receipt.binding.digest_json(tool_identity),
                    readiness_evidence_sha256=hashlib.sha256(evidence or b'').hexdigest())
                require(observed==binding,'Something changed since this check. Check again.')
            sources.check()
            require(runtime==snapshot(Path(root),host_processes=False))
            require(current==git(root,'rev-parse','HEAD',maximum=64).decode('ascii').strip())
        finally:
            sources.close()
        return dict(job_id=job_id,record_id=record_id,target_commit=target_commit,
                    source_commit=binding['source_commit'],preparation_skipped=bool(job.get('preparation_skipped',False)),backup_state=job.get('backup_state','none'))
    finally:
        os.close(lock)


def finish(root, job_id, target_commit, exit_code):
    require(re.fullmatch('[0-9a-f]{32}',job_id) and SHA.fullmatch(target_commit))
    owner_uid = (Path(root)/'data').lstat().st_uid
    lock = control(root, owner_uid)
    try:
        directory, jobs = scan_jobs(root,owner_uid)
        matches = [job for job in jobs if job['job_id']==job_id]
        require(len(matches)==1 and matches[0].get('origin')=='host_cli' and matches[0].get('target_commit')==target_commit)
        job=matches[0]
        require(job.get('status') in ('starting','running','unknown'))
        job.update(status='success' if exit_code==0 else 'failed',finished_at=stamp(),exit_code=exit_code)
        write_job(directory,job,owner_uid)
    finally:
        os.close(lock)


def main():
    parser=argparse.ArgumentParser(add_help=False)
    parser.add_argument('--project',required=True)
    parser.add_argument('--operation',choices=('report','admit','finish','target','runner'),required=True)
    parser.add_argument('--target-ref',default='v8.0.3')
    parser.add_argument('--target-sha',default='')
    parser.add_argument('--cli-version',required=True)
    parser.add_argument('--mode',choices=('stable','main','advanced'),default='advanced')
    parser.add_argument('--own-backup',action='store_true')
    parser.add_argument('--skip-prepare',action='store_true')
    parser.add_argument('--job-id')
    parser.add_argument('--record-id')
    parser.add_argument('--exit-code',type=int,default=1)
    parser.add_argument('--control-fd',type=int,choices=(3,))
    args=parser.parse_args()
    global CONTROL_FD
    CONTROL_FD=args.control_fd
    try:
        root=Path(args.project)
        require(root.is_absolute() and root.resolve(strict=True)==root)
        require(not args.target_sha or SHA.fullmatch(args.target_sha))
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,255}',args.target_ref)
                and '..' not in args.target_ref and not args.target_ref.endswith('/'))
        selection=dict(schema_version=1,mode=args.mode,ref=args.target_ref)
        tool=None
        try:
            raw=(Path(__file__).with_name('tool-identity.json')).read_bytes()
            tool=json.loads(raw,object_pairs_hook=record._unique)
            if set(tool)=={'schema_version','release','commit','modules_sha256'}:
                tool={key:tool[key] for key in ('release','commit','modules_sha256')}
            receipt.binding._tool(tool)
        except (OSError,ValueError,TypeError):
            tool=None
        if args.operation=='target':
            result=dict(version=tree_version(root,args.target_sha))
        elif args.operation=='finish':
            finish(root,args.job_id,args.target_sha,args.exit_code)
            result=dict(ok=True)
        elif args.operation=='runner':
            result=runner(root,target_ref=args.target_ref,target_commit=args.target_sha,cli_version=args.cli_version,
                selection=selection,tool_identity=tool,job_id=args.job_id,record_id=args.record_id)
        elif args.operation=='admit':
            require(args.target_sha)
            result=admit(root,target_ref=args.target_ref,target_commit=args.target_sha,cli_version=args.cli_version,
                selection=selection,tool_identity=tool,own_backup=args.own_backup,skip_prepare=args.skip_prepare)
        else:
            data = (root/'data').lstat()
            state_directory(root, 'data/upgrade-prep', data.st_uid, create=True,
                            leaf_mode=0o700, leaf_gid=data.st_gid)
            result=collect(root,target_ref=args.target_ref,target_commit=args.target_sha or None,
                           cli_version=args.cli_version,selection=selection,tool_identity=tool)['report']
        output=dict(schema_version=1,kind='result',ok=True,value=result)
        code=0
    except (Refused,record.Unavailable) as error:
        output=dict(schema_version=1,kind='result',ok=False,detail=str(error))
        code=1
    except (OSError,ValueError,TypeError,KeyError,UnicodeError,RecursionError,subprocess.SubprocessError):
        output=dict(schema_version=1,kind='result',ok=False,detail='Preparation is unavailable. Check the server and try again.')
        code=1
    raw=json.dumps(output,separators=(',',':'),allow_nan=False).encode()
    require(len(raw)<=32768)
    sys.stdout.buffer.write(raw+b'\n')
    sys.stdout.buffer.flush()
    return code


if __name__=='__main__':
    raise SystemExit(main())
