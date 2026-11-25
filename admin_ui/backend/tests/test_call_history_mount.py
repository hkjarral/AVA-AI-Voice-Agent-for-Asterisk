"""The operator check looks at immutable file evidence without opening a call record."""
from pathlib import Path
import sqlite3
from unittest.mock import AsyncMock

import pytest


def database(directory, table="call_records"):
    directory.mkdir()
    path = directory / "history.db"
    with sqlite3.connect(path) as db:
        db.execute(f"CREATE TABLE {table}(call_id TEXT, start_time TEXT, outcome TEXT)")
    return path


@pytest.fixture
def platform(tmp_path, monkeypatch):
    from src.core import call_history_mount as mount
    info = tmp_path / "mountinfo"
    boot = tmp_path / "boot"
    boot.write_text("fc253775-3184-45f8-966f-1258f94a4940")
    monkeypatch.setattr(mount, "MOUNTINFO", info)
    monkeypatch.setattr(mount, "BOOT_ID", boot)
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    info.write_text(f"10 0 8:9 / / rw - ext4 dev rw\n11 10 8:8 / {tmp_path} rw - ext4 dev rw\n")
    return mount, info, boot


@pytest.mark.asyncio
@pytest.mark.parametrize(("case","status"), [
    ("shared", "pass"), ("nonempty","pass"), ("file_only_bind","fail"), ("sidecar_only_bind","fail"), ("both_empty_distinct","fail"), ("absent","fail"),
    ("wrong_schema","fail"), ("unmounted","fail"), ("peer_missing","fail"),
    ("shared_file_private_sidecars","fail"), ("different_kernel","unknown"), ("older_peer","unknown"), ("disabled","not_applicable"),
])
async def test_operator_report_compares_both_history_stores(tmp_path, monkeypatch, platform, case, status):
    from services import connection_check
    mount, mountinfo, boot = platform
    path = database(tmp_path / "synthetic_engine")
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    if case == "nonempty":
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO call_records VALUES ('private-row-canary', '2026-01-01', 'completed')")
    if case in {"file_only_bind","sidecar_only_bind"}:
        point = str(path) if case == "file_only_bind" else str(path) + "-wal"
        with mountinfo.open("a") as info:
            info.write(f"12 11 8:7 / {point} rw - ext4 dev rw\n")
    if case == "peer_missing":
        monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "uncreated"))
    peer = {"section": "connection", "call_history_store": mount.observe()}
    if case == "both_empty_distinct":
        path = database(tmp_path / "synthetic_admin")
    elif case == "shared_file_private_sidecars":
        alias = tmp_path / "renamed.db"
        alias.hardlink_to(path)
        path = alias
    elif case == "absent":
        path = tmp_path / "synthetic_absent" / "missing.db"
    elif case == "wrong_schema":
        path = database(tmp_path / "wrong", "other_table")
    elif case == "unmounted":
        mountinfo.write_text("10 0 8:9 / / rw - ext4 dev rw\n")
    elif case == "different_kernel":
        boot.write_text("36b4d1e9-1637-4a55-be83-0e2489f74c64")
    elif case == "older_peer":
        peer = {"section": "connection"}
    elif case == "disabled":
        monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    for name in ("_host","_ari","_ports","_setup","_local_listener"):
        monkeypatch.setattr(connection_check,name,AsyncMock(return_value={}))
    monkeypatch.setattr(connection_check,"_engine",AsyncMock(return_value=peer))
    before = sorted(tmp_path.rglob("*"))
    rows = (await connection_check.report()).checks
    row = next(c for c in rows if c.id == "call_history_store")
    assert row.status == status
    assert row.fix if status in {"fail","unknown"} else not row.fix
    assert "private-row-canary" not in str(row)
    assert str(path) not in str(row)
    assert boot.read_text() not in str(row)
    assert sorted(tmp_path.rglob("*")) == before
    assert not path.exists() if case == "absent" else path.exists()


def test_wal_only_schema_is_inconclusive_without_touching_sidecars(platform, tmp_path, monkeypatch):
    mount, _, _ = platform
    path = tmp_path / "active.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE call_records(call_id, start_time, outcome)")
        db.commit()
        files = [path, Path(str(path)+"-wal"), Path(str(path)+"-shm")]
        before = [p.read_bytes() for p in files]
        assert mount.observe()["state"] == "unverified"
        assert [p.read_bytes() for p in files] == before
    finally:
        db.close()
    assert mount.observe()["state"] == "ready"
