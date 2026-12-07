"""Value-free preparation observations using the existing dotenv parser.

These are source facts, not a claim about a running engine's environment. File
collection and generation binding belong to the bounded preparation child.
"""
import io
import re

MAX_ENV_BYTES = 256 * 1024
MAX_ENV_NAMES = 256
_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,127}\Z')
_PROFILE = 'python_dotenv_last_binding'

_DECIMAL = re.compile(r'[+-]?(?:0|[1-9][0-9]*)\Z')
_NUMBER = re.compile(r'[+-]?(?:[0-9][0-9_]*(?:\.[0-9_]*)?(?:e[+-]?[0-9]+)?|\.[0-9_]+(?:e[+-]?[0-9]+)?|0[xob][0-9a-f_]+|\.(?:inf|nan))\Z', re.I | re.ASCII)
_SEXAGESIMAL = re.compile(r'[+-]?[0-9][0-9_]*(?::[0-9][0-9_]*)+(?:\.[0-9_]*)?\Z')
_TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt ].*)?\Z')
_YAML_VALUES = {'null', 'falsy', 'blank', 'truthy', 'unknown'}


def yaml_value_class(raw):
    """Bounded common YAML proof, with no values or diagnostics in output.

    Native parsers establish value boundaries. Noncanonical scalars and
    nonempty collections stay unknown rather than inventing a YAML resolver.
    PyYAML is optional for native-host facts; its absence leaves unknown.
    """
    try:
        if len(raw.encode('utf-8')) > 4096 or any(c in raw for c in '$\r\n\t\x00'):
            return 'unknown'
        import yaml
        from yaml.tokens import TagToken, AnchorToken, AliasToken
        source = 'v: ' + raw + '\n'
        if any(isinstance(t, (TagToken, AnchorToken, AliasToken)) for t in yaml.scan(source)):
            return 'unknown'
        root = yaml.compose(source, Loader=yaml.SafeLoader)
        if (not isinstance(root, yaml.MappingNode) or len(root.value) != 1
                or root.value[0][0].value != 'v'):
            return 'unknown'
        count = 0
        def safe(node, depth=0):
            nonlocal count
            count += 1
            if count > 64 or depth > 8:
                return False
            children = ([child for pair in node.value for child in pair]
                        if isinstance(node, yaml.MappingNode) else
                        node.value if isinstance(node, yaml.SequenceNode) else [])
            return all(safe(child, depth + 1) for child in children)
        if not safe(root):
            return 'unknown'
        node = root.value[0][1]
        if isinstance(node, (yaml.SequenceNode, yaml.MappingNode)):
            return 'falsy' if not node.value else 'unknown'
        if not isinstance(node, yaml.ScalarNode):
            return 'unknown'
        value = node.value
        if node.style is None:
            if (value.lower() in ('yes', 'no', 'on', 'off', 'y', 'n')
                    or _TIMESTAMP.fullmatch(value) or _SEXAGESIMAL.fullmatch(value)
                    or _NUMBER.fullmatch(value) and not _DECIMAL.fullmatch(value)):
                return 'unknown'
        tag = node.tag.removeprefix('tag:yaml.org,2002:')
        if tag == 'null':
            return 'null'
        if tag == 'bool':
            return {'true': 'truthy', 'false': 'falsy'}.get(value, 'unknown')
        if tag == 'int':
            if not _DECIMAL.fullmatch(value):
                return 'unknown'
            return 'falsy' if not value.lstrip('+-0') else 'truthy'
        if tag == 'str':
            return 'falsy' if not value else 'blank' if not value.strip() else 'truthy'
        return 'unknown'
    except (ImportError, UnicodeError, ValueError, RecursionError):
        return 'unknown'
    except yaml.YAMLError:
        return 'unknown'


def yaml_quoted_safe(raw):
    """Prove exact raw literals in both quote styles, without expansion."""
    try:
        if len(raw.encode('utf-8')) > 4096:
            return False
    except UnicodeError:
        return False
    for char in raw:
        code = ord(char)
        if char in "$'\"\\" or code in (0x2028, 0x2029):
            return False
        if not (code == 0x09 or 0x20 <= code <= 0x7e
                or 0xa0 <= code <= 0xd7ff or 0xe000 <= code <= 0xfffd
                or 0x10000 <= code <= 0x10ffff):
            return False
    return True


def binding_fact(value, *, defined):
    """Keep Python truthiness-before-strip distinct from stripped presence."""
    if type(defined) is not bool:
        return {'state': 'unavailable'}
    if not defined:
        return {'state': 'unset' if value is None else 'unavailable'}
    if not isinstance(value, str):
        return {'state': 'unavailable'}
    if value == '':
        return {'state': 'empty'}
    fact = {'state': 'nonempty', 'nonblank': bool(value.strip())}
    fact['yaml_value'] = yaml_value_class(value)
    fact['yaml_quoted_safe'] = yaml_quoted_safe(value)
    if fact['yaml_value'] == 'null':
        fact['yaml_null'] = True
    return fact


def valid_fact(fact):
    if not isinstance(fact, dict):
        return False
    if fact.get('state') in ('unset', 'empty', 'unavailable'):
        return set(fact) == {'state'}
    return (fact.get('state') == 'nonempty'
            and {'state', 'nonblank'} <= set(fact)
            and set(fact) <= {'state', 'nonblank', 'yaml_null', 'yaml_value', 'yaml_quoted_safe'}
            and type(fact['nonblank']) is bool
            and ('yaml_null' not in fact or type(fact['yaml_null']) is bool)
            and ('yaml_quoted_safe' not in fact or type(fact['yaml_quoted_safe']) is bool)
            and ('yaml_value' not in fact or isinstance(fact['yaml_value'], str)
                 and fact['yaml_value'] in _YAML_VALUES))


def parse_env_presence_metadata(text, names):
    """Decode common native forms; unproved selected semantics stay unknown.

    Native parser bindings establish boundaries. We do not evaluate expansion or
    invent a second dotenv grammar. Duplicates, interpolation and escapes remain
    unqualified for a selected name; multiline boundaries invalidate the source.
    No source string or parser diagnostic is included in the result.
    """
    unavailable = {'schema_version': 1, 'source_state': 'unavailable',
                   'parser_profile': _PROFILE}
    if (not isinstance(text, str) or '\x00' in text
            or not isinstance(names, list) or len(names) > MAX_ENV_NAMES
            or any(not isinstance(name, str) or not _NAME.fullmatch(name) for name in names)
            or len(set(names)) != len(names)):
        return unavailable
    try:
        if len(text.encode('utf-8')) > MAX_ENV_BYTES:
            return unavailable
        from dotenv.parser import parse_stream
        values = {name: {'state': 'unset'} for name in names}
        seen = set()
        for binding in parse_stream(io.StringIO(text)):
            original = binding.original.string.strip()
            if binding.error or '\n' in original or '\r' in original:
                return unavailable
            if binding.key not in values:
                continue
            if (binding.key in seen or (binding.value is not None
                                       and ('${' in binding.value or '\\' in original))):
                values[binding.key] = {'state': 'unavailable'}
            elif values[binding.key]['state'] != 'unavailable':
                values[binding.key] = binding_fact(binding.value, defined=binding.value is not None)
            seen.add(binding.key)
        return {'schema_version': 1, 'source_state': 'observed',
                'parser_profile': _PROFILE, 'values': values}
    except (ImportError, UnicodeError, ValueError, RecursionError):
        return unavailable


def _identity(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode,
            metadata.st_uid, metadata.st_gid, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


def _selection(selected):
    if (not isinstance(selected, dict) or set(selected) != {'names', 'process'}
            or not isinstance(selected['names'], list)
            or len(selected['names']) > MAX_ENV_NAMES
            or any(not isinstance(name, str) or not _NAME.fullmatch(name) for name in selected['names'])
            or len(set(selected['names'])) != len(selected['names'])
            or not isinstance(selected['process'], dict)
            or set(selected['process']) != set(selected['names'])
            or any(not valid_fact(fact) for fact in selected['process'].values())):
        raise ValueError
    return selected['names'], selected['process']


def _read_bounded(fd):
    import os
    chunks = []
    size = 0
    while size <= MAX_ENV_BYTES:
        chunk = os.read(fd, min(65536, MAX_ENV_BYTES + 1 - size))
        if not chunk:
            return b''.join(chunks)
        size += len(chunk)
        chunks.append(chunk)
    raise OverflowError


def collect_env_presence(project_root, selected):
    """Child-only fixed .env observation; caller facts never mask a bad file.

    Root/file identity and repeated bounded file bytes bracket this observation.
    The future whole-report coordinator must retain generation witnesses across
    YAML, Contexts and selected credential files as well; this is not that gate.
    """
    import os
    import stat
    root_fd = fd = None
    result = {'schema_version': 2, 'source_state': 'unavailable'}
    try:
        names, process = _selection(selected)
        root_path = os.fspath(project_root)
        if not os.path.isabs(root_path):
            return result
        root_fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        root_before = _identity(os.fstat(root_fd))
        before = None
        try:
            metadata = os.stat('.env', dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            file = parse_env_presence_metadata('', names)
        else:
            if not stat.S_ISREG(metadata.st_mode):
                return result
            if metadata.st_size > MAX_ENV_BYTES:
                return {'schema_version': 2, 'source_state': 'too_large'}
            fd = os.open('.env', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
            before = _identity(metadata)
            if before != _identity(os.fstat(fd)):
                return {'schema_version': 2, 'source_state': 'changed'}
            data = _read_bounded(fd)
            if len(data) != metadata.st_size:
                return {'schema_version': 2, 'source_state': 'changed'}
            file = parse_env_presence_metadata(data.decode('utf-8'), names)
            os.lseek(fd, 0, os.SEEK_SET)
            if (data != _read_bounded(fd) or before != _identity(os.fstat(fd))
                    or before != _identity(os.stat('.env', dir_fd=root_fd, follow_symlinks=False))):
                return {'schema_version': 2, 'source_state': 'changed'}
        try:
            after = os.stat('.env', dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            after = None
        if ((before is None) != (after is None)
                or before is not None and before != _identity(after)
                or root_before != _identity(os.fstat(root_fd))
                or root_before != _identity(os.lstat(root_path))):
            return {'schema_version': 2, 'source_state': 'changed'}
        if file['source_state'] != 'observed':
            return result
        return {'schema_version': 2, 'source_state': 'observed',
                'process_profile': 'caller_process', 'process': process, 'file': file}
    except FileNotFoundError:
        return {'schema_version': 2, 'source_state': 'changed'} if fd is not None else result
    except OverflowError:
        return {'schema_version': 2, 'source_state': 'too_large'}
    except (OSError, ValueError, TypeError, UnicodeError):
        return result
    finally:
        if fd is not None:
            os.close(fd)
        if root_fd is not None:
            os.close(root_fd)


def _presence_main(argv):
    """Internal fixed-child protocol, never a caller-selected worker command."""
    import json
    import signal
    import sys
    result = {'schema_version': 2, 'source_state': 'unavailable'}
    def expired(_signal, _frame):
        raise TimeoutError
    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(2)
    try:
        if len(argv) == 1:
            data = sys.stdin.buffer.read(65537)
            if len(data) <= 65536:
                result = collect_env_presence(argv[0], json.loads(data))
    except (TimeoutError, ValueError, TypeError, RecursionError):
        pass
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    output = json.dumps(result, sort_keys=True, allow_nan=False)
    if len(output.encode()) > 128 * 1024:
        output = '{"schema_version":2,"source_state":"unavailable"}'
    sys.stdout.write(output + '\n')
    return 0
