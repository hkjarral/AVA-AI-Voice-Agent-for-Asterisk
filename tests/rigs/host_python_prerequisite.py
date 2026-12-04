"""Run inside a real below-floor Python container with the checkout read-only.

Example: docker run --rm --network none --read-only -v "$PWD:/repo:ro"
python:3.6.15-slim-buster python -B /repo/tests/rigs/host_python_prerequisite.py
"""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
if sys.version_info >= (3, 8):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(root / "scripts"))
    import importlib
    import sqlite3
    import build_prepare8_identity
    assert build_prepare8_identity.source_release(root) == "7.7.6"
    for name in ("backup", "restore", "common", "images", "volumes", "host_command", "backup_receipt"):
        importlib.import_module("upgrade_recovery." + name)
    with sqlite3.connect(":memory:") as source, sqlite3.connect(":memory:") as target:
        source.execute("CREATE TABLE witness (value TEXT)")
        source.commit()
        source.backup(target)
        assert target.execute("SELECT count(*) FROM witness").fetchone()[0] == 0
    for launcher in ("ava-upgrade-backup.sh", "ava-restore-7x.sh"):
        result = subprocess.run(["bash", str(root / "scripts" / launcher), "--help"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert result.returncode == 0, result.stderr
    print("Python " + sys.version.split()[0] + ": source identity, seven modules, SQLite backup and launcher prerequisites pass")
    sys.exit(0)


def snapshot():
    return sorted((str(p.relative_to(root)), p.lstat().st_mode,
                   p.lstat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
                  for p in root.rglob("*") if p.is_file() and not p.is_symlink())


before = snapshot()
for launcher in ("update-recover.sh", "ava-upgrade-backup.sh", "ava-restore-7x.sh"):
    result = subprocess.run(["bash", str(root / "scripts" / launcher)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True,
                            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert result.returncode == 2, (launcher, result.stdout, result.stderr)
    prefix = "ERROR: " if launcher == "update-recover.sh" else "Recovery refused: "
    expected = (prefix + "Python " + sys.version.split()[0] + " detected; recovery requires "
                "Python 3.8 or newer with sqlite3.Connection.backup. Install a supported "
                "interpreter as python3, then rerun recovery.\n")
    assert result.stderr == expected, result.stderr
    assert result.stdout == "", result.stdout
    assert snapshot() == before, "Recovery modified the checkout before refusing"
    print(launcher + ": refused cleanly; checkout unchanged")
