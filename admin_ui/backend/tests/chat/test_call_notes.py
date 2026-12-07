"""Operator notes are scoped to a live ordinary call and the named person's current grants."""

import json
import sqlite3
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.accounts import AccountStore
from services.principal import Principal, get_principal


@pytest.fixture
def notes(tmp_path, monkeypatch):
    import auth
    from api import calls
    from src.core.call_history import CallHistoryStore
    from services.route_policy import enforce
    from fastapi import Depends

    state = tmp_path / "admin"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    assert CallHistoryStore(str(path))._initialized
    with sqlite3.connect(path) as db:
        for key, route in [
            ("one", "provider"),
            ("two", "pipeline"),
            ("internal", "system_phone"),
        ]:
            db.execute(
                "INSERT INTO call_records(id, call_id,start_time,end_time,routing_method) VALUES(?,?,?,?,?)",
                (key, "nonunique-engine-id", "2026-01-01", "2026-01-01", route),
            )
    store = AccountStore()
    people = {}
    for name, role, grants in [
        ("author", "viewer", ["calls.content"]),
        ("other", "viewer", ["calls.content"]),
        ("manager", "admin", []),
        ("reader", "viewer", []),
    ]:
        a = store.create(name, "fictional-sample-password", role, grants)
        people[name] = Principal(
            "user", a.id, a.username, a.capabilities, role == "admin"
        )
    current = [people["author"]]
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(calls.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: current[0]
    with TestClient(app) as client:
        yield client, current, people, path, store


def test_note_lifecycle_with_live_edit_permissions_and_versions(notes):
    client, current, people, _, _ = notes
    path = "/api/calls/one/notes"
    assert client.get(path).json() == {"notes": []}
    made = client.post(
        path, json={"text": "  synthetic follow up  ", "follow_up": True}
    )
    assert made.status_code == 200, made.text
    row = made.json()["notes"][0]
    assert set(row) == {
        "id",
        "author",
        "text",
        "follow_up",
        "done",
        "created_at",
        "updated_at",
        "can_edit",
        "kind", "origin", "due_at", "callback_number", "done_at", "done_by",
        "version",
    }
    assert (
        row["text"] == "synthetic follow up"
        and row["author"] == "author"
        and row["version"] == 1
    )
    note = path + "/" + row["id"]
    assert client.patch(note, json={"expected_version": 1, "done": True}).json()[
        "notes"
    ][0]["done"]
    stale = client.patch(note, json={"expected_version": 1, "text": "stale"})
    assert stale.status_code == 409
    current[0] = people["other"]
    assert client.get(path).json()["notes"][0]["can_edit"] is False
    assert (
        client.patch(
            note, json={"expected_version": 2, "text": "not authorized"}
        ).status_code
        == 403
    )
    current[0] = people["manager"]
    edited = client.patch(
        note, json={"expected_version": 2, "text": "updated", "follow_up": False}
    ).json()["notes"][0]
    assert (
        edited["version"],
        edited["can_edit"],
        edited["follow_up"],
        edited["done"],
    ) == (3, True, False, False)
    assert client.get("/api/calls/two/notes").json() == {"notes": []}
    assert (
        client.patch(
            "/api/calls/two/notes/" + row["id"],
            json={"expected_version": 3, "text": "other"},
        ).status_code
        == 404
    )


@pytest.mark.parametrize("target", ["missing", "internal", "nonunique-engine-id"])
def test_notes_require_live_ordinary_record_pk(notes, target):
    client, _, _, _, _ = notes
    assert client.get(f"/api/calls/{target}/notes").status_code == 404
    assert (
        client.post(f"/api/calls/{target}/notes", json={"text": "example"}).status_code
        == 404
    )


@pytest.mark.parametrize("kind", ["reader", "token", "service", "recovery"])
def test_denied_notes_reads_and_writes(notes, kind):
    client, current, people, _, _ = notes
    current[0] = (
        people["reader"]
        if kind == "reader"
        else replace(
            people["manager"],
            kind="user" if kind == "recovery" else kind,
            id="recovery" if kind == "recovery" else "machine",
        )
    )
    assert client.get("/api/calls/one/notes").status_code == 403
    assert (
        client.post(
            "/api/calls/one/notes", json={"text": "private example"}
        ).status_code
        == 403
    )


def test_invalid_note_content_is_never_reflected(notes):
    client, _, _, _, _ = notes
    for body in (
        {"text": " "},
        {"text": "private-canary" * 220},
        {"text": "private-canary", "follow_up": "true"},
        {"text": "private-canary", "author": "forged"},
        {"text": "private-canary", "done": True},
    ):
        response = client.post("/api/calls/one/notes", json=body)
        assert response.status_code == 422
        assert "private-canary" not in response.text and "forged" not in response.text


def test_retention_and_digest_do_not_disclose_note_text(notes):
    from services import call_notes

    client, _, people, path, _ = notes
    for target in ["one", "one", "two"]:
        client.post(
            "/api/calls/" + target + "/notes",
            json={"text": "private prose canary", "follow_up": True},
        ).raise_for_status()
    digest = call_notes.open_followups(people["author"], limit=1)
    assert digest == {"total": 2, "record_ids": ["two"]} or digest == {
        "total": 2,
        "record_ids": ["one"],
    }
    assert "private prose" not in json.dumps(digest)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM call_records WHERE id='one'")
        assert db.execute("SELECT COUNT(*) FROM call_notes").fetchone()[0] == 1
    assert call_notes.open_followups(people["author"]) == {
        "total": 1,
        "record_ids": ["two"],
    }
    client.patch(
        "/api/calls/two/notes/"
        + client.get("/api/calls/two/notes").json()["notes"][0]["id"],
        json={"expected_version": 1, "done": True},
    ).raise_for_status()
    assert call_notes.open_followups(people["author"]) == {"total": 0, "record_ids": []}


def test_chat_retries_are_bound_to_link_and_revocation_before_write(notes):
    from services import call_notes, chat_links, chat_authority
    from .installations import activate, source

    _, _, people, _, store = notes
    activate(store)
    person = people["author"]
    assert chat_links.redeem(
        "telegram", "3101", chat_links.issue(person.id, "telegram")["code"], **source()
    )
    p = chat_authority.resolve("telegram", "3101", **source())
    one = call_notes.add_chat_note(
        p, "one", "one note", follow_up=True, request_id="delivery-1"
    )
    assert (
        call_notes.add_chat_note(
            p, "one", "one note", follow_up=True, request_id="delivery-1"
        )
        == one
    )
    with pytest.raises(call_notes.Conflict):
        call_notes.add_chat_note(p, "one", "corrected note", follow_up=True, request_id="delivery-1")
    with pytest.raises(call_notes.Conflict):
        call_notes.add_chat_note(p, "one", "one note", kind="call_back", request_id="delivery-1")
    item, = call_notes.list_notes(person, "one")["notes"]
    call_notes.edit_note(person, "one", item["id"], item["version"], {"text": "edited in Call History"})
    assert call_notes.add_chat_note(p, "one", "one note", follow_up=True, request_id="delivery-1") == one
    assert call_notes.list_notes(person, "one")["notes"][0]["text"] == "edited in Call History"
    with pytest.raises(call_notes.Conflict):
        call_notes.add_chat_note(p, "two", "second text", request_id="delivery-1")
    from services import chat_links

    with store.transaction() as db:
        db.execute("DELETE FROM chat_links WHERE id=?", (p.link_id,))
    with pytest.raises(call_notes.Forbidden):
        call_notes.add_chat_note(p, "one", "after unlink", request_id="delivery-2")


def test_signed_chat_action_returns_acknowledgment_only_and_refuses_groups(notes):
    from services import call_notes, chat_authority, chat_links
    from .installations import activate, source

    client, _, people, _, store = notes
    client.post(
        "/api/calls/one/notes", json={"text": "private existing note"}
    ).raise_for_status()
    activate(store)
    person = people["author"]
    assert chat_links.redeem(
        "telegram", "4101", chat_links.issue(person.id, "telegram")["code"], **source()
    )
    actor = chat_authority.resolve("telegram", "4101", **source())
    for _ in range(2):
        response = call_notes.add_chat_note(
            actor, "one", "private new note", kind="call_back", callback_number="+12025550123",
            due_at="2026-11-26T07:00:00Z", request_id="inbound-2"
        )
        assert response == {"saved": True}
    saved = client.get("/api/calls/one/notes").json()["notes"]
    assert len(saved) == 2
    callback, = [note for note in saved if note["kind"] == "call_back"]
    assert callback["origin"] == "operator" and callback["callback_number"] == "+12025550123"
    with pytest.raises(call_notes.Forbidden):
        call_notes.add_chat_note(
            replace(actor, group_id="fixture-room", audience="call_content"),
            "one",
            "group note",
            request_id="inbound-3",
        )
    with pytest.raises(call_notes.Forbidden):
        call_notes.list_notes(actor, "one")


def test_concurrent_edits_compare_versions_and_limit_does_not_discard_existing_notes(
    notes,
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, _, people, path, _ = notes
    from services import call_notes

    note = client.post("/api/calls/one/notes", json={"text": "original"}).json()[
        "notes"
    ][0]
    barrier = Barrier(2)

    def edit(value):
        barrier.wait()
        try:
            call_notes.edit_note(
                people["author"], "one", note["id"], 1, {"text": value}
            )
            return "saved"
        except call_notes.Conflict:
            return "changed"

    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(edit, ["a", "b"])) == ["changed", "saved"]
    with sqlite3.connect(path) as db:
        db.executemany(
            """INSERT INTO call_notes
            (id, record_id, author_id, author_name, text, follow_up, done, created_at,updated_at,version)
            VALUES(?, 'one', ?, 'Author','fixture',0,0,'2026','2026',1)""",
            [(str(i), people["author"].id) for i in range(99)],
        )
    response = client.post("/api/calls/one/notes", json={"text": "past limit"})
    assert response.status_code == 409 and "100 notes" in response.json()["detail"]
    assert len(client.get("/api/calls/one/notes").json()["notes"]) == 100


def test_typed_callbacks_preserve_legacy_flags_and_count_only_open_items(notes):
    from services import call_notes
    client, _, users, _, _ = notes
    url = '/api/calls/one/notes'
    data = {"text":"Private fixture", "kind":"call_back","callback_number":"+12025550110",
            "due_at":"2026-11-26T08:30:00-08:00"}
    row = client.post(url,json=data).json()["notes"][0]
    assert (row["kind"], row["origin"], row["follow_up"], row["callback_number"], row["due_at"]) == (
        "call_back", "operator", True, "+12025550110","2026-11-26T16:30:00+00:00")
    client.post(url,json={"text":"legacy", "follow_up":True}).raise_for_status()
    tally = lambda: call_notes.open_followups(users["author"],include_types=True)
    assert tally()["total"] == 1 and tally()["by_type"] == {"follow_up":1,"call_back":1}
    assert "Private fixture" not in repr(tally()) and "+1202" not in repr(tally())
    endpoint = url + "/" + row["id"]
    def edit(version, **changes):
        result = client.patch(endpoint,json={"expected_version":version,**changes})
        result.raise_for_status()
        return next(r for r in result.json()["notes"] if r["id"] == row["id"])
    assert edit(1,text="Legacy client",follow_up=True)["kind"] == "call_back"
    assert edit(2,done=True)["done"] and tally()["by_type"]["call_back"] == 0
    assert edit(3,done=False)["kind"] == "call_back"
    plain = edit(4,kind="note")
    assert plain["callback_number"] is None and plain["due_at"] is None and not plain["follow_up"]


@pytest.mark.parametrize("changes", [
    {"kind":"call_back", "callback_number":"x-private-number"},
    {"kind":"call_back", "callback_number":"+1\n2055"},
    {"kind":"follow_up", "callback_number":"+12025550110"},
    {"kind":"note", "due_at":"2026-11-26T00:00:00Z"},
    {"kind":"follow_up", "due_at":"2026-11-26T00:00:00"},
    {"kind":"call_back", "due_at":"2026-13-26T05:10:00Z"},
    {"kind":"call_back", "follow_up":False},
    {"kind":"call_back", "origin":"agent"},
])
def test_invalid_or_forged_followup_metadata_is_not_echoed(notes, changes):
    client, *_ = notes
    result=client.post('/api/calls/one/notes',json={"text":"private-canary",**changes})
    assert result.status_code == 422 and "private-canary" not in result.text
    assert "x-private-number" not in result.text and "+12025550110" not in result.text

def test_completion_records_the_actual_operator_and_survives_later_edits(notes):
    from datetime import datetime

    client, current, people, path, _ = notes
    base = "/api/calls/one/notes"
    item = client.post(base, json={"text": "Contact dispatch", "kind": "call_back"}).json()["notes"][0]
    endpoint = f"{base}/{item['id']}"

    def update(version, **changes):
        response = client.patch(endpoint, json={"expected_version": version, **changes})
        response.raise_for_status()
        return response.json()["notes"][0]

    assert item["done_at"] is None and item["done_by"] is None
    current[0] = people["manager"]
    completed = update(1, done=True)
    stamp = completed["done_at"]
    assert completed["done_by"] == "manager" and datetime.fromisoformat(stamp).utcoffset().total_seconds() == 0
    current[0] = people["author"]
    updated = update(2, text="Dispatch confirmed", done=True)
    assert (updated["done_by"], updated["done_at"]) == ("manager", stamp)
    reopened = update(3, done=False)
    assert reopened["done_at"] is None and reopened["done_by"] is None
    assert update(4, done=True)["done_by"] == "author"
    # A supported older writer can reopen without knowing about completion metadata.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_notes SET done=0 WHERE id=?", (item["id"],))
        db.execute("UPDATE call_notes SET done=1 WHERE id=?", (item["id"],))
    legacy = client.get(base).json()["notes"][0]
    assert legacy["done"] and legacy["done_by"] is None and legacy["done_at"] is None
    converted = update(5, kind="note")
    assert not converted["done"] and converted["done_by"] is None and converted["done_at"] is None
