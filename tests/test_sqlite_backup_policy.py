"""Exercise the host backup command with real SQLite WAL and filesystem state."""

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import textwrap

import pytest

from admin_ui.backend.agents_store import AgentsStore
from scripts.backup_sqlite import snapshot


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/backup_sqlite.py"


def backup(source, destination):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(source), str(destination)],
        capture_output=True, text=True, timeout=40,
    )


def documented_block(contains):
    document = (ROOT / "docs/PRODUCTION_DEPLOYMENT.md").read_text()
    blocks = re.findall(r"^[ ]*```bash\n(.*?)^[ ]*```", document, re.MULTILINE | re.DOTALL)
    return textwrap.dedent(next(block for block in blocks if contains in block))


def test_live_wal_snapshot_restores_agents_without_copying_sidecars(tmp_path):
    source = tmp_path / "live # agents.db"
    store = AgentsStore(str(source))
    try:
        store.conn.execute("PRAGMA wal_autocheckpoint=0")
        store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        store.create(display_name="Backup fixture", slug="backup_fixture", provider="google_live", prompt="Private fixture")
        wal = Path(str(source) + "-wal")
        assert wal.stat().st_size > 0
        main_only = tmp_path / "main-only.db"
        shutil.copyfile(source, main_only)
        with sqlite3.connect(main_only) as conn:
            assert conn.execute("SELECT count(*) FROM agents").fetchone() == (0,)

        modes = {p: stat.S_IMODE(p.stat().st_mode) for p in (source, wal, Path(str(source) + "-shm"))}
        destination = tmp_path / "private backup" / "agents.db"
        result = backup(source, destination)
        assert result.returncode == 0, result.stderr
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
        assert stat.S_IMODE(destination.parent.stat().st_mode) == 0o700
        assert list(destination.parent.iterdir()) == [destination]
        assert {p: stat.S_IMODE(p.stat().st_mode) for p in modes} == modes

        restored = tmp_path / "restored" / "agents.db"
        restored.parent.mkdir(mode=0o700)
        shutil.copyfile(destination, restored)
        restored.chmod(0o600)
        reopened = AgentsStore(str(restored))
        try:
            row = reopened.conn.execute("SELECT slug, prompt FROM agents").fetchone()
            assert tuple(row) == ("backup_fixture", "Private fixture")
            assert reopened.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            for p in (restored, Path(str(restored) + "-wal"), Path(str(restored) + "-shm")):
                assert stat.S_IMODE(p.stat().st_mode) == 0o600
        finally:
            reopened.close()
    finally:
        store.close()


@pytest.mark.parametrize("kind", ["missing", "corrupt", "unreadable"])
def test_failed_snapshot_does_not_publish_a_backup(tmp_path, kind):
    source = tmp_path / "source.db"
    if kind == "corrupt":
        source.write_bytes(b"not a sqlite database")
    elif kind == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root can read owner-unreadable files")
        with sqlite3.connect(source) as conn:
            conn.execute("CREATE TABLE fixture (value)")
        source.chmod(0)
    destination = tmp_path / "private" / "agents.db"
    result = backup(source, destination)
    assert result.returncode != 0
    assert "SQLite backup failed:" in result.stderr
    assert not destination.exists()
    assert not list(destination.parent.glob(".sqlite-snapshot-*"))
    if kind == "missing":
        assert not source.exists()


@pytest.mark.parametrize("symlink", [False, True])
def test_snapshot_never_overwrites_an_existing_destination(tmp_path, symlink):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    destination = tmp_path / "private" / "backup.db"
    destination.parent.mkdir(mode=0o700)
    existing = tmp_path / "keep.db" if symlink else destination
    existing.write_bytes(b"keep this backup")
    if symlink:
        destination.symlink_to(existing)
    result = backup(source, destination)
    assert result.returncode != 0
    assert "SQLite backup failed:" in result.stderr
    assert existing.read_bytes() == b"keep this backup"
    assert not list(destination.parent.glob(".sqlite-snapshot-*"))


def test_snapshot_refuses_a_shared_destination_directory(tmp_path):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    destination = tmp_path / "shared" / "backup.db"
    destination.parent.mkdir()
    destination.parent.chmod(0o755)
    result = backup(source, destination)
    assert result.returncode != 0
    assert "SQLite backup failed:" in result.stderr
    assert not destination.exists()
    assert stat.S_IMODE(destination.parent.stat().st_mode) == 0o755


def test_backup_deadline_cleans_up_without_publishing(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    ticks = iter([0, 31])
    monkeypatch.setattr("scripts.backup_sqlite.time.monotonic", lambda: next(ticks))
    destination = tmp_path / "private" / "backup.db"
    with pytest.raises(TimeoutError):
        snapshot(source, destination)
    assert not list(destination.parent.iterdir())


def test_destination_created_during_snapshot_is_not_replaced(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    destination = tmp_path / "private" / "backup.db"
    link = os.link

    def race(temporary, target):
        target.write_bytes(b"concurrent backup")
        link(temporary, target)

    monkeypatch.setattr("scripts.backup_sqlite.os.link", race)
    with pytest.raises(FileExistsError):
        snapshot(source, destination)
    assert destination.read_bytes() == b"concurrent backup"
    assert list(destination.parent.iterdir()) == [destination]


@pytest.mark.parametrize("broken_history", [False, True])
@pytest.mark.parametrize("local_override", [False, True])
@pytest.mark.parametrize("root_restore", [False, True])
def test_documented_backup_and_restore_commands(tmp_path, broken_history, local_override, root_restore):
    command = documented_block("# backup.sh -")
    repo = tmp_path / "fixture-repo"
    (repo / "config").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copyfile(SCRIPT, repo / "scripts/backup_sqlite.py")
    (repo / ".env").write_text("EXAMPLE=fixture\n")
    (repo / "config/ai-agent.yaml").write_text("providers: {}\n")
    if local_override:
        (repo / "config/ai-agent.local.yaml").write_text("fixture: restored\n")
    (repo / "docker-compose.yml").write_text("services: {}\n")
    (repo / "docker-compose.custom.yml").write_text("services: {fixture: {}}\n")
    agents = tmp_path / "custom mount" / "agents.db"
    agents.parent.mkdir()
    store = AgentsStore(str(agents))
    try:
        store.create(display_name="Documented backup", slug="doc_fixture", provider="google_live", prompt="Fixture prompt")
        history = tmp_path / "history.db"
        if broken_history:
            history.write_bytes(b"broken history")
        else:
            with sqlite3.connect(history) as conn:
                conn.execute("CREATE TABLE calls (value)")
                conn.execute("INSERT INTO calls VALUES ('history fixture')")
        env = dict(os.environ, BACKUP_DIR=str(tmp_path / "backups"),
                   AGENTS_DB_HOST_PATH=str(agents), HISTORY_DB_HOST_PATH=str(history))
        result = subprocess.run(["bash", "-c", command], cwd=repo, env=env,
                                capture_output=True, text=True, timeout=40)
        sets = list((tmp_path / "backups").iterdir())
        assert len(sets) == 1
        completed = sets[0] / "COMPLETE"
        if broken_history:
            assert result.returncode != 0
            assert not completed.exists()
            assert "backup completed:" not in result.stdout
            return
        assert result.returncode == 0, result.stderr
        assert completed.is_file()
        for path in sets[0].rglob("*"):
            assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)

        recovery = tmp_path / "recovery"
        (recovery / "config").mkdir(parents=True)
        (recovery / "config/ai-agent.local.yaml").write_text("stale override\n")
        (recovery / "docker-compose.yml").write_text("stale mounts\n")
        (recovery / "docker-compose.extra.yml").write_text("stale overlay\n")
        old_data = recovery / "data/operator"
        old_data.mkdir(parents=True)
        for name in ("data/operator/agents.db", "data/call_history.db"):
            for suffix in ("", "-wal", "-shm"):
                (recovery / (name + suffix)).write_bytes(b"preserve previous state")
        restore = documented_block('LATEST_BACKUP="/private/backup/verified-set"')
        restore = restore.replace('LATEST_BACKUP="/private/backup/verified-set"', 'LATEST_BACKUP="$VERIFIED_TEST_SET"')
        restore_env = dict(os.environ, VERIFIED_TEST_SET=str(sets[0]))
        # Choose the intended branch independently of pytest's actual UID.
        stub_bin = tmp_path / "restore-bin"
        stub_bin.mkdir()
        (stub_bin / "id").write_text("#!/bin/sh\nprintf '%s\\n' " + ("0" if root_restore else "1") + "\n")
        (stub_bin / "id").chmod(0o700)
        restore_env["PATH"] = str(stub_bin) + os.pathsep + os.environ["PATH"]
        if root_restore:
            # Exercise root-only command selection without privileged execution.
            installer = stub_bin / "install"
            installer.write_text('#!' + sys.executable + '\n' + '''import json, os, subprocess, sys
with open(os.environ["INSTALL_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(subprocess.run([os.environ["REAL_INSTALL"], *sys.argv[1:]]).returncode)
''')
            installer.chmod(0o700)
            restore_env.update(PATH=str(stub_bin) + os.pathsep + os.environ["PATH"],
                               RESTORE_UID=str(os.geteuid()), RESTORE_GID=str(os.getegid()),
                               REAL_INSTALL=shutil.which("install"), INSTALL_LOG=str(tmp_path / "installs.jsonl"))
        result = subprocess.run(["bash", "-c", restore], cwd=recovery,
                                env=restore_env,
                                capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stderr
        if root_restore:
            installs = [json.loads(line) for line in (tmp_path / "installs.jsonl").read_text().splitlines()]
            assert installs
            for args in installs:
                assert args[args.index("-o") + 1] == str(os.geteuid())
                assert args[args.index("-g") + 1] == str(os.getegid())
        reopened = AgentsStore(str(recovery / "data/operator/agents.db"))
        try:
            assert reopened.conn.execute("SELECT slug FROM agents").fetchone()[0] == "doc_fixture"
        finally:
            reopened.close()
        with sqlite3.connect(recovery / "data/call_history.db") as conn:
            assert conn.execute("SELECT value FROM calls").fetchone()[0] == "history fixture"
        assert stat.S_IMODE((recovery / "data/operator/agents.db").stat().st_mode) == 0o600
        assert (recovery / ".env").read_text() == "EXAMPLE=fixture\n"
        assert (recovery / "docker-compose.yml").read_text() == "services: {}\n"
        assert (recovery / "docker-compose.custom.yml").read_text() == "services: {fixture: {}}\n"
        assert not (recovery / "docker-compose.extra.yml").exists()
        saved = next(recovery.glob("restore-before-*"))
        for name in ("data/operator/agents.db", "data/call_history.db"):
            for suffix in ("", "-wal", "-shm"):
                assert (saved / (name + suffix)).read_bytes() == b"preserve previous state"
            for suffix in ("-wal", "-shm"):
                assert not (recovery / (name + suffix)).exists()
        assert (saved / "config/ai-agent.local.yaml").read_text() == "stale override\n"
        for name in (".env", "config/ai-agent.yaml", "data/operator/agents.db", "data/call_history.db"):
            assert (recovery / name).stat().st_uid == os.geteuid()
        if local_override:
            assert (recovery / "config/ai-agent.local.yaml").read_text() == "fixture: restored\n"
        else:
            assert not (recovery / "config/ai-agent.local.yaml").exists()
    finally:
        store.close()


def test_restore_without_completion_marker_stops_before_writes(tmp_path):
    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    (recovery / ".env").write_text("keep current state")
    restore = documented_block('LATEST_BACKUP="/private/backup/verified-set"')
    restore = restore.replace('LATEST_BACKUP="/private/backup/verified-set"', 'LATEST_BACKUP="$VERIFIED_TEST_SET"')
    result = subprocess.run(["bash", "-c", restore], cwd=recovery,
                            env=dict(os.environ, VERIFIED_TEST_SET=str(incomplete)),
                            capture_output=True, text=True, timeout=40)
    assert result.returncode != 0
    assert (recovery / ".env").read_text() == "keep current state"
    assert list(recovery.iterdir()) == [recovery / ".env"]


def test_root_restore_requires_service_identity_before_writes(tmp_path):
    completed = tmp_path / "completed"
    (completed / "config").mkdir(parents=True)
    (completed / "operator").mkdir()
    for name in ("COMPLETE", ".env", "config/ai-agent.yaml", "operator/agents.db", "call_history.db", "docker-compose.yml"):
        (completed / name).touch()
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    (recovery / ".env").write_text("keep current state")
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    (stub_bin / "id").write_text("#!/bin/sh\nprintf '0\\n'\n")
    (stub_bin / "id").chmod(0o700)
    env = dict(os.environ, VERIFIED_TEST_SET=str(completed),
               PATH=str(stub_bin) + os.pathsep + os.environ["PATH"])
    env.pop("RESTORE_UID", None)
    env.pop("RESTORE_GID", None)
    restore = documented_block('LATEST_BACKUP="/private/backup/verified-set"')
    restore = restore.replace('LATEST_BACKUP="/private/backup/verified-set"', 'LATEST_BACKUP="$VERIFIED_TEST_SET"')
    result = subprocess.run(["bash", "-c", restore], cwd=recovery, env=env,
                            capture_output=True, text=True, timeout=40)
    assert result.returncode != 0
    assert "RESTORE_UID" in result.stderr
    assert list(recovery.iterdir()) == [recovery / ".env"]
    assert (recovery / ".env").read_text() == "keep current state"


def test_snapshot_syncs_file_and_new_directory_chain(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    destination = tmp_path / "private" / "nested" / "backup.db"
    synced = []
    fsync = os.fsync

    def record(fd):
        info = os.fstat(fd)
        synced.append((info.st_dev, info.st_ino))
        fsync(fd)

    monkeypatch.setattr("scripts.backup_sqlite.os.fsync", record)
    snapshot(source, destination)
    expected = [destination, destination.parent, *destination.parent.parents]
    assert synced == [(p.stat().st_dev, p.stat().st_ino) for p in expected]


def test_retry_syncs_directories_left_by_failed_attempt(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    destination = tmp_path / "private" / "nested" / "backup.db"
    with pytest.raises(sqlite3.OperationalError):
        snapshot(source, destination)
    assert destination.parent.is_dir()
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    synced = []
    fsync = os.fsync

    def record(fd):
        info = os.fstat(fd)
        synced.append((info.st_dev, info.st_ino))
        fsync(fd)

    monkeypatch.setattr("scripts.backup_sqlite.os.fsync", record)
    snapshot(source, destination)
    expected = [destination, destination.parent, *destination.parent.parents]
    assert synced == [(p.stat().st_dev, p.stat().st_ino) for p in expected]


def test_directory_sync_failure_is_reported(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    destination = tmp_path / "private" / "backup.db"
    fsync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("directory sync refused")
        fsync(fd)

    monkeypatch.setattr("scripts.backup_sqlite.os.fsync", fail_directory)
    with pytest.raises(OSError, match="directory sync refused"):
        snapshot(source, destination)
    assert not list(destination.parent.glob(".sqlite-snapshot-*"))


@pytest.mark.parametrize("transport", ["remote", "s3"])
@pytest.mark.parametrize("fail_data", [False, True])
def test_transfer_uses_custom_path_and_publishes_marker_last(tmp_path, transport, fail_data):
    # Transport executables are local recording stubs; no remote/API call occurs.
    repo = tmp_path / "repo"
    repo.mkdir()
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    stub = '#!' + sys.executable + '\n' + '''import json, os, sys
with open(os.environ["TRANSFER_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ["FAIL_DATA"] == "1" and "--exclude" in sys.argv:
    sys.exit(7)
'''
    executable = stub_bin / ("rsync" if transport == "remote" else "aws")
    executable.write_text(stub)
    executable.chmod(0o700)
    (repo / "backup.sh").write_text("#!/bin/bash\nexit 0\n")
    (repo / "backup.sh").chmod(0o700)
    backup_dir = tmp_path / "custom backups"
    completed = backup_dir / "backup_fixture"
    completed.mkdir(parents=True)
    (completed / "COMPLETE").touch()
    (backup_dir / "backup_failed").mkdir()
    log = tmp_path / "transfer.jsonl"
    env = dict(os.environ, PATH=str(stub_bin) + os.pathsep + os.environ["PATH"],
               BACKUP_DIR=str(backup_dir), TRANSFER_LOG=str(log), FAIL_DATA=str(int(fail_data)))
    result = subprocess.run(["bash", "-c", documented_block(f"# {transport}-backup.sh -")],
                            cwd=repo, env=env, capture_output=True, text=True, timeout=40)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == (1 if fail_data else 2)
    assert "--exclude" in calls[0] and "COMPLETE" in calls[0]
    assert any(str(completed) in arg for arg in calls[0])
    assert result.returncode != 0 if fail_data else result.returncode == 0
    if not fail_data:
        assert str(completed / "COMPLETE") in calls[1]


def test_documented_cron_setup_provisions_script_and_private_log(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    script = repo / "backup.sh"
    script.write_text("#!/bin/bash\nprintf 'fixture backup done\\n'\n")
    script.chmod(0o600)
    log_dir = tmp_path / "private log"
    setup = documented_block("# Prepare backup scheduling")
    setup = setup.replace("$HOME/.local/state/ava", str(log_dir))
    result = subprocess.run(["bash", "-ec", setup], cwd=repo,
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr
    cron = documented_block("# Daily backup at 2 AM")
    entry = next(line for line in cron.splitlines() if line.startswith("0 2 "))
    command = entry.split(maxsplit=5)[5]
    command = command.replace("/path/to/AVA-AI-Voice-Agent-for-Asterisk", str(repo))
    command = command.replace("$HOME/.local/state/ava", str(log_dir))
    result = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr
    assert (log_dir / "backup.log").read_text() == "fixture backup done\n"
    assert stat.S_IMODE((log_dir / "backup.log").stat().st_mode) == 0o600
