"""Exercise the same export lifecycle on each supported SQL dialect."""
import concurrent.futures
import json
import os
import shutil
import subprocess
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from src.core.call_export import CallExporter, get_install_id


def new_exporter(url, install="installation-a", **settings):
    return CallExporter(
        url, install_id=install, prefix="test_", transcripts=settings.get("transcripts", "include"),
        numbers=settings.get("numbers", "include"),
    )


def record(version, secret="private quote"):
    return {
        "call_id": "Case-1", "record_version": version, "caller_number": "+1 (202) 555-0148",
        "called_number": "+1-202-555-0129", "outcome": "completed", "external_disposition": f"state-{version}",
        "conversation_history": [{"role": "user", "content": secret}],
        "post_call_tool_calls": [{"name": "send_summary", "status": "ok", "result": secret}],
        "diagnostics_snapshot": {"stage_events": {"v": 1, "events": {
            "pbx_stasis_entered": {"at_ms": version * 10, "source": "ari", "detail": secret},
        }}},
    }


def rows(engine, table):
    with engine.connect() as conn:
        return [dict(row) for row in conn.execute(text(f"SELECT * FROM test_{table}")).mappings()]


def exercise(url):
    reader = create_engine(url)
    a = new_exporter(url)
    b = new_exporter(url, "installation-b", transcripts="omit", numbers="mask")
    try:
        a.ensure_schema()
        b.ensure_schema()
        assert set(inspect(reader).get_table_names()) == {"test_calls", "test_call_turns", "test_call_stage_events", "test_schema"}
        assert len(rows(reader, "schema")) == 1
        call = record(1)
        turns = {"Case-1": [{"turn_index": 0, "total_ms": 15}, {"turn_index": 1, "total_ms": 30}]}
        a.export([call], turns)
        b.export([call], turns)
        a.export([record(2)], {"Case-1": [{"turn_index": 0, "total_ms": 45}]})
        a.export([call], turns)
        data = {r["install_id"]: r for r in rows(reader, "calls")}
        assert len(data) == 2
        assert data["installation-a"]["record_version"] == 2
        assert data["installation-a"]["external_disposition"] == "state-2"
        assert "private quote" in str(data["installation-a"]["conversation_history"])
        assert data["installation-b"]["conversation_history"] is None
        assert data["installation-b"]["caller_number"].endswith("0148")
        assert "555" not in data["installation-b"]["caller_number"]
        assert [(r["total_ms"], r["record_version"]) for r in rows(reader, "call_turns") if r["install_id"] == "installation-a"] == [(45, 2)]
        assert [(r["at_ms"], r["record_version"]) for r in rows(reader, "call_stage_events") if r["install_id"] == "installation-a"] == [(20, 2)]

        # Tightening privacy must rewrite the same version, including child/opaque data.
        tightened = new_exporter(url, numbers="omit", transcripts="omit")
        try:
            tightened.export([record(2)], {"Case-1": []})
        finally:
            tightened.close()
        assert all("private quote" not in str(r) and "555-0148" not in str(r)
                   for table in ("calls", "call_stage_events") for r in rows(reader, table) if r["install_id"] == "installation-a")
        a.tombstone([("Case-1", 1)])
        assert next(r for r in rows(reader, "calls") if r["install_id"] == "installation-a")["deleted_at"] is None
        a.tombstone([("Case-1", 3)])
        a.tombstone([("Case-1", 3)])
        a.export([record(3), record(1)], turns)
        deleted = next(r for r in rows(reader, "calls") if r["install_id"] == "installation-a")
        assert deleted["deleted_at"] and deleted["record_version"] == 3
        assert deleted["caller_number"] is None and deleted["conversation_history"] is None
        for table in ("call_turns", "call_stage_events"):
            assert {r["install_id"] for r in rows(reader, table)} == {"installation-b"}
        a.tombstone([("not-exported-before-delete", 8)])
        a.export([{**record(7), "call_id": "not-exported-before-delete"}], {})
        assert next(r for r in rows(reader, "calls") if r["call_id"] == "not-exported-before-delete")["deleted_at"]
        b.tombstone(["Case-1"])
        b.tombstone(["Case-1"])
        assert next(r for r in rows(reader, "calls") if r["install_id"] == "installation-b")["record_version"] == 2
        # Concurrent live, stale and delete deliveries cannot mix child versions
        # or resurrect an equal-version parent after deletion.
        gate = threading.Barrier(3)
        def deliver(kind):
            gate.wait(timeout=10)
            if kind == "delete":
                a.tombstone([("parallel", 6)])
            else:
                a.export([{**record(kind), "call_id": "parallel"}],
                         {"parallel": [{"turn_index": 1, "total_ms": kind}]})
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(deliver, (5, "delete", 6)))
        parallel = next(r for r in rows(reader, "calls") if r["call_id"] == "parallel")
        assert parallel["record_version"] == 6 and parallel["deleted_at"]
        for table in ("call_turns", "call_stage_events"):
            assert "parallel" not in {r["call_id"] for r in rows(reader, table)}
        before = sorted(str(r) for r in rows(reader, "calls"))
        assert a.check() == {"ok": True, "error": None}
        assert before == sorted(str(r) for r in rows(reader, "calls"))
    finally:
        a.close()
        b.close()
        reader.dispose()


def test_sqlite_export_lifecycle(tmp_path):
    exercise(f"sqlite:///{tmp_path/'db'}")


def test_atomic_batch_and_masked_text(tmp_path):
    url = f"sqlite:///{tmp_path/'db'}"
    exp = new_exporter(url, transcripts="mask", numbers="omit")
    reader = create_engine(url)
    try:
        exp.ensure_schema()
        exp.export([record(1)], {})
        row = rows(reader, "calls")[0]
        assert row["conversation_history"] is not None and "private quote" not in str(row)
        assert row["caller_number"] is None and row["called_number"] is None
        with pytest.raises((ValueError, SQLAlchemyError)):
            exp.export([record(2)], {"Case-1": [{"turn_index": 1}, {"turn_index": 1}]})
        assert rows(reader, "calls")[0]["record_version"] == 1
    finally:
        exp.close()
        reader.dispose()


def test_private_reporting_retains_operational_stages(tmp_path):
    url = f"sqlite:///{tmp_path/'db'}"
    exp = new_exporter(url, transcripts="omit", numbers="omit")
    reader = create_engine(url)
    try:
        exp.ensure_schema()
        call = record(1)
        stages = call["diagnostics_snapshot"]["stage_events"]
        stages["transfer"] = {"state": "answered", "evidence": "private quote"}
        stages["hangup"] = {"side": "caller", "cause": "private quote"}
        stages["tools"] = [{"name": "order", "status": "ok", "result": "private quote"}]
        exp.export([call], {"Case-1": [{"turn_index": 1, "stack": "lab +1 (202) 555-0148"}]})
        snapshot = json.loads(rows(reader, "calls")[0]["diagnostics_snapshot"])["stage_events"]
        assert snapshot["transfer"]["state"] == "answered" and snapshot["hangup"]["side"] == "caller"
        assert snapshot["tools"][0]["status"] == "ok" and "private quote" not in str(snapshot)
        assert "555" not in rows(reader, "call_turns")[0]["stack"]
    finally:
        exp.close()
        reader.dispose()


def test_owned_schema_and_payload_secret_redaction(tmp_path):
    url = f"sqlite:///{tmp_path/'db'}"
    exp = new_exporter(url)
    reader = create_engine(url)
    try:
        with reader.begin() as conn:
            conn.execute(text("CREATE TABLE test_calls (operator_content TEXT)"))
            conn.execute(text("INSERT INTO test_calls VALUES ('keep')"))
        assert exp.check()["ok"] is False
        assert rows(reader, "calls") == [{"operator_content": "keep"}]
        assert inspect(reader).get_table_names() == ["test_calls"]
        with reader.begin() as conn:
            conn.execute(text("DROP TABLE test_calls"))
        exp.ensure_schema()
        call = record(1)
        call["call_metadata"] = {"headers": {"Authorization": "synthetic credential"}}
        exp.export([call], {})
        assert "synthetic credential" not in str(rows(reader, "calls"))
    finally:
        exp.close()
        reader.dispose()


def test_install_id_is_stable_under_concurrency(tmp_path):
    path = tmp_path / "data" / "install_id"
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        values = set(pool.map(get_install_id, [path] * 24))
    assert values == {str(uuid.UUID(path.read_text().strip()))}


@pytest.mark.parametrize("prefix", ["", "aa.b", "x;DROP", "9aaa", "a"*55])
def test_unsafe_prefix_is_rejected(prefix):
    with pytest.raises(ValueError):
        CallExporter("sqlite://", install_id="a", prefix=prefix, transcripts="omit", numbers="omit")


def test_bad_target_is_lazy_and_check_is_secret_safe(tmp_path):
    secret = "synthetic-export-secret"
    exp = new_exporter(f"sqlite:///{tmp_path/secret/'absent'/'db'}")
    try:
        result = exp.check()
        assert result["ok"] is False and result["error"]
        assert secret not in json.dumps(result)
    finally:
        exp.close()


@pytest.mark.integration
@pytest.mark.parametrize("dialect,image,port", [
    ("postgresql+psycopg", "postgres:16-alpine", "5432"),
    ("mysql+pymysql", "mariadb:11.4", "3306"),
])
def test_container_export_lifecycle(dialect, image, port):
    if not shutil.which("docker"):
        pytest.skip("Docker client unavailable")
    try:
        available = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                                   capture_output=True, timeout=8)
    except subprocess.TimeoutExpired:
        pytest.skip("Docker daemon unavailable")
    if available.returncode:
        pytest.skip("Docker daemon unavailable")
    name = f"ava-test-export-{uuid.uuid4().hex}"
    password = uuid.uuid4().hex
    if port == "5432":
        settings = {"POSTGRES_DB": "exportdb", "POSTGRES_USER": "exporter", "POSTGRES_PASSWORD": password}
    else:
        settings = {"MARIADB_DATABASE": "exportdb", "MARIADB_USER": "exporter", "MARIADB_PASSWORD": password,
                    "MARIADB_RANDOM_ROOT_PASSWORD": "1"}
    try:
        subprocess.run(["docker", "run", "--rm", "-d", "--name", name, "-p", f"127.0.0.1::{port}",
                        *[arg for key in settings for arg in ("-e", key)], image],
                       check=True, capture_output=True, timeout=180, env={**os.environ, **settings})
        host_port = subprocess.check_output(["docker", "port", name, f"{port}/tcp"], text=True).strip().split(":")[-1]
        url = f"{dialect}://exporter:{password}@127.0.0.1:{host_port}/exportdb"
        reader = create_engine(url, connect_args={"connect_timeout": 2})
        try:
            deadline = time.monotonic() + 90
            while True:
                try:
                    with reader.connect() as conn:
                        conn.execute(text("SELECT 1"))
                    break
                except SQLAlchemyError:
                    if time.monotonic() >= deadline:
                        pytest.fail(f"{image} did not become ready")
                    time.sleep(0.25)
        finally:
            reader.dispose()
        exercise(url)
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, timeout=20)


@pytest.mark.parametrize(("number", "suffix"), [("12345", "45"), ("123456", "56"), ("1234567", "4567")])
def test_short_number_privacy_applies_to_fields_and_unlabelled_transcript_digits(tmp_path, number, suffix):
    exporter = new_exporter(f"sqlite:///{tmp_path / 'report.db'}", transcripts="include", numbers="mask")
    try:
        exporter.ensure_schema()
        row = record(1)
        row["caller_number"] = number
        row["conversation_history"] = [{"role": "user", "content": "Reference 76543 then 765432"}]
        exporter.export([row], {})
        with exporter.engine.connect() as conn:
            fields = conn.execute(exporter.calls.select()).mappings().one()
        assert fields["caller_number"] == "***" + suffix
        assert fields["conversation_history"][0]["content"] == "Reference ***43 then ***32"
    finally:
        exporter.close()


@pytest.mark.parametrize(("url", "case"), [
    ("postgresql://fixture.invalid/report", "postgres"),
    ("mysql://fixture.invalid/report", "mysql"),
    ("mysql://fixture.invalid/report", "mariadb"),
])
def test_remote_driver_deadlines_without_opening_a_socket(url, case, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    exporter = new_exporter(url)
    class Observed(Exception):
        pass
    options = {}
    def observe(*args, **params):
        options.update(params)
        raise Observed
    monkeypatch.setattr(exporter.engine.dialect, "connect", observe)
    try:
        with pytest.raises(Observed):
            exporter.engine.connect()
        assert options["connect_timeout"] == 5
        if case == "postgres":
            assert "statement_timeout=15000" in options["options"]
            assert "lock_timeout=5000" in options["options"]
            assert options["keepalives"] == 1
        else:
            assert options["read_timeout"] == options["write_timeout"] == 20
            raw = MagicMock()
            wrapper = SimpleNamespace(connection=SimpleNamespace(dbapi_connection=raw),
                                      dialect=SimpleNamespace(is_mariadb=case=="mariadb"))
            exporter.engine.dispatch.engine_connect(wrapper)
            statements = [args[0][0] for args in raw.cursor.return_value.__enter__.return_value.execute.call_args_list]
            expected = "max_statement_time=15" if case=="mariadb" else "max_execution_time=15000"
            assert "SET SESSION " + expected in statements
    finally:
        exporter.close()


@pytest.mark.parametrize("user_options", ["", "-c application_name=fixture"])
def test_pg_pooler_fallback_enforces_timeouts_each_transaction_and_preserves_user_options(monkeypatch, user_options):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from urllib.parse import urlencode

    exporter = new_exporter("postgresql://fixture.invalid/report?" + urlencode({"options": user_options}))
    try:
        engine = exporter.engine
        from psycopg import OperationalError
        connection = Mock()
        raw = Mock(side_effect=[OperationalError("unsupported startup parameter: options"), connection])
        monkeypatch.setattr(engine.dialect, "connect", raw)
        info = SimpleNamespace(info={})
        params = {"connect_timeout": 5, "options": (user_options + " -c statement_timeout=15000 -c lock_timeout=5000").strip()}
        listeners = list(engine.dialect.dispatch.do_connect)
        assert len(listeners) == 1
        assert listeners[0](engine.dialect, info, (), params) is connection
        assert raw.call_count == 2
        assert raw.call_args.kwargs == ({"connect_timeout": 5, "options": user_options} if user_options else {"connect_timeout": 5})
        session = Mock(info=info.info)
        for _ in range(2):
            engine.dispatch.begin(session)
        assert [call.args[0] for call in session.exec_driver_sql.call_args_list] == [
            "SET LOCAL statement_timeout = 15000", "SET LOCAL lock_timeout = 5000"] * 2
        raw.reset_mock(side_effect=True)
        raw.side_effect = OperationalError("authentication failed")
        with pytest.raises(OperationalError):
            listeners[0](engine.dialect, info, (), params)
        assert raw.call_count == 1
    finally:
        exporter.close()
