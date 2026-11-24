from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from api import changes
from services import pbx_history
from services.config_undo import undo_revision
from services.dialplan import agent_dialplan
from services.principal import Principal
from services.revisions import Actor, RevisionStore

ADMIN = Actor("operator", "user", "fixture-account")
VIEWER = Principal("user","viewer-fixture","reader",frozenset({"config.read"}),False)


@pytest.fixture
def history(tmp_path, monkeypatch):
    state = tmp_path/"private"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    return RevisionStore()


def row(kind, body):
    name = {"ari":"ari_additional_custom.conf","dialplan":"extensions_custom.conf","env":".env"}[kind]
    return {"target":kind, "path":"/fixture/config/"+name, "before_sha256":"2"*64,
            "after_sha256":"4"*64, "masked_preview":body}


def test_pbx_run_records_one_closed_admin_revision_with_dedicated_undo(history):
    import pbx_helper.blocks as blocks
    body = blocks.apply_block(b"", agent_dialplan("desk","ava",context="from-ai-agent-desk").encode()).decode()
    ari = "[ava]\ntype=user\nread_only=no\npassword_format=plain\npassword=********\n"
    files = [row("dialplan",body),row("ari",blocks.apply_block(b"",ari.encode()).decode()),row("env","")]
    revision = pbx_history.record_pbx_setup("a"*32, ADMIN, files)
    detail = changes.change_detail(revision)
    assert detail["target"] == "pbx_setup" and detail["undo_link"] == "/asterisk#pbx-setup"
    assert "from-ai-agent-desk" in str(detail["changes"]) and "read_only=no" in str(detail["changes"])
    assert not undo_revision(revision,ADMIN).ok
    view = changes.read_change_detail(revision,VIEWER)
    assert "/fixture/config" not in str(view) and "read_only" not in str(view) and "undo_link" not in view
    with ThreadPoolExecutor(max_workers=5) as workers:
        retries = list(workers.map(lambda _: pbx_history.record_pbx_setup("a"*32,ADMIN,files),range(10)))
    assert retries == [revision]*10
    with pytest.raises(ValueError):
        pbx_history.record_pbx_setup("a"*32,ADMIN,[row("env","")])
    with pytest.raises(ValueError):
        pbx_history.record_pbx_setup("a"*32,ADMIN,files,undo=True)
    undone = pbx_history.record_pbx_setup("b"*32,ADMIN,[row("ari","")],undo=True)
    assert undone != revision and changes.change_detail(undone)["summary"] != detail["summary"]


@pytest.mark.parametrize("kind,body", [("ari","[ava]\npassword=synthetic-sensitive\n"),
    ("dialplan","; operator pre-image text\n"),("dialplan","unrelated operator material"),
    ("env","API_KEY=synthetic-sensitive"),("ari","type=user\n; synthetic-sensitive")])
def test_private_or_unrecognized_contents_never_reach_the_journal(history, kind, body):
    with pytest.raises(ValueError) as caught:
        pbx_history.record_pbx_setup("a"*32, ADMIN, [row(kind,body)])
    assert body not in str(caught.value)
    assert history.list(target="pbx_setup") == []
    with sqlite3.connect(history.path) as db:
        assert "synthetic-sensitive" not in "\n".join(db.iterdump())


def test_recovery_finds_only_committed_pbx_run(history):
    key = "f"*32
    assert pbx_history.revision_for(key) is None
    revision = pbx_history.record_pbx_setup(key, ADMIN, [row("env","")])
    assert pbx_history.revision_for(key) == revision
    assert pbx_history.revision_for("c"*32) is None
    with pytest.raises(ValueError):
        pbx_history.revision_for("invalid")


def test_recovery_receipt_has_its_own_action_and_contains_only_hashes(history):
    entries = [row("dialplan", "")]
    rev = pbx_history.record_pbx_setup("a"*32, ADMIN, entries, recovered=True)
    assert history.get(rev).summary == "Interrupted Asterisk setup recovered"
    assert pbx_history.record_pbx_setup("a"*32, ADMIN, entries, recovered=True) == rev
    with pytest.raises(ValueError):
        pbx_history.record_pbx_setup("b"*32, ADMIN, entries, recovered=True, undo=True)
    with pytest.raises(ValueError):
        pbx_history.record_pbx_setup("b"*32, ADMIN, [row("dialplan","unexpected text")], recovered=True)


def test_phone_change_history_accepts_fixed_generated_block_only(history):
    from pbx_helper import blocks, extensions
    context = extensions.phone_context("ava-fixture")
    body = context + "[from-internal-custom]\nexten => 094,1,Goto(ava-system-phone,s,1)\n"
    def publish(text):
        preview = blocks.apply_block(b"", text.encode()).decode()
        return pbx_history.record_pbx_setup("f"*32, ADMIN, [row("dialplan", preview)])
    assert publish(body) >= 1
    for wrong in (body.replace(",ava-system-phone)", ",arbitrary)"),
                  body.replace("[ava-system-phone]", "[from-ai-agent-operator]"),
                  body.replace("094,1,Goto", "094,1,Dial")):
        with pytest.raises(ValueError):
            publish(wrong)
