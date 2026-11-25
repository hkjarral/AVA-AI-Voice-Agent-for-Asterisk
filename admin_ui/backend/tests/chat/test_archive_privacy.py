"""Exercise the normal authenticated archives with populated, private chat state."""

import asyncio
import io
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from api import calls, config, support, system
from services import bot_control, chat_channels, chat_links
from src.core.call_history import CallHistoryStore, CallRecord
from test_account_backup import MEMBER, site

from .installations import source


@pytest.fixture
def private_chat(site):
    telegram = "612345678:synthetic_private_archive_telegram"
    license_key = "synthetic-private-archive-license"
    setup = bot_control.configure(
        {"expected": 0, "enabled": True, "telegram_token": telegram, "license_key": license_key},
        actor="fixture",
    )
    common = {
        "op": "connected",
        "api_version": 2,
        "generation": 1,
        "install_id": setup["install_id"],
    }
    bot_control.control({**common, "channel": "telegram", "bot_id": "612345678"})
    slack = dict(
        team_id="TARCHIVE42",
        app_id="AARCHIVE42",
        bot_user_id="UARCHIVE42",
        app_token="xapp-synthetic-archive-private",
        bot_token="xoxb-synthetic-archive-private",
    )
    evolution = dict(
        url="https://private-archive.invalid",
        instance="private_archive_instance",
        mode="WHATSAPP-BAILEYS",
        sending_number="15550002024",
        api_key="synthetic-private-evolution-key",
    )
    chat_channels.configure("slack", dict(expected=0, enabled=True, **slack), actor="fixture")
    chat_channels.configure(
        "whatsapp",
        dict(expected=0, enabled=True, risk_acknowledged=True, **evolution),
        actor="fixture",
    )
    bot_control.control(
        {
            **common,
            "channel": "slack",
            **{k: slack[k] for k in ("team_id", "app_id", "bot_user_id")},
            "proactive": True,
        }
    )
    instance_id = "00000000-0000-4000-a000-000000000042"
    bot_control.control(
        {
            **common,
            "channel": "whatsapp",
            "origin": evolution["url"],
            "instance": evolution["instance"],
            "instance_id": instance_id,
            "mode": evolution["mode"],
            "sending_number": evolution["sending_number"],
            "evidence": "linked_device_open",
        }
    )
    values = [
        telegram,
        license_key,
        setup["install_id"],
        instance_id,
        *slack.values(),
        *(v for k, v in evolution.items() if k != "mode"),
    ]
    for channel, peer in (
        ("telegram", "711223341"),
        ("slack", "UARCHIVEPEER42"),
        ("whatsapp", "15550001043@s.whatsapp.net"),
    ):
        install = source(channel)
        issued = chat_links.issue(site.account.id, channel)["code"]
        assert chat_links.redeem(channel, peer, issued, **install)
        values.extend((peer, install["installation_binding"], issued))
    from services import chat_authority, chat_memory
    person = chat_authority.resolve("telegram", "711223341", **source())
    room = "711223341"
    epoch = chat_memory.snapshot(person, room).epoch
    chat_question = "Synthetic chat memory archive privacy question"
    chat_answer = "Synthetic chat memory archive privacy answer"
    saved_note = "Synthetic explicitly saved private memory archive note"
    assert chat_memory.append(person, room, epoch, chat_question, chat_answer)
    assert chat_memory.save_note(person, "remember " + saved_note, saved_note)
    values.extend((chat_question, chat_answer, saved_note))
    values.append(chat_links.issue(site.account.id, "slack")["code"])
    links = chat_links.list_links(site.account.id)
    assert len(links) == 3
    values.extend(link["id"] for link in links)
    with site.store.transaction() as db:
        hashes = [r["digest"] for r in db.execute("SELECT digest FROM chat_link_codes")]
    assert len(hashes) == 4
    return [v.encode() for v in values] + hashes + [h.hex().encode() for h in hashes]


def assert_archive_private(members, forbidden):
    for name, data in members.items():
        leaf = Path(name).name
        assert leaf != "accounts.db" and not leaf.endswith(("-shm", "-wal", "-journal")), name
        if any(marker in name.encode() or marker in data for marker in forbidden):
            pytest.fail(f"Private chat data in archive member {name!r}", pytrace=False)


def test_chat_private_db_excluded_from_all_download_archives(
    site, private_chat, tmp_path, monkeypatch
):
    from agents_store import AgentsStore

    sentinel = "only-in-separated-env-export"
    Path(config.settings.ENV_PATH).write_text("FIXTURE_VALUE=" + sentinel + "\n")
    Path(config.settings.LOCAL_CONFIG_PATH).write_text("voice: local-fixture\n")
    with AgentsStore() as store:
        store.create(display_name="Sample", provider="local", prompt="A synthetic agent.")
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    now = datetime.now(timezone.utc)
    record = CallRecord(
        call_id="archive-test.42",
        start_time=now,
        end_time=now,
        conversation_history=[{"role": "user", "content": "Hello fixture."}],
        diagnostics_snapshot={"fixture": "call settings"},
        tool_calls=[{"name": "fixture"}],
    )
    assert asyncio.run(history.save(record))
    # Populate the actual notes table through a named call-content session. An exported
    # SQLite file, prose in a support bundle, or an accidental JSON join must be caught.
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "calls.db"))
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: history)
    monkeypatch.setattr(calls, "_agent_name_map", lambda: {})
    site.client.app.include_router(calls.router, prefix="/api")
    note_text = "Synthetic private call note unique to the notes table"
    note_path = f"/api/calls/{record.id}/notes"
    named_session = {"Authorization": "Bearer " + site.login()}
    created = site.client.post(
        note_path, headers=named_session, json={"text": note_text, "follow_up": True}
    )
    assert (
        created.status_code == 200 and created.json()["notes"][0]["text"] == note_text
    )
    private_chat.extend((note_text.encode(), created.json()["notes"][0]["id"].encode()))
    for extension in ("csv", "json"):
        exported = site.client.get(
            f"/api/calls/export/{extension}", params={"outcome": record.outcome}
        )
        assert (
            exported.status_code == 200 and record.call_id.encode() in exported.content
        )
        assert all(value not in exported.content for value in private_chat)
    monkeypatch.setattr(support, "_call_store", lambda: history)
    monkeypatch.setattr(system, "get_basic_system_info", lambda: {"status": "synthetic system"})
    monkeypatch.setattr(
        support,
        "_read_container_logs_sync",
        lambda name, **_: (b"archive-test.42 fixture diagnostic", "synthetic-container", name),
    )
    site.client.app.include_router(support.router, prefix="/api")

    minimal = site.archive(False)
    protected = site.archive(True)
    assert MEMBER not in minimal and ".env" not in minimal
    assert sentinel.encode() in protected[".env"]
    snapshot = json.loads(protected[MEMBER])
    assert (
        snapshot["accounts"][0]["id"] == site.account.id and snapshot["api_tokens"][0]["token_hash"]
    )
    for members in (minimal, protected):
        assert members["operator/agents.db"].startswith(b"SQLite format 3")
        assert_archive_private(members, private_chat)
    for method, path, payload, expected in (
        ("GET", "/api/support-bundle", None, {"agents_redacted.json", "system_info.json"}),
        (
            "POST",
            "/api/support/system-bundle",
            {},
            {"manifest.json", "logs/admin_ui.log", "config/current_config.sanitized.json"},
        ),
        (
            "POST",
            "/api/support/call-bundle",
            {"call_id": record.call_id},
            {
                "manifest.json",
                "call/summary.json",
                "call/effective_settings.json",
                "call/conversation.json",
                "call/tool_executions.json",
            },
        ),
    ):
        response = site.client.request(method, path, json=payload)
        assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        assert expected <= members.keys()
        assert ".env" not in members and MEMBER not in members
        assert_archive_private(members, private_chat)


@pytest.mark.parametrize("mode", ["single", "retention"])
def test_private_call_notes_removed_by_normal_record_erasure(
    site, tmp_path, monkeypatch, mode
):
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    history = CallHistoryStore(str(path))
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=3)
    records = [
        CallRecord(call_id="old", start_time=old, end_time=old),
        CallRecord(call_id="kept", start_time=now, end_time=now),
    ]
    site.client.app.include_router(calls.router, prefix="/api")
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: history)
    named_session = {"Authorization": "Bearer " + site.login()}
    for record in records:
        assert asyncio.run(history.save(record))
        route = f"/api/calls/{record.id}/notes"
        site.client.post(
            route,
            headers=named_session,
            json={"text": "private " + record.call_id, "follow_up": True},
        ).raise_for_status()
    if mode == "single":
        site.client.delete(f"/api/calls/{records[0].id}").raise_for_status()
    else:
        site.client.delete(
            "/api/calls", params={"older_than_days": 1}
        ).raise_for_status()
    assert (
        site.client.get(
            f"/api/calls/{records[0].id}/notes", headers=named_session
        ).status_code
        == 404
    )
    response = site.client.get(
        f"/api/calls/{records[1].id}/notes", headers=named_session
    )
    assert response.json()["notes"][0]["text"] == "private kept"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT record_id FROM call_notes").fetchall() == [
            (records[1].id,)
        ]
