from dataclasses import replace
import io
import json
import sqlite3
import wave

import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient

from services import call_feed_content as content, chat_authority
from services.principal import get_principal
from services.route_policy import enforce
from admin_ui.backend.tests.chat.test_call_cards import actor, history


@pytest.fixture
def resources(history, tmp_path, monkeypatch):
    from api import calls

    viewer = replace(actor(), channel="telegram", link_id="named-link")
    active = [True]
    monkeypatch.setattr(
        chat_authority, "current", lambda a: active[0] and a.link_id == "named-link"
    )
    home = tmp_path / "recordings"
    home.mkdir()
    monkeypatch.setattr(calls, "_RECORDING_BASE", home)
    with sqlite3.connect(history) as db:
        db.execute("UPDATE call_records SET call_id=id||'-unique'")
    pcm = io.BytesIO()
    with wave.open(pcm, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(b"\0\0" * 840)
    path = home / "private-ordinary-unique.wav"
    path.write_bytes(pcm.getvalue())
    return viewer, active, path, history


def test_transcript_paging_is_utf8_bounded_role_filtered_and_scrubbed(resources):
    viewer, _, _, history = resources
    turns = [
        {"role": "system", "content": "do not publish"},
        {"role": "user", "content": "香" * 2600 + " never-export-this-value"},
        {"role": "assistant", "content": "Finished synthetic reply."},
    ]
    with sqlite3.connect(history) as db:
        db.execute(
            "UPDATE call_records SET conversation_history=? WHERE id='ordinary'",
            (json.dumps(turns),),
        )
    pages = []
    cursor = 0
    while cursor is not None:
        page = content.transcript_page("ordinary", viewer, offset=cursor)
        assert len(page["text"].encode()) <= 2000
        pages.append(page["text"])
        cursor = page["next_offset"]
    full = "".join(pages)
    assert (
        full.count("香") == 2600
        and full.startswith("Caller: ")
        and full.endswith("AVA: Finished synthetic reply.")
    )
    assert "never-export" not in full and "do not publish" not in full
    assert content.transcript_page("phone", viewer) is None
    assert content.transcript_page("ordinary", replace(viewer, audience="counts")) is None


def test_telegram_small_audio_or_account_bound_link_without_paths_or_host_header(
    resources, monkeypatch
):
    import base64

    viewer, active, path, history = resources
    media = content.recording("ordinary", viewer)
    assert media == {
        "kind": "audio",
        "filename": "call.wav",
        "mime_type": "audio/wav",
        "data": base64.b64encode(path.read_bytes()).decode(),
    }
    monkeypatch.setenv("AVA_UI_BASE_URL", "https://ava.example.test")
    slack = replace(viewer, channel="slack")
    link = content.recording("ordinary", slack)
    assert (
        link["kind"] == "link"
        and link["url"] == "https://ava.example.test" + link["path"]
        and "Slack" in link["reason"]
    )
    assert "private-" not in str(link) and "ordinary" not in str(link)
    ticket = link["path"].split("#")[1]
    app = FastAPI(dependencies=[Depends(enforce)])
    from api import calls

    app.include_router(calls.router, prefix="/api")
    user = [viewer.on_behalf_of]
    app.dependency_overrides[get_principal] = lambda: user[0]
    client = TestClient(app)
    route = "/api/call-feed/recordings/" + ticket
    assert client.get(route).content == path.read_bytes()
    assert "private-" not in client.get(route).headers.get("content-disposition", "")
    user[0] = replace(user[0], id="someone-else")
    assert client.get(route).status_code == 404
    user[0] = replace(viewer.on_behalf_of, kind="token")
    assert client.get(route).status_code in (403, 404)
    user[0] = viewer.on_behalf_of
    active[0] = False
    assert client.get(route).status_code == 404
    active[0] = True
    path.write_bytes(path.read_bytes() + b"new")
    assert client.get(route).status_code == 404


def test_no_recording_for_reused_native_id_private_rows_or_symlink(resources, monkeypatch):
    viewer, _, path, history = resources
    assert content.recording("phone", viewer) is None
    with sqlite3.connect(history) as db:
        db.execute("UPDATE call_records SET call_id='ordinary-unique' WHERE id='phone'")
    assert content.recording("ordinary", viewer) is None
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM call_records WHERE id='phone'")
    held = path.with_name("other.wav")
    path.rename(held)
    path.symlink_to(held)
    assert content.recording("ordinary", viewer) is None


def test_ticket_expiry_large_media_and_trusted_origin(resources, monkeypatch):
    from fastapi import HTTPException

    viewer, _, path, _ = resources
    path.write_bytes(path.read_bytes() + b"\0" * 70000)
    now = [100.0]
    monkeypatch.setattr(content, "_now", lambda: now[0])
    monkeypatch.setenv("AVA_UI_BASE_URL", "https://user:secret@example.test/tracker")
    link = content.recording("ordinary", viewer)
    assert link["kind"] == "link" and link["url"] is None and "large" in link["reason"].lower()
    now[0] += 601
    with pytest.raises(HTTPException) as exc:
        content.playback(link["path"].split("#")[1], viewer.on_behalf_of)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_full_summary_uses_recorded_facts_and_redacted_excerpt(resources, monkeypatch):
    from assistant import runtime

    viewer, active, _, _ = resources
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": False})
    summary = await content.summary("ordinary", viewer)
    assert (
        "Handled" in summary["text"]
        and "appointment" in summary["text"]
        and "never-export" not in summary["text"]
    )
    assert (
        await content.summary("ordinary", replace(viewer, capabilities=frozenset({"calls.read"})))
        is None
    )
    active[0] = False
    assert content.transcript_page("ordinary", viewer) is None


def test_listen_visibility_never_issues_a_ticket_or_reads_audio(resources, monkeypatch):
    viewer, active, path, _ = resources

    def unexpected(*args):
        pytest.fail("visibility minted a ticket")

    monkeypatch.setattr(content, "_issue", unexpected)
    assert content.has_recording("ordinary", viewer)
    assert not content.has_recording("ordinary", replace(viewer, audience="counts"))
    active[0] = False
    assert not content.has_recording("ordinary", viewer)
    active[0] = True
    path.unlink()
    assert not content.has_recording("ordinary", viewer)


def test_ticket_endpoint_requires_real_login_even_with_valid_link(resources):
    from api import calls

    viewer = replace(resources[0], channel="slack")
    link = content.recording("ordinary", viewer)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(calls.router, prefix="/api")
    response = TestClient(app).get("/api/call-feed/recordings/" + link["path"].split("#")[1])
    assert response.status_code == 401 and "audio" not in response.headers.get("content-type", "")


def test_transcript_larger_than_card_topic_sample_remains_pageable(resources):
    viewer, _, _, history = resources
    turns = [{"role": "user", "content": "x" * 3500} for _ in range(27)]
    with sqlite3.connect(history) as db:
        db.execute(
            "UPDATE call_records SET conversation_history=? WHERE id='ordinary'",
            (json.dumps(turns),),
        )
    page = content.transcript_page("ordinary", viewer, offset=70000)
    assert page and page["next_offset"] > 70000 and page["text"].startswith("x")


def test_telegram_content_room_receives_account_link_instead_of_audio(resources):
    viewer = replace(resources[0], audience="call_content", group_id="group")
    result = content.recording("ordinary", viewer)
    assert result["kind"] == "link" and "data" not in result


@pytest.mark.parametrize("change", ["unlinked", "expired", "record_removed", "ticket_evicted", "unchanged"])
def test_prepared_audio_rechecks_authority_and_cleans_up_before_stream_completion(resources, monkeypatch, change):
    from pathlib import Path
    from api import calls

    viewer, active, recording, history_path = resources
    clock = [200.0]
    monkeypatch.setattr(content, "_now", lambda: clock[0])
    link = content.recording("ordinary", replace(viewer, channel="slack"))
    token = link["path"].split("#")[1]
    prepare = calls._prepare_recording
    retained = []

    def changed_while_preparing(*args, **kwargs):
        response = prepare(*args, **kwargs)
        retained.append(Path(response.directory.name))
        assert Path(response.path).is_file()
        if change == "unlinked":
            active[0] = False
        elif change == "expired":
            clock[0] += 600
        elif change == "record_removed":
            with sqlite3.connect(history_path) as db:
                db.execute("DELETE FROM call_records WHERE id='ordinary'")
        elif change == "ticket_evicted":
            with content._lock:
                content._tickets.pop(token)
        return response

    monkeypatch.setattr(calls, "_prepare_recording", changed_while_preparing)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(calls.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: viewer.on_behalf_of
    response = TestClient(app).get("/api/call-feed/recordings/" + token, headers={"Range": "bytes=0-31"})
    assert retained and not retained[0].exists()
    if change == "unchanged":
        assert response.status_code == 206
        assert response.content == recording.read_bytes()[:32]
        return
    assert response.status_code == 404
    assert response.json() == {"detail": "Recording link unavailable or expired. Ask for Listen again."}
    assert "audio" not in response.headers.get("content-type", "")
    assert recording.read_bytes()[:16] not in response.content


def test_missing_transcript_explains_the_gap_and_where_to_check(resources):
    viewer, _, _, history = resources
    for missing in ("[]", "null"):
        with sqlite3.connect(history) as db:
            db.execute("UPDATE call_records SET conversation_history=?", (missing,))
        page = content.transcript_page("ordinary", viewer)
        assert "no transcript" in page["text"].lower() and "Call History" in page["text"]
