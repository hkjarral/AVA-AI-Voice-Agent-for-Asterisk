from pathlib import Path

import pytest

import settings
from services import config_writers as writers
from services.config_actor import Actor
from services.revisions import RevisionStore


ALICE = Actor("fixture-a","user")
BOB = Actor("fixture-b","user")


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    for name,file in (("LOCAL_CONFIG_PATH","local.yaml"),("CONFIG_PATH","base.yaml"),("ENV_PATH",".env")):
        monkeypatch.setattr(settings,name,str(tmp_path/file))
    path = Path(settings.LOCAL_CONFIG_PATH)
    path.write_text("voice: first\ngreeting: hello\n")
    return path


def test_field_undo_and_redo_preserve_unrelated_edits(local):
    rev = writers.write_yaml("voice: second\ngreeting: hello\n", actor=ALICE, summary="Voice")
    writers.write_yaml("voice: second\ngreeting: bye\n", actor=BOB, summary="Greeting")
    result = writers.undo(rev,actor=ALICE)
    assert result.ok and RevisionStore().get(result.new_rev).undo_of == rev
    assert local.read_text() == "voice: first\ngreeting: bye\n"
    assert writers.undo(result.new_rev,actor=ALICE).ok
    assert "voice: second" in local.read_text()


def test_external_conflict_is_attributed_and_does_not_write(local):
    rev = writers.write_yaml("voice: second\ngreeting: hello\n", actor=ALICE, summary="Voice")
    local.write_text("voice: third\ngreeting: new\n")
    result = writers.undo(rev,actor=ALICE)
    assert not result.ok
    conflict, = result.conflicts
    assert (conflict["path"], conflict["expected"], conflict["current"], conflict["actor_id"]) == (
        "voice", "second", "third", "external")
    assert "voice: third" in local.read_text()


def test_secret_or_external_or_noncommitted_revision_refuses_undo(local):
    rev = writers.write_yaml("api_key: fixture-private\n", actor=ALICE, summary="Credential")
    assert "secret" in writers.undo(rev,actor=ALICE).reason.lower()
    local.write_text("voice: manual\n")
    rev = writers.detect_external("yaml")
    assert not writers.undo(rev,actor=BOB).ok
    store=RevisionStore()
    rev=store.begin(target="yaml", actor=ALICE, summary="Pending", changes=[], inverse=[],
                    base_hash="old", new_hash="new", has_secret_change=False)
    assert not writers.undo(rev,actor=ALICE).ok
    store.fail(rev,"failed")
    assert not writers.undo(rev,actor=ALICE).ok


def test_environment_undo_keeps_other_keys_and_comments(local):
    env = Path(settings.ENV_PATH)
    env.write_text("# existing\nFEATURE=old\n")
    rev = writers.write_env({"FEATURE": "new"}, actor=ALICE, summary="Feature")
    writers.write_env({"OTHER": "second"}, actor=BOB, summary="Other")
    result = writers.undo(rev,actor=ALICE)
    assert result.ok and RevisionStore().get(result.new_rev).undo_of == rev
    assert env.read_text() == "# existing\nFEATURE=old\nOTHER=second\n"


def test_group_with_one_failed_member_refuses_partial_undo(local):
    store = RevisionStore()
    fields = dict(actor=ALICE, summary="Change", changes=[{"path":"greeting","before":"a","after":"b"}],
                  inverse=[{"path":"greeting","before":"b","after":"a"}], base_hash="a",new_hash="b",
                  has_secret_change=False, apply_plan={"group_id":"test-group"})
    rev=store.begin(target="agent:a",**fields)
    store.commit(rev)
    other=store.begin(target="agent:b",**fields)
    store.fail(other,"write failed")
    assert not writers.undo(rev,actor=BOB).ok
    assert len(store.list()) == 2


def test_two_operators_undo_only_their_changed_agent_field(local):
    from services.agent_writes import agent_snapshot

    writers.write_agent("create", "fixture", {"display_name": "Fixture", "provider": "local",
                                               "prompt": "Hello", "voice": "original"},
                        actor=ALICE, summary="Created agent")
    _, greeting = writers.write_agent("update", "fixture", {"greeting":"First"},
                                      actor=ALICE, summary="Greeting changed")
    _, voice = writers.write_agent("update", "fixture", {"voice":"Second"},
                                   actor=BOB, summary="Voice changed")
    result = writers.undo(greeting, actor=ALICE)
    assert result.ok
    row = agent_snapshot("fixture")
    assert row["greeting"] is None and row["voice"] == "Second"
    assert RevisionStore().get(voice).actor_id == BOB.id
    _, replacement = writers.write_agent("update", "fixture", {"voice":"Third"},
                                         actor=ALICE, summary="Voice changed")
    result = writers.undo(voice, actor=BOB)
    conflict, = result.conflicts
    assert not result.ok and (conflict["path"], conflict["actor_id"], conflict["rev"]) == ("voice", ALICE.id, replacement)
    assert agent_snapshot("fixture")["voice"] == "Third"
