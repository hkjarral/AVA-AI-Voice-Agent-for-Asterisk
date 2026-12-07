"""Build nonsecret recovery-tool identity from explicit release/source inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
TOOL_FILES = ('scripts/ava-upgrade-backup.sh', 'scripts/ava-restore-7x.sh', *tuple(('scripts/upgrade_recovery/' + name + '.py' for name in ('backup', 'restore', 'common', 'images', 'volumes', 'host_command', 'backup_receipt'))))

def build(root, release, commit):
    release = release if release.startswith('v') else 'v' + release
    if not re.fullmatch('v[0-9]+\\.[0-9]+\\.[0-9]+(?:-[A-Za-z0-9.-]+)?', release):
        raise ValueError('A qualified release version is required.')
    if not re.fullmatch('[a-f0-9]{40}', commit):
        raise ValueError('An exact build source commit is required.')
    hashes = {name: hashlib.sha256((Path(root) / name).read_bytes()).hexdigest() for name in TOOL_FILES}
    return {'schema_version': 1, 'release': release, 'commit': commit, 'modules_sha256': hashes}

def bundle(root, value, output):
    import io
    import tarfile
    output = Path(output)
    with tarfile.open(output, 'w:gz') as archive:
        files = {name: (Path(root) / name).read_bytes() for name in TOOL_FILES}
        for name, raw in files.items():
            if hashlib.sha256(raw).hexdigest() != value['modules_sha256'][name]:
                raise ValueError('Tool source changed during bundle creation.')
        files['tool-identity.json'] = (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o755 if name.endswith('.sh') else 0o644
            archive.addfile(info, io.BytesIO(raw))
    checksum = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_name(output.name + '.sha256').write_text(checksum + '  ' + output.name + '\n')


def source_release(root):
    """Resolve only declared version bytes from the selected build tree."""
    import ast
    unavailable = 'The source release version is unavailable.'
    literal_types = tuple(kind for kind in (getattr(ast, 'Str', None), getattr(ast, 'Constant', None)) if kind is not None)

    def read(relative, maximum):
        with (Path(root) / relative).open('rb') as stream:
            raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError(unavailable)
        return raw.decode('utf-8')

    def competing_binding(node, allowed_import=None, allowed_target=None):
        if isinstance(node, ast.ImportFrom):
            return any(alias.name == '*' or ((alias.asname or alias.name) == '__version__'
                       and not (node is allowed_import and node.level == 0 and node.module == 'src'
                                and alias.name == '__version__' and alias.asname is None)) for alias in node.names)
        if isinstance(node, ast.Import):
            return any((alias.asname or alias.name.split('.')[0]) == '__version__' for alias in node.names)
        if isinstance(node, ast.Name) and node.id == '__version__' and isinstance(node.ctx, (ast.Store, ast.Del)):
            return node is not allowed_target
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return node.name == '__version__'
        return isinstance(node, ast.arg) and node.arg == '__version__'

    try:
        tree = ast.parse(read('admin_ui/backend/main.py', 256 * 1024))
        values = [keyword.value for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI'
                  for keyword in node.keywords if keyword.arg == 'version']
        if len(values) != 1:
            raise ValueError(unavailable)
        value = values[0]
        if isinstance(value, ast.Name) and value.id == '__version__':
            imports = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == 'src'
                       for alias in node.names if alias.name == '__version__' and alias.asname is None]
            if len(imports) != 1 or any(competing_binding(node, allowed_import=imports[0]) for node in ast.walk(tree)):
                raise ValueError(unavailable)
            metadata = ast.parse(read('src/__init__.py', 4096))
            assignments = [node for node in metadata.body if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
            if len(assignments) != 1 or len(assignments[0].targets) != 1:
                raise ValueError(unavailable)
            if any(competing_binding(node, allowed_target=assignments[0].targets[0]) for node in ast.walk(metadata)):
                raise ValueError(unavailable)
            value = assignments[0].value
        version = getattr(value, 's', getattr(value, 'value', None)) if isinstance(value, literal_types) else None
        if not isinstance(version, str) or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) is None:
            raise ValueError(unavailable)
        return version
    except (OSError, ValueError, SyntaxError, RecursionError):
        raise ValueError(unavailable) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--release')
    parser.add_argument('--print-source-release', action='store_true')
    parser.add_argument('--source-commit')
    parser.add_argument('--output')
    parser.add_argument('--bundle-output')
    parser.add_argument('--allow-unavailable', action='store_true', help='Write an unavailable descriptor for unqualified development builds.')
    args = parser.parse_args()
    if args.print_source_release:
        print(source_release(args.root))
        return
    if not args.output or args.source_commit is None:
        parser.error('--output and --source-commit are required')
    try:
        value = build(args.root, args.release if args.release is not None else source_release(args.root), args.source_commit)
    except ValueError:
        if not args.allow_unavailable:
            raise
        value = {}
    if args.bundle_output:
        if not value:
            raise ValueError('An unavailable identity cannot produce a recovery bundle.')
        bundle(args.root, value, args.bundle_output)
    Path(args.output).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n')
if __name__ == '__main__':
    main()
