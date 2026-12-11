import sqlite3

import pytest


@pytest.mark.asyncio
async def test_outbound_store_campaign_import_and_leasing(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "call_history.db")

    from src.core.outbound_store import OutboundStore

    store = OutboundStore(db_path=db_path)

    campaign = await store.create_campaign(
        {
            "name": "Test Campaign",
            "timezone": "UTC",
            "daily_window_start_local": "09:00",
            "daily_window_end_local": "17:00",
            "max_concurrent": 1,
            "min_interval_seconds_between_calls": 0,
            "default_context": "demo",
            "voicemail_drop_mode": "upload",
            "voicemail_drop_media_uri": "sound:ai-generated/test-vm",
        }
    )
    campaign_id = campaign["id"]
    assert campaign["agent_routing_method"] == "ai_agent"

    csv_bytes = (
        "phone_number,custom_vars,context,timezone\n"
        '+15551230001,"{""name"":""Alice""}",demo,UTC\n'
        '+15551230001,"{""name"":""Alice""}",demo,UTC\n'
        '+15551230002,"{""name"":""Bob""}",demo,UTC\n'
    ).encode("utf-8")

    imported = await store.import_leads_csv(campaign_id, csv_bytes, skip_existing=True, max_error_rows=20)
    assert imported["accepted"] == 2
    assert imported["duplicates"] == 1
    assert imported["rejected"] == 0

    leads_page = await store.list_leads(campaign_id, page=1, page_size=50)
    assert leads_page["total"] == 2
    lead_ids = {l["id"] for l in leads_page["leads"]}
    assert len(lead_ids) == 2

    leased = await store.lease_pending_leads(campaign_id, limit=1, lease_seconds=60)
    assert len(leased) == 1
    lead = leased[0]
    assert lead["state"] == "leased"
    assert lead["phone_number"].startswith("+1555")
    assert isinstance(lead.get("custom_vars"), dict)

    marked = await store.mark_lead_dialing(lead["id"])
    assert marked is True

    # Second mark should fail (not leased anymore)
    marked2 = await store.mark_lead_dialing(lead["id"])
    assert marked2 is False

    await store.set_lead_state(lead["id"], state="completed", last_outcome="answered_human")

    # Leasing again should pick the other pending lead.
    leased2 = await store.lease_pending_leads(campaign_id, limit=1, lease_seconds=60)
    assert len(leased2) == 1
    assert leased2[0]["id"] != lead["id"]


@pytest.mark.asyncio
async def test_outbound_store_recovers_active_attempt_lead_context(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    db_path = str(tmp_path / "call_history.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": "Restart Recovery",
            "timezone": "UTC",
            "default_context": "sales",
        }
    )
    imported = await store.import_leads_csv(
        campaign["id"],
        (
            'name,phone_number,agent,custom_vars\n'
            'Alice,+15551230021,sales,"{\"\"task\"\":\"\"confirm\"\"}"\n'
        ).encode("utf-8"),
        known_agents=["sales"],
    )
    assert imported["accepted"] == 1
    lead = (await store.list_leads(campaign["id"]))["leads"][0]
    attempt_id = await store.create_attempt(
        campaign["id"],
        lead["id"],
        context="sales",
        provider="deepgram",
    )

    recovered = await store.get_active_attempt_runtime_context(attempt_id)

    from datetime import datetime
    started = (await store.list_attempts(campaign["id"]))["attempts"][0]["started_at_utc"]
    assert recovered == {
        "attempt_id": attempt_id,
        "campaign_id": campaign["id"],
        "lead_id": lead["id"],
        "context": "sales",
        "provider": "deepgram",
        "channel_id": None,
        "amd_status": None,
        "amd_cause": None,
        "phone_number": "+15551230021",
        "lead_name": "Alice",
        "custom_vars_valid": True,
        "custom_vars": {"task": "confirm"},
        "routing_method": "ai_agent",
        "routing_snapshot_missing": False,
        "action_owner": None,
        "created_at_ts": datetime.fromisoformat(started).timestamp(),
    }

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_leads SET custom_vars_json='not-json' WHERE id=?",
            (lead["id"],),
        )
        conn.commit()
    invalid = await store.get_active_attempt_runtime_context(attempt_id)
    assert invalid is not None
    assert invalid["lead_id"] == lead["id"]
    assert invalid["custom_vars"] == {}
    assert invalid["custom_vars_valid"] is False

    await store.finish_attempt(attempt_id, outcome="error")
    assert await store.get_active_attempt_runtime_context(attempt_id) is None


@pytest.mark.asyncio
async def test_outbound_store_runtime_context_preserves_campaign_vs_lead_routing_method(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    db_path = str(tmp_path / "call_history.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": "Canonical Agent Campaign",
            "timezone": "UTC",
            "default_context": "sales",
            "agent_routing_method": "ai_agent",
        }
    )
    imported = await store.import_leads_csv(
        campaign["id"],
        (
            "name,phone_number,context\n"
            "NoOverride,+15551230031,\n"
            "LegacyOverride,+15551230032,Sales East Team\n"
        ).encode("utf-8"),
        known_agents=["sales"],
        known_contexts=["sales", "Sales East Team"],
    )
    assert imported["accepted"] == 2
    leads = {
        lead["phone_number"]: lead
        for lead in (await store.list_leads(campaign["id"]))["leads"]
    }
    no_override_lead = leads["+15551230031"]
    legacy_override_lead = leads["+15551230032"]

    # Simulate a lead migrated with legacy ai_context default and no context_override:
    # recovery must honor the campaign's ai_agent routing method.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_leads SET context_override=NULL, agent_routing_method='ai_context' WHERE id=?",
            (no_override_lead["id"],),
        )
        conn.commit()

    attempt_campaign = await store.create_attempt(
        campaign["id"], no_override_lead["id"], context="sales"
    )
    attempt_lead = await store.create_attempt(
        campaign["id"], legacy_override_lead["id"], context="Sales East Team"
    )

    recovered_campaign = await store.get_active_attempt_runtime_context(attempt_campaign)
    recovered_lead = await store.get_active_attempt_runtime_context(attempt_lead)

    assert recovered_campaign is not None
    assert recovered_campaign["routing_method"] == "ai_agent"
    assert recovered_lead is not None
    assert recovered_lead["routing_method"] == "ai_context"


@pytest.mark.asyncio
async def test_outbound_store_runtime_context_recovers_captured_attempt_routing_method(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    db_path = str(tmp_path / "call_history.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": "Legacy Selector Campaign",
            "timezone": "UTC",
            "default_context": "Sales East Team",
            "agent_routing_method": "ai_context",
        }
    )
    imported = await store.import_leads_csv(
        campaign["id"],
        (
            "name,phone_number\n"
            "Captured,+15551230041\n"
            "Legacy,+15551230042\n"
        ).encode("utf-8"),
        known_agents=["sales"],
        known_contexts=["sales", "Sales East Team"],
    )
    assert imported["accepted"] == 2
    leads = {
        lead["phone_number"]: lead
        for lead in (await store.list_leads(campaign["id"]))["leads"]
    }
    # Clear per-lead context_override so both leads inherit campaign routing.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_leads SET context_override=NULL WHERE campaign_id=?",
            (campaign["id"],),
        )
        conn.commit()

    captured_attempt = await store.create_attempt(
        campaign["id"],
        leads["+15551230041"]["id"],
        context="Sales East Team",
        routing_method="ai_context",
    )
    legacy_attempt = await store.create_attempt(
        campaign["id"],
        leads["+15551230042"]["id"],
        context="Sales East Team",
    )

    # Simulate a legacy row whose attempt-level routing snapshot is still NULL.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_attempts SET agent_routing_method=NULL WHERE id=?",
            (legacy_attempt,),
        )
        conn.commit()
        captured_stored = conn.execute(
            "SELECT agent_routing_method FROM outbound_attempts WHERE id=?",
            (captured_attempt,),
        ).fetchone()[0]
        legacy_stored = conn.execute(
            "SELECT agent_routing_method FROM outbound_attempts WHERE id=?",
            (legacy_attempt,),
        ).fetchone()[0]
    assert captured_stored == "ai_context"
    assert legacy_stored is None

    updated = await store.update_campaign(
        campaign["id"],
        {"default_context": "sales", "agent_routing_method": "ai_agent"},
    )
    assert updated["agent_routing_method"] == "ai_agent"

    recovered_captured = await store.get_active_attempt_runtime_context(captured_attempt)
    recovered_legacy = await store.get_active_attempt_runtime_context(legacy_attempt)

    assert recovered_captured is not None
    assert recovered_captured["context"] == "Sales East Team"
    assert recovered_captured["routing_method"] == "ai_context"
    assert recovered_captured["routing_snapshot_missing"] is False
    assert recovered_legacy is not None
    assert recovered_legacy["context"] == "Sales East Team"
    assert recovered_legacy["routing_method"] is None
    assert recovered_legacy["routing_snapshot_missing"] is True


@pytest.mark.asyncio
async def test_outbound_store_prefers_agent_csv_header_and_accepts_context_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    store = OutboundStore(db_path=str(tmp_path / "call_history.db"))
    campaign = await store.create_campaign(
        {
            "name": "Agent Routing Campaign",
            "timezone": "UTC",
            "daily_window_start_local": "09:00",
            "daily_window_end_local": "17:00",
            "default_context": "sales",
        }
    )

    preferred = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,agent\n+15551230011,support\n",
        known_agents=["sales", "support"],
    )
    compatible = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,context\n+15551230012,sales\n",
        known_agents=["sales", "support"],
    )
    compatible_display_name = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,context\n+15551230015,Sales East Team\n",
        known_agents=["sales", "support"],
        known_contexts=["sales", "support", "Sales East Team"],
    )
    conflicting = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,agent,context\n+15551230014,support,sales\n",
        known_agents=["sales", "support"],
    )
    unknown = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,agent\n+15551230013,missing-agent\n",
        known_agents=["sales", "support"],
    )

    assert preferred["accepted"] == 1
    assert compatible["accepted"] == 1
    assert compatible_display_name["accepted"] == 1
    assert conflicting["accepted"] == 1
    assert unknown["accepted"] == 1
    assert "Unknown Agent slug" in unknown["warnings"][0]["warning_reason"]

    leads = await store.list_leads(campaign["id"], page=1, page_size=50)
    agents_by_phone = {lead["phone_number"]: lead["context_override"] for lead in leads["leads"]}
    routing_by_phone = {
        lead["phone_number"]: lead["agent_routing_method"] for lead in leads["leads"]
    }
    assert agents_by_phone["+15551230011"] == "support"
    assert agents_by_phone["+15551230012"] == "sales"
    assert agents_by_phone["+15551230015"] == "Sales East Team"
    assert agents_by_phone["+15551230013"] == "sales"
    assert agents_by_phone["+15551230014"] == "support"
    assert routing_by_phone["+15551230011"] == "ai_agent"
    assert routing_by_phone["+15551230012"] == "ai_context"
    assert routing_by_phone["+15551230015"] == "ai_context"
    assert routing_by_phone["+15551230013"] == "ai_agent"
    assert routing_by_phone["+15551230014"] == "ai_agent"


@pytest.mark.asyncio
async def test_empty_agent_set_rejects_unknown_and_campaign_edits_preserve_legacy_routing(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    db_path = str(tmp_path / "call_history.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": "Legacy campaign",
            "timezone": "UTC",
            "default_context": "legacy_sales",
        }
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_campaigns SET agent_routing_method='ai_context' WHERE id=?",
            (campaign["id"],),
        )
        conn.commit()

    imported = await store.import_leads_csv(
        campaign["id"],
        b"phone_number,agent\n+15551230016,missing-agent\n",
        known_agents=[],
        known_contexts=[],
    )
    assert "Unknown Agent slug" in imported["warnings"][0]["warning_reason"]

    unchanged_selector = await store.update_campaign(
        campaign["id"],
        {"name": "Renamed", "default_context": "legacy_sales"},
    )
    assert unchanged_selector["agent_routing_method"] == "ai_context"

    canonical_selector = await store.update_campaign(
        campaign["id"],
        {"default_context": "sales"},
    )
    assert canonical_selector["agent_routing_method"] == "ai_agent"


def test_legacy_agent_selector_rejects_unicode_controls():
    from src.core.outbound_store import _is_safe_legacy_agent_selector

    assert _is_safe_legacy_agent_selector("Ventes – Montréal")
    assert not _is_safe_legacy_agent_selector("Sales\u0085Team")


def test_outbound_schema_migration_marks_existing_selectors_as_ai_context(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    store = OutboundStore(db_path=str(tmp_path / "current.db"))
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE outbound_campaigns (id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE outbound_leads (id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE outbound_attempts (id TEXT PRIMARY KEY)")
        store._ensure_schema_sync(conn)
        conn.execute("INSERT INTO outbound_campaigns (id) VALUES ('legacy-campaign')")
        conn.execute("INSERT INTO outbound_leads (id) VALUES ('legacy-lead')")
        conn.execute("INSERT INTO outbound_attempts (id) VALUES ('legacy-attempt')")

        campaign_method = conn.execute(
            "SELECT agent_routing_method FROM outbound_campaigns"
        ).fetchone()[0]
        lead_method = conn.execute(
            "SELECT agent_routing_method FROM outbound_leads"
        ).fetchone()[0]
        attempt_method = conn.execute(
            "SELECT agent_routing_method FROM outbound_attempts"
        ).fetchone()[0]
    finally:
        conn.close()

    assert campaign_method == "ai_context"
    assert lead_method == "ai_context"
    assert attempt_method is None


@pytest.mark.asyncio
async def test_outbound_schema_migration_backfills_unfinished_attempt_routing_snapshots(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")

    from src.core.outbound_store import OutboundStore

    db_path = str(tmp_path / "legacy_backfill.db")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE outbound_campaigns (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                timezone TEXT NOT NULL DEFAULT 'UTC',
                run_start_at_utc TEXT,
                run_end_at_utc TEXT,
                daily_window_start_local TEXT NOT NULL DEFAULT '09:00',
                daily_window_end_local TEXT NOT NULL DEFAULT '17:00',
                max_concurrent INTEGER NOT NULL DEFAULT 1,
                min_interval_seconds_between_calls INTEGER NOT NULL DEFAULT 5,
                default_context TEXT NOT NULL DEFAULT 'default',
                agent_routing_method TEXT NOT NULL DEFAULT 'ai_agent',
                voicemail_drop_enabled INTEGER NOT NULL DEFAULT 1,
                voicemail_drop_mode TEXT NOT NULL DEFAULT 'upload',
                voicemail_drop_text TEXT,
                voicemail_drop_media_uri TEXT,
                consent_enabled INTEGER NOT NULL DEFAULT 0,
                consent_media_uri TEXT,
                consent_timeout_seconds INTEGER NOT NULL DEFAULT 5,
                amd_options_json TEXT NOT NULL DEFAULT '{}',
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE outbound_leads (
                id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                name TEXT,
                phone_number TEXT NOT NULL,
                lead_timezone TEXT,
                context_override TEXT,
                agent_routing_method TEXT NOT NULL DEFAULT 'ai_agent',
                caller_id_override TEXT,
                custom_vars_json TEXT NOT NULL DEFAULT '{}',
                state TEXT NOT NULL DEFAULT 'pending',
                attempt_count INTEGER NOT NULL DEFAULT 0,
                last_outcome TEXT,
                last_attempt_at_utc TEXT,
                leased_until_utc TEXT,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        # Legacy outbound_attempts without agent_routing_method column.
        conn.execute(
            """
            CREATE TABLE outbound_attempts (
                id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                lead_id TEXT NOT NULL,
                started_at_utc TEXT NOT NULL,
                ended_at_utc TEXT,
                duration_seconds INTEGER,
                ari_channel_id TEXT,
                outcome TEXT,
                amd_status TEXT,
                amd_cause TEXT,
                consent_dtmf TEXT,
                consent_result TEXT,
                context TEXT,
                provider TEXT,
                call_history_call_id TEXT,
                error_message TEXT
            )
            """
        )
        now = "2026-01-01T00:00:00+00:00"
        conn.execute(
            """
            INSERT INTO outbound_campaigns (id, name, default_context, agent_routing_method, created_at_utc, updated_at_utc)
            VALUES
                ('camp-ctx', 'Legacy Context Campaign', 'Sales East Team', 'ai_context', ?, ?),
                ('camp-agent', 'Canonical Agent Campaign', 'sales', 'ai_agent', ?, ?)
            """,
            (now, now, now, now),
        )
        conn.execute(
            """
            INSERT INTO outbound_leads (id, campaign_id, phone_number, context_override, agent_routing_method, created_at_utc, updated_at_utc)
            VALUES
                ('lead-ctx-inherit', 'camp-ctx', '+15550001001', NULL, 'ai_agent', ?, ?),
                ('lead-agent-inherit', 'camp-agent', '+15550001002', '   ', 'ai_context', ?, ?),
                ('lead-agent-override', 'camp-agent', '+15550001003', 'Sales East Team', 'ai_context', ?, ?)
            """,
            (now, now, now, now, now, now),
        )
        conn.execute(
            """
            INSERT INTO outbound_attempts (id, campaign_id, lead_id, started_at_utc, ended_at_utc, context)
            VALUES
                ('att-ctx-active', 'camp-ctx', 'lead-ctx-inherit', ?, NULL, 'Sales East Team'),
                ('att-ctx-ended', 'camp-ctx', 'lead-ctx-inherit', ?, ?, 'Sales East Team'),
                ('att-agent-inherit', 'camp-agent', 'lead-agent-inherit', ?, NULL, 'sales'),
                ('att-agent-override', 'camp-agent', 'lead-agent-override', ?, NULL, 'Sales East Team')
            """,
            (now, now, now, now, now),
        )
        conn.commit()

    store = OutboundStore(db_path=db_path)

    with sqlite3.connect(db_path) as conn:
        rows = dict(
            conn.execute(
                "SELECT id, agent_routing_method FROM outbound_attempts"
            ).fetchall()
        )
    assert rows == {
        "att-ctx-active": "ai_context",
        "att-ctx-ended": None,
        "att-agent-inherit": "ai_agent",
        "att-agent-override": "ai_context",
    }

    # Switching camp-ctx from ai_context -> ai_agent must not rebind the
    # migrated unfinished attempt, even across a subsequent store reopen.
    await store.update_campaign(
        "camp-ctx",
        {"default_context": "sales", "agent_routing_method": "ai_agent"},
    )
    reopened = OutboundStore(db_path=db_path)
    recovered = await reopened.get_active_attempt_runtime_context("att-ctx-active")
    assert recovered is not None
    assert recovered["context"] == "Sales East Team"
    assert recovered["routing_method"] == "ai_context"
    assert recovered["routing_snapshot_missing"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("cleared", ["", "  ", None])
async def test_running_voicemail_edits_preserve_valid_merged_recording(tmp_path, monkeypatch, cleared):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(db_path=str(tmp_path / "history.db"))
    campaign = await store.create_campaign({"name": "Synthetic", "voicemail_drop_enabled": False})
    cid = campaign["id"]
    await store.set_campaign_status(cid, "running")
    with pytest.raises(ValueError, match="Voicemail drop is enabled"):
        await store.update_campaign(cid, {"voicemail_drop_enabled": True})
    assert (await store.get_campaign(cid))["voicemail_drop_enabled"] == 0
    await store.update_campaign(cid, {"voicemail_drop_enabled": True, "voicemail_drop_media_uri": "sound:fixture"})
    # An omitted URI inherits the saved recording; unrelated edits remain possible.
    saved = await store.update_campaign(cid, {"voicemail_drop_enabled": True, "name": "Renamed"})
    assert saved["voicemail_drop_media_uri"] == "sound:fixture"
    with pytest.raises(ValueError, match="Voicemail drop is enabled"):
        await store.update_campaign(cid, {"voicemail_drop_media_uri": cleared})
    assert (await store.get_campaign(cid))["voicemail_drop_media_uri"] == "sound:fixture"
    saved = await store.update_campaign(cid, {"voicemail_drop_enabled": False, "voicemail_drop_media_uri": cleared})
    assert saved["voicemail_drop_enabled"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["draft", "paused"])
async def test_incomplete_voicemail_setup_remains_editable_but_cannot_start(tmp_path, monkeypatch, status):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(db_path=str(tmp_path / "history.db"))
    campaign = await store.create_campaign({"name": "Setup", "voicemail_drop_enabled": False})
    cid = campaign["id"]
    await store.set_campaign_status(cid, status)
    await store.update_campaign(cid, {"voicemail_drop_enabled": True, "voicemail_drop_media_uri": ""})
    await store.update_campaign(cid, {"name": "Finish recording later"})
    with pytest.raises(ValueError, match="Voicemail drop is enabled"):
        await store.set_campaign_status(cid, "running")
    assert (await store.get_campaign(cid))["status"] == status
    await store.update_campaign(cid, {"voicemail_drop_media_uri": "sound:fixture"})
    assert (await store.set_campaign_status(cid, "running"))["status"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", ["enable", "clear"])
async def test_start_and_patch_serialize_voicemail_invariant_across_store_instances(tmp_path, monkeypatch, edit):
    import asyncio
    import threading
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "history.db")
    starter, editor = OutboundStore(db_path=path), OutboundStore(db_path=path)
    campaign = await starter.create_campaign({
        "name": "Race", "voicemail_drop_enabled": edit == "clear",
        "voicemail_drop_media_uri": "sound:fixture" if edit == "clear" else "",
    })
    start_at_write, edit_at_transaction, release_start, timed_out = (threading.Event() for _ in range(4))
    original_start_connection, original_edit_connection = starter._get_connection, editor._get_connection

    def start_connection():
        conn = original_start_connection()
        def trace(sql):
            if sql.startswith("UPDATE outbound_campaigns SET status"):
                start_at_write.set()
                if not release_start.wait(5):
                    timed_out.set()
        conn.set_trace_callback(trace)
        return conn

    def edit_connection():
        conn = original_edit_connection()
        conn.set_trace_callback(lambda sql: edit_at_transaction.set() if sql.startswith("BEGIN") else None)
        return conn

    monkeypatch.setattr(starter, "_get_connection", start_connection)
    monkeypatch.setattr(editor, "_get_connection", edit_connection)
    start = asyncio.create_task(starter.set_campaign_status(campaign["id"], "running"))
    change = None
    try:
        assert await asyncio.to_thread(start_at_write.wait, 5)
        payload = {"voicemail_drop_enabled": True} if edit == "enable" else {"voicemail_drop_media_uri": ""}
        change = asyncio.create_task(editor.update_campaign(campaign["id"], payload))
        assert await asyncio.to_thread(edit_at_transaction.wait, 5)
    finally:
        release_start.set()
        results = await asyncio.gather(start, *([change] if change else []), return_exceptions=True)
    assert not timed_out.is_set()
    assert results[0]["status"] == "running"
    assert isinstance(results[1], ValueError)
    saved = await starter.get_campaign(campaign["id"])
    assert saved["voicemail_drop_enabled"] == int(edit == "clear")
    assert saved["voicemail_drop_media_uri"] == ("sound:fixture" if edit == "clear" else None)


async def _synthetic_dialed_attempt(store):
    campaign = await store.create_campaign({"name": "Synthetic recovery", "voicemail_drop_enabled": False})
    await store.import_leads_csv(campaign["id"], b"phone_number\n1001\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt = await store.create_attempt(campaign["id"], lead["id"])
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt)
    await store.set_lead_state(lead["id"], state="amd_pending")
    return campaign, lead["id"], attempt


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["retry", "restart"])
@pytest.mark.parametrize("replacement", ["none", "recycled", "leased", "dialing", "new_attempt", "canceled", "failed"])
async def test_terminal_completion_never_overwrites_replacement_lead_generation(tmp_path, monkeypatch, path, replacement):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "history.db")
    store = OutboundStore(db_path=db_path)
    campaign, lead_id, attempt = await _synthetic_dialed_attempt(store)
    await store.finish_attempt(attempt, outcome="machine_detected", only_if_unfinished=True)
    if replacement in ("recycled", "leased", "dialing", "new_attempt"):
        await store.recycle_lead(lead_id)
        if replacement != "recycled":
            await store.lease_pending_leads(campaign["id"], limit=1)
        if replacement == "dialing":
            assert await store.mark_lead_dialing(lead_id)
        if replacement == "new_attempt":
            newer = await store.create_attempt(campaign["id"], lead_id)
            assert await store.mark_lead_dialing(lead_id, attempt_id=newer)
            await store.set_lead_state(lead_id, state="amd_pending")
    elif replacement in ("canceled", "failed"):
        await store.set_lead_state(lead_id, state=replacement, last_outcome="operator decision")
    before = (await store.list_leads(campaign["id"]))["leads"][0]
    # A fresh owner represents restart; no recovery depends on surviving RAM.
    recovered = OutboundStore(db_path=db_path)
    if path == "restart":
        await recovered.cleanup_stale_attempts_and_leads()
    else:
        await recovered.set_lead_state(lead_id, state="completed", last_outcome="machine_detected", only_if_active=True, expected_attempt_id=attempt)
    after = (await recovered.list_leads(campaign["id"]))["leads"][0]
    if replacement == "none":
        assert after["state"] == "completed"
        assert after["last_outcome"] == "machine_detected"
    else:
        assert after["state"] == before["state"]
        assert after["last_outcome"] == before["last_outcome"]
        assert after["leased_until_utc"] == before["leased_until_utc"]
        assert after["last_attempt_at_utc"] == before["last_attempt_at_utc"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["voicemail_dropped", "machine_detected", "error"])
async def test_restart_repairs_partial_lead_write_from_latest_durable_terminal_result(tmp_path, monkeypatch, outcome):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "history.db")
    store = OutboundStore(db_path=path)
    campaign, lead, attempt = await _synthetic_dialed_attempt(store)
    await store.finish_attempt(attempt, outcome=outcome, amd_status="MACHINE", only_if_unfinished=True)
    terminal = (await store.list_attempts(campaign["id"]))["attempts"][0]
    # Replaying a possibly committed write must not change its terminal result/time.
    await store.finish_attempt(attempt, outcome="error", only_if_unfinished=True)
    assert (await store.list_attempts(campaign["id"]))["attempts"][0] == terminal
    fresh = OutboundStore(db_path=path)
    result = await fresh.cleanup_stale_attempts_and_leads()
    assert result["leads_repaired"] == 1
    saved = (await fresh.list_leads(campaign["id"]))["leads"][0]
    assert saved["state"] == ("failed" if outcome == "error" else "completed")
    assert saved["last_outcome"] == outcome
    assert (await fresh.list_attempts(campaign["id"]))["attempts"][0] == terminal
    assert (await fresh.cleanup_stale_attempts_and_leads())["leads_repaired"] == 0


@pytest.mark.asyncio
async def test_durable_stale_recovery_excludes_live_owned_attempts_and_newer_leases(tmp_path, monkeypatch):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "history.db")
    store = OutboundStore(db_path=path)
    campaign, lead, attempt = await _synthetic_dialed_attempt(store)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE outbound_attempts SET started_at_utc='2000-01-01T00:00:00+00:00' WHERE id=?", (attempt,))
        conn.execute("UPDATE outbound_leads SET last_attempt_at_utc='2000-01-01T00:00:00+00:00' WHERE id=?", (lead,))
    assert (await store.cleanup_stale_attempts_and_leads(exclude_attempt_ids=[attempt]))["attempts_closed"] == 0
    assert (await store.list_attempts(campaign["id"]))["attempts"][0]["ended_at_utc"] is None
    await store.recycle_lead(lead)
    await store.lease_pending_leads(campaign["id"], limit=1)
    await store.cleanup_stale_attempts_and_leads()
    assert (await store.list_attempts(campaign["id"]))["attempts"][0]["outcome"] == "error"
    assert (await store.list_leads(campaign["id"]))["leads"][0]["state"] == "leased"


@pytest.mark.asyncio
async def test_completion_lead_guard_respects_an_already_different_terminal_result(tmp_path, monkeypatch):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(db_path=str(tmp_path / "history.db"))
    campaign, lead, attempt = await _synthetic_dialed_attempt(store)
    await store.finish_attempt(attempt, outcome="error", only_if_unfinished=True)
    await store.set_lead_state(lead, state="completed", last_outcome="machine_detected", only_if_active=True, expected_attempt_id=attempt)
    assert (await store.list_leads(campaign["id"]))["leads"][0]["state"] == "amd_pending"
    await store.cleanup_stale_attempts_and_leads()
    saved = (await store.list_leads(campaign["id"]))["leads"][0]
    assert saved["state"] == "failed"
    assert saved["last_outcome"] == "error"


@pytest.mark.asyncio
async def test_snapshot_migration_failure_rolls_back_column_and_retries(tmp_path, monkeypatch):
    from src.core.outbound_store import OutboundStore

    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "interrupted_snapshot.db")
    with sqlite3.connect(db_path) as conn:
        # The pre-snapshot schema and legacy INSERT contract, with no mutation
        # of an existing selector or attempt snapshot.
        for statement in OutboundStore._CREATE_TABLES_SQL:
            conn.execute(statement.replace("            agent_routing_method TEXT,\n", ""))
        now = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO outbound_campaigns (id,name,created_at_utc,updated_at_utc) VALUES ('campaign','Fixture',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO outbound_leads (id,campaign_id,phone_number,context_override,created_at_utc,updated_at_utc) "
            "VALUES ('lead','campaign','+15550101001','default',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO outbound_attempts (id,campaign_id,lead_id,started_at_utc,context) "
            "VALUES ('attempt','campaign','lead',?,'default')",
            (now,),
        )

    class FailedBackfillStore(OutboundStore):
        def _get_connection(self):
            conn = super()._get_connection()

            def authorizer(action, table, column, *_):
                if action == sqlite3.SQLITE_UPDATE and table == "outbound_attempts" and column == "agent_routing_method":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            conn.set_authorizer(authorizer)
            return conn

    FailedBackfillStore(db_path=db_path)
    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(outbound_attempts)")}
    assert "agent_routing_method" not in columns

    reopened = OutboundStore(db_path=db_path)
    recovered = await reopened.get_active_attempt_runtime_context("attempt")
    assert recovered["routing_method"] == "ai_agent"
    assert recovered["routing_snapshot_missing"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("release_before_retry", [False, True])
async def test_required_snapshot_migration_retries_lock_or_disables_leasing(tmp_path, monkeypatch, release_before_retry):
    import src.core.outbound_store as module
    from src.core.outbound_store import OutboundStore
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(module, "_SCHEMA_INIT_ATTEMPTS", 3, raising=False)
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 20, raising=False)
    monkeypatch.setattr(module, "_SCHEMA_INIT_RETRY_DELAY_SECONDS", 0, raising=False)
    path = str(tmp_path / "old_writer.db")
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for statement in OutboundStore._CREATE_TABLES_SQL:
            conn.execute(statement.replace("            agent_routing_method TEXT,\n", ""))
        # Existing private job tables must already match the current main writer.
        from src.core.oneshot_jobs import create_tables
        create_tables(conn)
        now = "2026-01-01T00:00:00+00:00"
        conn.execute("INSERT INTO outbound_campaigns (id,name,created_at_utc,updated_at_utc) VALUES ('camp','Fixture',?,?)", (now,now))
        conn.execute("INSERT INTO outbound_leads (id,campaign_id,phone_number,context_override,created_at_utc,updated_at_utc) VALUES ('lead','camp','+15550101001','default',?,?)", (now,now))
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    attempts = []
    class LockedStore(OutboundStore):
        def _get_connection(self):
            attempts.append(True)
            if release_before_retry and len(attempts) == 2:
                writer.rollback()
            conn = super()._get_connection()
            conn.execute("PRAGMA busy_timeout=20")
            return conn
    try:
        store = LockedStore(db_path=path)
    finally:
        writer.rollback()
        writer.close()
    with sqlite3.connect(path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(outbound_attempts)")}
    assert ("agent_routing_method" in columns) is release_before_retry
    assert len(attempts) == (2 if release_before_retry else module._SCHEMA_INIT_ATTEMPTS)
    assert store._enabled is release_before_retry
    assert store._initialized is release_before_retry
    leased = await store.lease_pending_leads("camp", limit=1)
    if release_before_retry:
        assert len(leased) == 1
        assert await store.create_attempt("camp", "lead", context="default")
    else:
        assert leased == []
        with pytest.raises(RuntimeError, match="disabled"):
            await store.create_attempt("camp", "lead", context="default")
        # A subsequent successful initialization can recover after the writer exits.
        monkeypatch.setattr(module, "_outbound_store", store)
        recovered = module.get_outbound_store()
        assert recovered is store
        assert recovered._initialized and recovered._enabled
        assert len(await recovered.lease_pending_leads("camp", limit=1)) == 1
        assert await recovered.create_attempt("camp", "lead", context="default")


def test_configured_disabled_store_is_not_enabled_by_cached_retry(tmp_path, monkeypatch):
    import src.core.outbound_store as module
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    path = tmp_path / "disabled.db"
    store = module.OutboundStore(db_path=str(path))
    monkeypatch.setattr(module, "_outbound_store", store)
    assert module.get_outbound_store() is store
    assert not store._enabled and not store._initialized
    assert not path.exists()


@pytest.mark.asyncio
async def test_older_initialization_failure_cannot_disable_newer_cached_success(tmp_path, monkeypatch):
    import threading
    from unittest.mock import patch
    import src.core.outbound_store as module
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(module, "_SCHEMA_INIT_ATTEMPTS", 1)
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 5)
    monkeypatch.setattr(module, "_SCHEMA_INIT_RETRY_DELAY_SECONDS", 0)
    path = str(tmp_path / "concurrent_recovery.db")
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for statement in module.OutboundStore._CREATE_TABLES_SQL:
            conn.execute(statement.replace("            agent_routing_method TEXT,\n", ""))
        from src.core.oneshot_jobs import create_tables
        create_tables(conn)
        now = "2026-01-01T00:00:00+00:00"
        conn.execute("INSERT INTO outbound_campaigns (id,name,created_at_utc,updated_at_utc) VALUES ('camp','Fixture',?,?)", (now,now))
        conn.execute("INSERT INTO outbound_leads (id,campaign_id,phone_number,context_override,created_at_utc,updated_at_utc) VALUES ('lead','camp','+15550101001','default',?,?)", (now,now))
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    store = module.OutboundStore(db_path=path)
    assert not store._initialized and not store._enabled
    monkeypatch.setattr(module, "_outbound_store", store)
    old_failed = threading.Event()
    finish_old_failure = threading.Event()
    returned, errors = [], []

    def paused_failure(*args, **kwargs):
        if threading.current_thread().name == "older-failed-initializer":
            old_failed.set()
            assert finish_old_failure.wait(2), "new initialization did not complete"

    def old_retry():
        try:
            returned.append(module.get_outbound_store())
        except BaseException as exc:
            errors.append(exc)

    with patch.object(module.logger, "error", side_effect=paused_failure):
        older = threading.Thread(target=old_retry, name="older-failed-initializer")
        older.start()
        try:
            assert old_failed.wait(2), "old failure did not reach publication boundary"
            writer.rollback()
            writer.close()
            recovered = module.get_outbound_store()
            assert recovered is store
            assert store._initialized and store._enabled
        finally:
            finish_old_failure.set()
            older.join(2)
            writer.close()
        assert not older.is_alive() and not errors
    assert returned == [store]
    assert module.get_outbound_store() is store
    assert store._initialized and store._enabled
    assert len(await store.lease_pending_leads("camp", limit=1)) == 1
    assert await store.create_attempt("camp", "lead", context="default")


@pytest.mark.asyncio
async def test_active_runtime_context_retains_recorded_amd_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.outbound_store import OutboundStore

    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign = await store.create_campaign({
        "name": "Synthetic AMD recovery", "consent_enabled": False,
        "voicemail_drop_enabled": False,
    })
    assert (await store.import_leads_csv(campaign["id"], b"phone_number\n97801\n"))["accepted"] == 1
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt = await store.create_attempt(campaign["id"], lead["id"])
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt)
    initial = await store.get_active_attempt_runtime_context(attempt)
    assert initial["amd_status"] is None and initial["amd_cause"] is None
    await store.set_attempt_gate_result(attempt, amd_status="MACHINE", amd_cause="LONGGREETING")

    selects = []
    original_connection = store._get_connection
    def traced_connection():
        conn = original_connection()
        conn.set_trace_callback(lambda sql: selects.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
        return conn
    monkeypatch.setattr(store, "_get_connection", traced_connection)
    recovered = await store.get_active_attempt_runtime_context(attempt)
    assert (recovered["amd_status"], recovered["amd_cause"]) == ("MACHINE", "LONGGREETING")
    assert len(selects) == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_action_owner_scan_uses_partial_id_index(tmp_path, monkeypatch, legacy):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.outbound_store import OutboundStore
    path = str(tmp_path / "claims.db")
    if legacy:
        with sqlite3.connect(path) as conn:
            for statement in OutboundStore._CREATE_TABLES_SQL:
                conn.execute(statement.replace("            action_owner TEXT,\n", ""))
    store = OutboundStore(path)
    assert store._initialized and store._enabled
    conn = store._get_connection()
    try:
        for cursor in ("", "middle"):
            plan = conn.execute(
                "EXPLAIN QUERY PLAN SELECT id AS attempt_id, ari_channel_id AS channel_id, action_owner "
                "FROM outbound_attempts WHERE action_owner IS NOT NULL AND id>? ORDER BY id ASC LIMIT ?",
                (cursor, 8),
            ).fetchall()
            assert any("idx_outbound_attempts_action_owner_id" in str(row[3]) for row in plan)
    finally:
        conn.close()


def test_action_owner_index_failure_remains_unready_and_cached_retry_recovers(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    import src.core.outbound_store as module
    original = module.OutboundStore._get_connection
    denied = [True]
    def connection(self):
        conn = original(self)
        conn.set_authorizer(lambda action, name, *rest: sqlite3.SQLITE_DENY
                            if denied[0] and action == sqlite3.SQLITE_CREATE_INDEX
                            and name == "idx_outbound_attempts_action_owner_id" else sqlite3.SQLITE_OK)
        return conn
    monkeypatch.setattr(module.OutboundStore, "_get_connection", connection)
    store = module.OutboundStore(str(tmp_path / "index-retry.db"))
    assert store._configured_enabled and not store._initialized and not store._enabled
    monkeypatch.setattr(module, "_outbound_store", store)
    denied[0] = False
    assert module.get_outbound_store() is store
    assert store._initialized and store._enabled
