"""Exercise the host backup command with real SQLite WAL and filesystem state."""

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
def test_documented_backup_and_restore_commands(tmp_path, broken_history):
    document = (ROOT / "docs/PRODUCTION_DEPLOYMENT.md").read_text()
    blocks = re.findall(r"^[ ]*```bash\n(.*?)^[ ]*```", document, re.MULTILINE | re.DOTALL)
    command = next(block for block in blocks if "# backup.sh -" in block)
    repo = tmp_path / "fixture-repo"
    (repo / "config").mkdir(parents=True)
    (repo / "scripts").mkdir()
    shutil.copyfile(SCRIPT, repo / "scripts/backup_sqlite.py")
    (repo / ".env").write_text("EXAMPLE=fixture\n")
    (repo / "config/ai-agent.yaml").write_text("providers: {}\n")
    (repo / "docker-compose.yml").write_text("services: {}\n")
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
        restore = textwrap.dedent(next(block for block in blocks if 'LATEST_BACKUP="/private/backup/verified-set"' in block))
        restore = restore.replace('LATEST_BACKUP="/private/backup/verified-set"', 'LATEST_BACKUP="$VERIFIED_TEST_SET"')
        result = subprocess.run(["bash", "-ec", restore], cwd=recovery,
                                env=dict(os.environ, VERIFIED_TEST_SET=str(sets[0])),
                                capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stderr
        reopened = AgentsStore(str(recovery / "data/operator/agents.db"))
        try:
            assert reopened.conn.execute("SELECT slug FROM agents").fetchone()[0] == "doc_fixture"
        finally:
            reopened.close()
        with sqlite3.connect(recovery / "data/call_history.db") as conn:
            assert conn.execute("SELECT value FROM calls").fetchone()[0] == "history fixture"
        assert stat.S_IMODE((recovery / "data/operator/agents.db").stat().st_mode) == 0o600
        assert (recovery / ".env").read_text() == "EXAMPLE=fixture\n"
    finally:
        store.close()
