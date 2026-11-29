"""B7: VICIdial logged-in state on mappings and the Remote agents summary."""

import asyncio
from datetime import datetime, timedelta, timezone

from api import vicidial as vicidial_api
from src.core.call_history import CallRecord
from src.integrations.vicidial import VicidialApiResult
from test_vicidial_api import _client, _connection_payload, _mapping_payload


def _two_connections(store):
    first = store.save_connection(_connection_payload(), "connection-1")
    second_payload = _connection_payload()
    second_payload["name"] = "Second VICIdial"
    second = store.save_connection(second_payload, "connection-2")
    store.save_mapping(_mapping_payload(first["id"]), "mapping-1")
    other = _mapping_payload(second["id"])
    other.update({"name": "Second mapping", "trusted_context": "from-vicidial-ra-2",
                  "conf_exten": "8471", "trusted_endpoint": "vicidial-ra-2"})
    store.save_mapping(other, "mapping-2")
    return first, second


def _verify(store, kind, record_id, result):
    assert store.record_verification(kind=kind, record_id=record_id, result=result)


class _Agents:
    """Fake client: answers logged_in_agents for whichever connections are listed."""

    calls = []

    def __init__(self, connection):
        self.connection_id = connection["id"]

    async def logged_in_agents(self):
        _Agents.calls.append(self.connection_id)
        return VicidialApiResult(True, "logged_in_agents", "ok",
                                 rows=[{"user": "9001", "status": "READY"}])


class _FailingAgents(_Agents):
    async def logged_in_agents(self):
        raise RuntimeError("remote refused")


class _SlowAgents(_Agents):
    async def logged_in_agents(self):
        await asyncio.sleep(10)


class _History:
    def __init__(self, records):
        self.records = records
        self.ranges = []

    async def list_external_activity(self, platform, start_date, end_date=None, mapping_id=None, max_rows=5000):
        assert platform == "vicidial"
        self.ranges.append((start_date, end_date))
        return self.records


def _record(record_id, seconds, *, finalized=True, outcome="completed"):
    now = datetime.now(timezone.utc)
    return CallRecord(
        id=record_id, call_id=f"asterisk-{record_id}", start_time=now,
        end_time=now + timedelta(seconds=seconds), duration_seconds=seconds,
        context_name="demo_deepgram", outcome=outcome, external_platform="vicidial",
        external_direction="outbound", external_disposition="AIHU" if finalized else None,
        external_metadata={"mapping_id": "mapping-1", "finalized": finalized,
                           "disposition_label": "ai_hangup"},
    )


def test_mappings_report_logged_in_only_for_verified_connections(monkeypatch, tmp_path):
    client, store = _client(monkeypatch, tmp_path)
    _two_connections(store)
    _verify(store, "connection", "connection-1", {"ready": True})
    _verify(store, "connection", "connection-2", {"ready": False})
    _Agents.calls = []
    monkeypatch.setattr(vicidial_api, "VicidialApiClient", _Agents)

    rows = {row["id"]: row for row in client.get("/api/outbound/vicidial/mappings").json()}

    assert _Agents.calls == ["connection-1"]
    assert rows["mapping-1"]["logged_in_now"] is True
    assert rows["mapping-1"]["logged_in_available"] is True
    assert rows["mapping-1"]["logged_in_checked_at"]
    assert rows["mapping-2"]["logged_in_now"] is None
    assert rows["mapping-2"]["logged_in_available"] is False
    assert rows["mapping-2"]["logged_in_checked_at"] is None
    assert rows["mapping-1"]["connection"]["id"] == "connection-1"  # existing fields kept


def test_mapping_not_in_logged_in_rows_is_false(monkeypatch, tmp_path):
    client, store = _client(monkeypatch, tmp_path)
    _two_connections(store)
    _verify(store, "connection", "connection-2", {"ready": True})

    class _Nobody(_Agents):
        async def logged_in_agents(self):
            return VicidialApiResult(True, "logged_in_agents", "ok", rows=[{"user": "7777"}])

    monkeypatch.setattr(vicidial_api, "VicidialApiClient", _Nobody)
    rows = {row["id"]: row for row in client.get("/api/outbound/vicidial/mappings").json()}
    assert rows["mapping-2"]["logged_in_now"] is False
    assert rows["mapping-2"]["logged_in_available"] is True


def test_remote_failure_or_timeout_yields_null_never_5xx(monkeypatch, tmp_path):
    client, store = _client(monkeypatch, tmp_path)
    _two_connections(store)
    _verify(store, "connection", "connection-1", {"ready": True})
    _verify(store, "connection", "connection-2", {"ready": True})
    monkeypatch.setattr(vicidial_api, "LOGGED_IN_CHECK_MAX_SECONDS", 0.05)
    monkeypatch.setattr(vicidial_api, "_call_history_store", lambda: _History([]))

    for fake in (_FailingAgents, _SlowAgents):
        monkeypatch.setattr(vicidial_api, "VicidialApiClient", fake)
        response = client.get("/api/outbound/vicidial/mappings")
        assert response.status_code == 200
        assert all(row["logged_in_now"] is None and row["logged_in_available"] is False
                   for row in response.json())
        summary = client.get("/api/outbound/vicidial/summary")
        assert summary.status_code == 200
        assert summary.json()["mappings"]["logged_in_now"] is None
        assert summary.json()["mappings"]["logged_in_available"] is False


def test_summary_with_verified_and_unverified_connection(monkeypatch, tmp_path):
    client, store = _client(monkeypatch, tmp_path)
    _two_connections(store)
    _verify(store, "connection", "connection-1", {"ready": True})
    _verify(store, "connection", "connection-2", {"ready": False})
    _verify(store, "mapping", "mapping-1", {
        "configuration_ready": True, "pbx_ready": True, "real_call": {"verified": True},
    })
    _verify(store, "mapping", "mapping-2", {"configuration_ready": False, "pbx_ready": True})
    history = _History([
        _record("one", 42), _record("two", 10, finalized=False, outcome="error"), _record("three", 8),
    ])
    monkeypatch.setattr(vicidial_api, "_call_history_store", lambda: history)
    monkeypatch.setattr(vicidial_api, "VicidialApiClient", _Agents)

    body = client.get("/api/outbound/vicidial/summary", params={"range": "7d"}).json()

    verified_at = store.get_connection("connection-1")["last_verified_at"]
    assert body["connections"] == {"total": 2, "verified": 1, "last_verified_at": verified_at}
    assert body["mappings"] == {
        "total": 2, "valid": 1, "logged_in_now": None, "logged_in_available": False,
        "extensions_reachable": 2,
    }
    assert body["activity"] == {"range": "7d", "handled": 3, "finalized": 2, "median_duration_s": 10}
    assert body["attention"] == {"unconfirmed_or_errors": 1, "confirmed_failures": 0, "needs_real_call_test": 1}
    assert body["generated_at"]


def test_summary_logged_in_count_when_every_connection_answers(monkeypatch, tmp_path):
    client, store = _client(monkeypatch, tmp_path)
    _two_connections(store)
    _verify(store, "connection", "connection-1", {"ready": True})
    _verify(store, "connection", "connection-2", {"ready": True})
    monkeypatch.setattr(vicidial_api, "_call_history_store", lambda: _History([]))
    monkeypatch.setattr(vicidial_api, "VicidialApiClient", _Agents)

    body = client.get("/api/outbound/vicidial/summary").json()

    assert body["mappings"]["logged_in_now"] == 2
    assert body["mappings"]["logged_in_available"] is True
    assert body["activity"] == {"range": "today", "handled": 0, "finalized": 0, "median_duration_s": None}


def test_summary_accepts_the_shared_period_chips_and_rejects_others(monkeypatch, tmp_path):
    client, _ = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(vicidial_api, "_call_history_store", lambda: _History([]))
    for range_name in ("24h", "7d", "30d", "all", "today"):
        response = client.get("/api/outbound/vicidial/summary", params={"range": range_name})
        assert response.status_code == 200, range_name
        assert response.json()["activity"]["range"] == range_name
    for path in ("/api/outbound/vicidial/summary", "/api/outbound/vicidial/activity"):
        assert client.get(path, params={"range": "90d"}).status_code == 422
