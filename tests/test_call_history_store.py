import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest


def test_call_record_pre_migration_null_collections_keep_declared_types():
    from src.core.call_history import CallRecord

    record = CallRecord.from_dict(
        {
            "call_id": "pre-migration",
            "pipeline_components": None,
            "external_metadata": None,
            "conversation_history": None,
            "tool_calls": None,
        }
    )

    assert record.pipeline_components == {}
    assert record.external_metadata == {}
    assert record.conversation_history == []
    assert record.tool_calls == []
    assert record.diagnostics_snapshot == {}


@pytest.mark.asyncio
async def test_call_diagnostics_snapshot_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "diagnostics.db"))
    now = datetime.now(timezone.utc)
    snapshot = {
        "schema_version": 1,
        "resolved": {
            "provider_name": "google_live",
            "audio_profile": "telephony_ulaw_8k",
            "transport_profile": {"wire_encoding": "ulaw", "wire_sample_rate": 8000},
        },
    }
    assert await store.save(CallRecord(
        call_id="diagnostics-1",
        start_time=now,
        end_time=now + timedelta(seconds=2),
        diagnostics_snapshot=snapshot,
    )) is True

    fetched = await store.get_by_call_id("diagnostics-1")
    assert fetched is not None
    assert fetched.diagnostics_snapshot == snapshot


@pytest.mark.asyncio
async def test_agent_resource_tools_keep_canonical_call_history_names(tmp_path, monkeypatch):
    """Resource assignment changes config, not the existing audit/event schema."""
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "resource_tools.db"))
    now = datetime.now(timezone.utc)
    expected = ["google_calendar", "microsoft_calendar", "leave_voicemail"]
    record = CallRecord(
        call_id="resource-tools",
        start_time=now,
        end_time=now + timedelta(seconds=5),
        tool_calls=[
            {"name": name, "params": {}, "result": "success"}
            for name in expected
        ],
    )
    assert await store.save(record) is True
    fetched = await store.get_by_call_id("resource-tools")
    assert fetched is not None
    assert [entry["name"] for entry in fetched.tool_calls] == expected


@pytest.mark.asyncio
async def test_call_history_list_count_filter_parity(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "call_history.db")

    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=db_path)

    now = datetime.now(timezone.utc)

    r1 = CallRecord(
        call_id="call-1",
        caller_number="1001",
        caller_name="Alice",
        start_time=now,
        end_time=now + timedelta(seconds=10),
        duration_seconds=10.0,
        provider_name="openai_realtime",
        pipeline_name=None,
        pipeline_components={},
        context_name="demo",
        conversation_history=[{"role": "user", "content": "hi"}],
        outcome="completed",
        tool_calls=[],
        avg_turn_latency_ms=100.0,
        max_turn_latency_ms=100.0,
        total_turns=1,
        caller_audio_format="ulaw",
        codec_alignment_ok=True,
        barge_in_count=0,
    )

    r2 = CallRecord(
        call_id="call-2",
        caller_number="1002",
        caller_name="Bob",
        start_time=now + timedelta(minutes=1),
        end_time=now + timedelta(minutes=1, seconds=5),
        duration_seconds=5.0,
        provider_name="deepgram",
        pipeline_name=None,
        pipeline_components={},
        context_name="demo",
        conversation_history=[{"role": "user", "content": "transfer me"}],
        outcome="transferred",
        tool_calls=[{"name": "transfer_call", "params": {"target": "6000"}, "result": "success"}],
        avg_turn_latency_ms=250.0,
        max_turn_latency_ms=250.0,
        total_turns=1,
        caller_audio_format="ulaw",
        codec_alignment_ok=True,
        barge_in_count=0,
    )

    assert await store.save(r1) is True
    assert await store.save(r2) is True

    # Filter parity: has_tool_calls must match for list/count.
    listed = await store.list(has_tool_calls=True, include_details=False)
    counted = await store.count(has_tool_calls=True)
    assert counted == len(listed) == 1
    assert listed[0].call_id == "call-2"
    # include_details=False should not hydrate the heavy fields.
    assert listed[0].conversation_history == []
    assert listed[0].tool_calls == []

    # Caller-name filter parity.
    listed = await store.list(caller_name="Ali", include_details=False)
    counted = await store.count(caller_name="Ali")
    assert counted == len(listed) == 1
    assert listed[0].call_id == "call-1"


@pytest.mark.asyncio
async def test_external_activity_is_bounded_lightweight_and_keeps_mapping_metadata(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "external-activity.db"))
    now = datetime.now(timezone.utc)
    for record in [
        CallRecord(
            call_id="vicidial-current",
            caller_number="13164619284",
            start_time=now,
            end_time=now + timedelta(seconds=12),
            external_platform="VICIDIAL",
            external_metadata={"mapping_id": "mapping-1"},
            conversation_history=[{"role": "user", "content": "sensitive"}],
            tool_calls=[{"name": "test"}],
        ),
        CallRecord(
            call_id="ordinary-call",
            start_time=now,
            end_time=now + timedelta(seconds=1),
        ),
        CallRecord(
            call_id="vicidial-old",
            start_time=now - timedelta(days=31),
            end_time=now - timedelta(days=31) + timedelta(seconds=1),
            external_platform="vicidial",
        ),
    ]:
        assert await store.save(record) is True

    rows = await store.list_external_activity(
        "vicidial", start_date=now - timedelta(days=30), end_date=now + timedelta(seconds=1)
    )

    assert [record.call_id for record in rows] == ["vicidial-current"]
    assert rows[0].external_metadata == {"mapping_id": "mapping-1"}
    assert rows[0].conversation_history == []
    assert rows[0].tool_calls == []

    assert await store.save(
        CallRecord(
            call_id="vicidial-other-mapping",
            start_time=now + timedelta(milliseconds=500),
            end_time=now + timedelta(seconds=1),
            external_platform="vicidial",
            external_metadata={"mapping_id": "mapping-2"},
        )
    ) is True
    capped = await store.list_external_activity(
        "vicidial",
        start_date=now - timedelta(days=30),
        end_date=now + timedelta(seconds=1),
        mapping_id="mapping-1",
        max_rows=1,
    )
    assert [record.call_id for record in capped] == ["vicidial-current"]


@pytest.mark.asyncio
async def test_external_lifecycle_update_merges_late_retry_result(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "external-retry.db"))
    now = datetime.now(timezone.utc)
    assert await store.save(
        CallRecord(
            call_id="vicidial-late-retry",
            start_time=now,
            end_time=now + timedelta(seconds=5),
            external_platform="vicidial",
            external_disposition=None,
            external_metadata={
                "mapping_id": "mapping-1",
                "events": [{"operation": "terminal_queue", "success": True}],
                "finalized": False,
            },
        )
    ) is True

    for _ in range(2):
        assert await store.update_external_lifecycle(
            "vicidial-late-retry",
            retry_action_id="history-retry",
            external_disposition="AIHU",
            external_metadata={
                "events": [{"operation": "hangup", "success": True}],
                "disposition_label": "ai_hangup",
                "finalized": True,
            },
        ) is True

    updated = await store.get_by_call_id("vicidial-late-retry")
    assert updated is not None
    assert updated.external_disposition == "AIHU"
    assert updated.external_metadata["mapping_id"] == "mapping-1"
    assert updated.external_metadata["finalized"] is True
    assert [event["operation"] for event in updated.external_metadata["events"]] == [
        "terminal_queue",
        "hangup",
    ]


@pytest.mark.asyncio
async def test_routing_method_round_trips(tmp_path, monkeypatch):
    """routing_method persists to DB and reads back unchanged."""
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "routing_method.db")

    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=db_path)

    now = datetime.now(timezone.utc)

    record = CallRecord(
        call_id="rm-1",
        caller_number="5550001",
        start_time=now,
        end_time=now + timedelta(seconds=30),
        duration_seconds=30.0,
        routing_method="ai_agent",
    )

    assert await store.save(record) is True

    fetched = await store.get_by_call_id("rm-1")
    assert fetched is not None
    assert fetched.routing_method == "ai_agent"


@pytest.mark.asyncio
async def test_routing_method_defaults_to_none(tmp_path, monkeypatch):
    """A record saved without routing_method reads back as None."""
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "routing_method_none.db")

    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=db_path)

    now = datetime.now(timezone.utc)

    record = CallRecord(
        call_id="rm-2",
        caller_number="5550002",
        start_time=now,
        end_time=now + timedelta(seconds=10),
        duration_seconds=10.0,
        # routing_method intentionally omitted — should default to None
    )

    assert await store.save(record) is True

    fetched = await store.get_by_call_id("rm-2")
    assert fetched is not None
    assert fetched.routing_method is None


@pytest.mark.asyncio
async def test_provider_name_normalized_lowercase_at_write(tmp_path, monkeypatch):
    """LOW-CH3: mixed-case provider_name is stored lowercase and filterable
    regardless of the case used in the query (aligns with /providers/health
    which lowercases its buckets)."""
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "provider_casing.db")

    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=db_path)
    now = datetime.now(timezone.utc)

    record = CallRecord(
        call_id="pc-1",
        caller_number="5550003",
        start_time=now,
        end_time=now + timedelta(seconds=12),
        duration_seconds=12.0,
        provider_name="OpenAI",  # mixed case at write
    )
    assert await store.save(record) is True

    # Stored canonical form is lowercase.
    fetched = await store.get_by_call_id("pc-1")
    assert fetched is not None
    assert fetched.provider_name == "openai"

    # Filter matches regardless of query case (list + count parity).
    for query in ("openai", "OpenAI", "OPENAI"):
        listed = await store.list(provider_name=query, include_details=False)
        counted = await store.count(provider_name=query)
        assert counted == len(listed) == 1, f"query={query!r}"
        assert listed[0].call_id == "pc-1"


@pytest.mark.asyncio
async def test_store_warmup_initializes_off_loop(tmp_path, monkeypatch):
    """LOW-CH1: the engine warm-up (run_in_executor(get_call_history_store))
    fully initializes the store so the first call-path persist never triggers a
    synchronous _init_db() on the event loop. Construction in an executor mirrors
    src/engine.py:_start_background_tasks."""
    import asyncio

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "warmup.db")
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", db_path)

    import src.core.call_history as ch

    # Reset the lazy singleton so the warm-up actually constructs it.
    monkeypatch.setattr(ch, "_call_history_store", None, raising=False)

    loop = asyncio.get_event_loop()
    store = await loop.run_in_executor(None, ch.get_call_history_store)

    # Initialized off-loop: subsequent persist sees a ready store, no sync init.
    assert store._initialized is True
    assert ch.get_call_history_store() is store


async def _seed_outcomes(store, CallRecord):
    now = datetime.now(timezone.utc)
    rows = [
        ("o-1", "completed", 30.0, [{"name": "hangup_call", "params": {}, "result": "success"}]),
        ("o-2", "completed", 60.0, []),
        ("o-3", "transferred", 90.0, [{"name": "blind_transfer", "params": {}, "result": "success"}]),
        ("o-4", "abandoned", 2.0, []),
        ("o-5", None, 4.0, []),
    ]
    for index, (call_id, outcome, duration, tools) in enumerate(rows):
        assert await store.save(CallRecord(
            call_id=call_id,
            caller_number=f"10{index}",
            start_time=now + timedelta(minutes=index),
            end_time=now + timedelta(minutes=index, seconds=duration),
            duration_seconds=duration,
            provider_name="deepgram",
            context_name="demo",
            outcome=outcome,
            tool_calls=tools,
        )) is True


@pytest.mark.asyncio
async def test_call_history_multi_outcome_and_exclusion_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "outcomes.db"))
    await _seed_outcomes(store, CallRecord)

    async def ids(**filters):
        listed = await store.list(include_details=False, **filters)
        assert await store.count(**filters) == len(listed)
        return sorted(r.call_id for r in listed)

    # Single value stays backward compatible.
    assert await ids(outcome="transferred") == ["o-3"]
    # Comma-separated string and list both select several outcomes.
    assert await ids(outcome="completed,transferred") == ["o-1", "o-2", "o-3"]
    assert await ids(outcome=["completed", " abandoned "]) == ["o-1", "o-2", "o-4"]
    # Exclusion hides the listed outcomes but keeps records without an outcome.
    assert await ids(exclude_outcome="abandoned") == ["o-1", "o-2", "o-3", "o-5"]
    assert await ids(exclude_outcome="abandoned,completed") == ["o-3", "o-5"]
    # Empty values are ignored rather than matching nothing.
    assert await ids(outcome=" , ") == ["o-1", "o-2", "o-3", "o-4", "o-5"]
    # Filters combine.
    assert await ids(exclude_outcome="abandoned", min_duration=10, has_tool_calls=False) == ["o-2"]


@pytest.mark.asyncio
async def test_call_history_stats_follow_the_same_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "stats.db"))
    await _seed_outcomes(store, CallRecord)

    unfiltered = await store.get_stats()
    assert unfiltered["total_calls"] == 5
    assert unfiltered["outcomes"]["abandoned"] == 1

    stats = await store.get_stats(exclude_outcome="abandoned", min_duration=10)
    assert stats["total_calls"] == await store.count(exclude_outcome="abandoned", min_duration=10) == 3
    assert stats["outcomes"] == {"completed": 2, "transferred": 1}
    assert stats["avg_duration_seconds"] == 60.0
    assert stats["calls_with_tools"] == 2
    assert stats["top_tools"] == {"hangup_call": 1, "blind_transfer": 1}
    assert {c["number"] for c in stats["top_callers"]} == {"100", "101", "102"}

    only_transfers = await store.get_stats(outcome="transferred")
    assert only_transfers["total_calls"] == 1
    assert only_transfers["providers"] == {"deepgram": 1}


@pytest.mark.asyncio
async def test_operator_stats_exclude_system_phone_but_history_keeps_the_attempt(tmp_path, monkeypatch):
    from src.core.call_history import CallHistoryStore, CallRecord

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(db_path=str(tmp_path / "mixed.db"))
    now = datetime.now(timezone.utc)
    for call_id, route, outcome in [
        ("customer", None, "completed"), ("internal", "system_phone", "failed"),
    ]:
        assert await store.save(CallRecord(call_id=call_id, start_time=now, end_time=now,
                                           routing_method=route, outcome=outcome))
    assert await store.count() == 2
    assert (await store.get_by_call_id("internal")).outcome == "failed"
    for summary in (False, True):
        stats = await store.get_stats(summary_only=summary)
        assert stats["outcomes"] == {"completed": 1}
        assert stats["total_calls"] == 1


@pytest.mark.asyncio
async def test_call_measures_fall_back_to_stored_average_for_pre_8_0_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    store = CallHistoryStore(db_path=str(tmp_path / "measures.db"))
    now = datetime.now(timezone.utc)
    stored = {"legacy": 820.0, "turned": 820.0, "zero": 0.0, "none": None, "nan": float("nan")}
    for call_id, avg in stored.items():
        record = CallRecord(call_id=call_id, start_time=now, end_time=now + timedelta(seconds=5))
        record.avg_turn_latency_ms = avg
        turns = [{"turn_index": n, "total_ms": v, "stack": "s"} for n, v in enumerate([100, 300, 400])]
        assert await store.save(record, turns=turns if call_id == "turned" else None) is True

    rows = {row["call_id"]: row for row in await store.call_measures()}

    assert rows["legacy"]["median_latency_ms"] == 820
    assert rows["turned"]["median_latency_ms"] == 300
    assert rows["zero"]["median_latency_ms"] is None
    assert rows["none"]["median_latency_ms"] is None
    assert rows["nan"]["median_latency_ms"] is None
    assert all("avg_turn_latency_ms" not in row for row in rows.values())


@pytest.mark.asyncio
async def test_transcript_search_matches_spoken_text_only(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord

    db_path = str(tmp_path / "search.db")
    store = CallHistoryStore(db_path=db_path)
    now = datetime.now(timezone.utc)
    spoken = {
        "es": "Quiero cancelar mi suscripción",
        "de": "Die Straße ist GESPERRT",
        "ru": "Мне нужна помощь",
        "hi": "मुझे मदद चाहिए",
        "zh": "我想预约",
        "en": 'He said "yes" to 50% off',
    }
    for call_id, text in spoken.items():
        assert await store.save(CallRecord(
            call_id=call_id,
            start_time=now,
            end_time=now,
            conversation_history=[{"role": "user", "content": text, "timestamp": 1.0}],
        )) is True

    # Rows that are not a well-formed transcript must be skipped, not fail the query.
    broken = [None, "", "not json", '[{"content": "trunc', '{"content": "x"}', "7", '["x", {"content": 7}]']
    # Nesting deeper than the JSON decoder's recursion limit.
    broken.append("[" * 100_000 + "]" * 100_000)
    conn = sqlite3.connect(db_path)
    with conn:
        for index, raw in enumerate(broken):
            conn.execute(
                "INSERT INTO call_records (id, call_id, start_time, end_time, conversation_history)"
                " VALUES (?, ?, ?, ?, ?)",
                (f"broken-{index}", f"broken-{index}", now.isoformat(), now.isoformat(), raw),
            )
        # Bytes that are not valid UTF-8, stored with TEXT type.
        conn.execute(
            "INSERT INTO call_records (id, call_id, start_time, end_time, conversation_history)"
            " VALUES ('bad-bytes', 'bad-bytes', ?, ?, CAST(X'5B22FF225D' AS TEXT))",
            (now.isoformat(), now.isoformat()),
        )
    conn.close()

    async def ids(term):
        listed = await store.list(transcript_search=term, include_details=False)
        assert await store.count(transcript_search=term) == len(listed)
        assert (await store.get_stats(transcript_search=term))["total_calls"] == len(listed)
        return sorted(r.call_id for r in listed)

    assert await ids("suscripción") == ["es"]
    assert await ids("SUSCRIPCIÓN") == ["es"]
    assert await ids("strasse") == ["de"]
    assert await ids("помощь") == ["ru"]
    assert await ids("मदद") == ["hi"]
    assert await ids("预约") == ["zh"]
    assert await ids('said "yes"') == ["en"]
    assert await ids("Cancelar") == ["es"]
    # LIKE wildcards are ordinary characters.
    assert await ids("50%") == ["en"]
    assert await ids("_") == []
    # JSON keys and values that were never spoken do not match.
    for term in ("role", "content", "user", "timestamp"):
        assert await ids(term) == [], term


@pytest.mark.asyncio
async def test_operator_transcript_matches_use_decoded_spoken_text(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore, CallRecord
    store = CallHistoryStore(db_path=str(tmp_path / "operator-search.db"))
    now = datetime.now(timezone.utc)
    assert await store.save(CallRecord(call_id="spoken", start_time=now, end_time=now,
        conversation_history=[{"role": "user", "content": "Die Straße: 50%"}]))
    for term in ("STRASSE", "50%"):
        record = await store.get_by_call_id("spoken")
        rows = await store.call_measures(record_ids=[record.id], search=term)
        assert [(r["call_id"], r["transcript_match"]) for r in rows] == [("spoken", 1)]
    for term in ("role", "content", "user", "_"):
        record = await store.get_by_call_id("spoken")
        rows = await store.call_measures(record_ids=[record.id], search=term)
        assert rows[0]["transcript_match"] == 0
