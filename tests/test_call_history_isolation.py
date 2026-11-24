from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from src.core import call_history
from src.core.call_metadata import CallMetadataValidationError, validate_call_metadata_key


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED","true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED","true")
    return call_history.CallHistoryStore(db_path=str(tmp_path / "calls.db"))


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"turn_index":1, "total_ms":None, "stack":"pipeline"},
    {"turn_index":1, "total_ms":10, "stack":None},
    {"turn_index":0, "total_ms":10, "stack":"pipeline"},
    {"turn_index":1, "stack":"private-fixture"},
])
async def test_bad_turn_batch_preserves_call_queue_and_warns_once(store, monkeypatch, bad):
    log = Mock()
    monkeypatch.setattr(call_history, "logger", log)
    now = datetime.now(timezone.utc)
    record = call_history.CallRecord(call_id="isolated",start_time=now,end_time=now,outcome="completed")
    good = {"turn_index":0, "total_ms":10, "stack":"pipeline"}
    assert await store.save(record, turns=[good, bad])
    assert await store.save(record, turns=[good, bad])
    stored, turns, version = await store.read_export_record("isolated")
    assert stored["outcome"] == "completed" and turns == []
    assert version == 1 and await store.claim_export_batch() == [("isolated",1)]
    log.warning.assert_called_once()
    assert "private-fixture" not in repr(log.warning.call_args)


@pytest.mark.asyncio
async def test_non_json_diagnostics_and_tools_preserve_valid_data_and_export(store):
    class Opaque:
        def __repr__(self):
            raise AssertionError("Never stringify arbitrary runtime objects")
    cycle = {}
    cycle["again"] = cycle
    now = datetime.now(timezone.utc)
    record = call_history.CallRecord(call_id="odd",start_time=now,end_time=now,
        diagnostics_snapshot={"keep":"visible", "unknown":Opaque(), "recursive":cycle, ("bad","key"):Opaque()},
        tool_calls=[{"name":"lookup","params":{"float":float("nan"),"unknown":Opaque()}},{"name":"known"}])
    assert await store.save(record)
    stored, _, version = await store.read_export_record("odd")
    assert stored["diagnostics_snapshot"] == {"keep":"visible", "unknown":None,"recursive":{"again":None}}
    assert stored["tool_calls"] == [{"name":"lookup","params":{"float":None,"unknown":None}},{"name":"known"}]
    assert version == 1 and await store.claim_export_batch() == [("odd",1)]

    class Ambiguous:
        def __bool__(self):
            raise ValueError("ambiguous runtime diagnostic")
    second = call_history.CallRecord(call_id="ambiguous",start_time=now,end_time=now,diagnostics_snapshot=Ambiguous())
    assert await store.save(second)
    assert (await store.get_by_call_id("ambiguous")).diagnostics_snapshot == {}


@pytest.mark.asyncio
async def test_original_business_identifier_grammar_and_f1_salvage(store):
    assert validate_call_metadata_key(" CustomerName ") == "CustomerName"
    with pytest.raises(CallMetadataValidationError):
        validate_call_metadata_key("Customer Name")
    now = datetime.now(timezone.utc)
    record = call_history.CallRecord(call_id="names",start_time=now,end_time=now,
        call_metadata={" CustomerName ":"retained", "Customer Name":"dropped", "api_token":"dropped"})
    assert await store.save(record)
    stored = await store.get_by_call_id("names")
    assert stored.call_metadata == {"CustomerName":"retained"}
