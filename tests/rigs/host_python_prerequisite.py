"""Real Python 3.6+ host compatibility: read-only root/repo, no network."""
import importlib
import os
from pathlib import Path
import subprocess
import re
import sys

root = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / 'scripts'))
import build_prepare8_identity
assert build_prepare8_identity.source_release(root) == '7.7.7'
# Exercise the supported interpreter's actual AST for imported source bindings.
import tempfile
with tempfile.TemporaryDirectory(prefix='ava-source-version-') as directory:
    selected = Path(directory)
    application = selected / 'admin_ui/backend/main.py'
    application.parent.mkdir(parents=True)
    metadata = selected / 'src/__init__.py'
    metadata.parent.mkdir()
    metadata.write_text('__version__ = "7.7.7"\n')
    application.write_text('from src import __version__\napp=FastAPI(version=__version__)\n')
    assert build_prepare8_identity.source_release(selected) == '7.7.7'
    for unsupported in (
        'from .src import __version__\napp=FastAPI(version=__version__)\n',
        'from src import __version__\nfrom other import __version__\napp=FastAPI(version=__version__)\n',
    ):
        application.write_text(unsupported)
        try:
            build_prepare8_identity.source_release(selected)
        except ValueError:
            pass
        else:
            raise AssertionError('Unverified source version binding accepted')

import ast
original_parse = ast.parse
try:
    for invalid_source in ('app = FastAPI(version=7)', 'app = FastAPI()'):
        ast.parse = lambda source: original_parse(invalid_source)
        try:
            build_prepare8_identity.source_release(root)
        except ValueError:
            pass
        else:
            raise AssertionError('Numeric or missing release version accepted')
finally:
    ast.parse = original_parse

for name in ('backup', 'restore', 'common', 'images', 'volumes', 'host_command', 'backup_receipt'):
    importlib.import_module('upgrade_recovery.' + name)
import sqlite3
with sqlite3.connect(':memory:') as database:
    assert database.execute('SELECT 1').fetchone() == (1,)

source = (root / 'scripts/update-recover.sh').read_text()
for marker, code in re.findall(r"<<'([A-Z_]+)'\n(.*?)\n\1", source, re.S):
    if marker in ('PY', 'INTEGRATION_BACKUP_PY'):
        compile(code, 'host-inline-' + marker, 'exec')
source = source.replace('\nmain "$@"\n', '\n')
result = subprocess.run(['bash', '-c', source + '\nneed_python3\n'],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
assert result.returncode == 0, result.stderr
assert result.stdout == b'', result.stdout
assert result.stderr == b'', result.stderr
for launcher in ('ava-upgrade-backup.sh', 'ava-restore-7x.sh'):
    result = subprocess.run(['bash', str(root / 'scripts' / launcher), '--help'],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert result.returncode == 0, result.stderr
    assert b'usage:' in result.stdout.lower(), result.stdout
print('Python ' + sys.version.split()[0] + ': source identity, seven imports, sqlite3, recovery guard and both launchers pass')

# No online SQLite inputs: the legacy interpreter remains usable. Existing
# input: only this operation needs the newer online-snapshot API.
result = subprocess.run(['bash', '-c', source + '\nREPO=/nonexistent-ava-fixture\ncheck_online_sqlite_prerequisite\n'],
                        env=dict(os.environ, CALENDLY_DB_PATH=''), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
assert result.returncode == 0, result.stderr
if not callable(getattr(sqlite3.Connection, 'backup', None)):
    env = dict(os.environ, CALENDLY_DB_PATH='README.md')
    result = subprocess.run(['bash', '-c', source + '\nREPO=/repo\ncheck_online_sqlite_prerequisite\n'],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert result.returncode == 2, result.stderr
    assert b'online SQLite snapshot: README.md' in result.stderr, result.stderr
    assert b'manual upgrade route with coherent snapshots' in result.stderr
    assert b'Traceback' not in result.stderr
    assert result.stdout == b''
    print('Missing online SQLite backup capability is scoped to existing snapshot inputs; no-input recovery passes')
