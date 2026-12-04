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
    import ast
    tree = ast.parse((Path(root) / 'admin_ui/backend/main.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI':
            for keyword in node.keywords:
                if keyword.arg == 'version' and isinstance(keyword.value, getattr(ast, "Str", ())):
                    return keyword.value.s
                if keyword.arg == 'version' and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
                    return keyword.value.value
    raise ValueError('The source release version is unavailable.')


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
