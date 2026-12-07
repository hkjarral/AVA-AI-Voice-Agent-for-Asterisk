"""Regression checks for inert changes, immutable reviewer IDs and existing Agent text."""

from uuid import uuid4

import pytest

from assistant import proposals
from services.principal import Principal
from services.revisions import Actor, RevisionStore

REQUESTER = Principal("user", "owner-id", "Owner", frozenset({"config.approve"}), True)
EDITOR = Principal("user", "editor-id", "Editor", frozenset({"config.approve"}), True)


@pytest.fixture(autouse=True)
def site(tmp_path, monkeypatch):
    import settings

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    for setting, file, text in (
        ("ENV_PATH", ".env", ""),
        ("CONFIG_PATH", "base.yaml", "providers: {}\n"),
        ("LOCAL_CONFIG_PATH", "local.yaml", "{}\n"),
    ):
        path = tmp_path / file
        path.write_text(text)
        monkeypatch.setattr(settings, setting, str(path))


def change(path="prompt", before="Previous directions.", after="Welcome visitors."):
    return {"path": path, "before": before, "after": after}


def draft(changes, *, summary="Update desk text", reason="Operator request."):
    return proposals.create(
        "agent_update",
        "agent:desk",
        changes,
        {item["path"]: reason for item in changes},
        summary,
        requested_by=REQUESTER,
        requested_via="web",
    )


@pytest.mark.parametrize("before", [None, "", "same", {"missing": True}])
def test_noop_field_refused_on_create_or_revision(before):
    inert = change("voice", before, before)
    with pytest.raises(ValueError, match="no_changes"):
        draft([change(), inert])
    item = draft([change()])
    with pytest.raises(ValueError, match="no_changes"):
        proposals.revise(
            item["id"], [inert], {"voice": "Use the same voice."}, by=EDITOR
        )
    assert proposals.get(item["id"]) == item


def test_hash_excludes_summary_and_reasons_but_revising_a_reason_invalidates_the_previous_version():
    item = draft([change()])
    second = draft(
        [change()], summary="A different summary", reason="A different reason."
    )
    assert second["content_hash"] == item["content_hash"]
    revised = proposals.revise(
        item["id"],
        [change()],
        {"prompt": "New reason."},
        by=EDITOR,
        expected_version=item["version"],
        expected_content_hash=item["content_hash"],
    )
    assert (
        revised["content_hash"] == item["content_hash"]
        and revised["version"] == item["version"] + 1
    )
    assert proposals.get(item["id"])["revised_by"] == EDITOR.id
    assert revised["requested_by"] == REQUESTER.id and item["revised_by"] is None
    with pytest.raises(ValueError, match="stale_proof"):
        proposals.revise(
            item["id"],
            [change()],
            {"prompt": "Another reason."},
            by=REQUESTER,
            expected_version=item["version"],
            expected_content_hash=item["content_hash"],
        )
    assert proposals.get(item["id"])["revised_by"] == EDITOR.id


def test_existing_proposals_migrate_without_inventing_an_editor():
    item = draft([change()])
    with RevisionStore()._connect() as db:
        cols = {r["name"] for r in db.execute("PRAGMA table_info(proposals)")}
        if "revised_by" in cols:
            db.execute("ALTER TABLE proposals DROP COLUMN revised_by")
    assert proposals.get(item["id"])["revised_by"] is None
    revised = proposals.revise(
        item["id"], [change()], {"prompt": "New explanation."}, by=EDITOR
    )
    assert revised["revised_by"] == EDITOR.id


@pytest.mark.parametrize(
    "destination", ["https://docs.example.invalid", "+1 202 555 0123", "extension 711"]
)
@pytest.mark.parametrize("retain", [True, False])
def test_only_new_destinations_are_restricted_in_existing_prompt_text(
    destination, retain
):
    before = "Be brief. Reference: " + destination
    after = "Be polite. Reference: " + destination if retain else "Be polite."
    assert draft([change(before=before, after=after)])["changes"] == [
        change(before=before, after=after)
    ]


@pytest.mark.parametrize(
    "before,after",
    [
        ("Visit https://docs.example.invalid", "Visit https://other.example.invalid"),
        ("Call +1 202 555 0123", "Call +1 202 555 0199"),
        ("Call extension 711", "Call extension 722"),
        (
            "Visit https://docs.example.invalid",
            "Visit https://docs.example.invalid or https://docs.example.invalid",
        ),
    ],
)
def test_new_or_replaced_destination_remains_forbidden(before, after):
    with pytest.raises(ValueError, match="not_proposable"):
        draft([change(before=before, after=after)])
    assert not proposals.list()


@pytest.mark.parametrize(
    "shape", ["known", "header", "url_path", "url_query", "url_userinfo"]
)
def test_private_preimage_cannot_be_saved_even_when_removed(shape, monkeypatch):
    value = uuid4().hex
    before = {
        "known": value,
        "header": "Bearer " + value,
        "url_path": "https://fixture.invalid/" + value,
        "url_query": "https://fixture.invalid/?key=" + value,
        "url_userinfo": "https://user:" + value + "@example.invalid",
    }[shape]
    if shape == "known":
        monkeypatch.setenv("SAMPLE_API_KEY", value)
    with pytest.raises(ValueError, match="secret_in_proposal"):
        draft([change(before=before, after="Ordinary greeting.")])
    assert not proposals.list()
    assert all(
        value.encode() not in p.read_bytes()
        for p in RevisionStore().path.parent.glob("*.db*")
    )


def test_grouped_configuration_restore_supersedes_pending_yaml_proposals():
    from services.config_writers import import_backup

    item = proposals.create(
        "setting_change",
        "yaml",
        [change("barge_in.enabled", {"missing": True}, False)],
        {"barge_in.enabled": "Requested by the operator."},
        "Change barge-in",
        requested_by=REQUESTER,
        requested_via="web",
    )
    import_backup("barge_in:\n  enabled: true\n", None, actor=Actor("fixture", "user"))
    assert proposals.get(item["id"])["state"] == "superseded"


def test_schema_upgrade_preserves_already_committed_decision_when_a_later_edit_is_observed():
    item = draft([change()])
    store = RevisionStore()
    # Reopen an early proposal schema, before versioned invalidation triggers.
    with store._connect() as db:
        for suffix in ("insert", "commit"):
            db.execute(f"DROP TRIGGER IF EXISTS proposals_v2_on_{suffix}")
        db.execute("DROP TABLE IF EXISTS proposal_decisions")
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS proposals_on_insert AFTER INSERT ON config_revisions BEGIN SELECT 1; END"
        )
    proposals.get(item["id"])
    with store._connect() as db:
        assert db.execute("SELECT count(*) FROM proposal_decisions").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='proposals_on_insert'"
            ).fetchone()
            is None
        )
    for group in (item["id"], None):
        revision = store.begin(
            target="agent:desk",
            actor=Actor("fixture", "user"),
            summary="Fixture edit",
            changes=[],
            inverse=[],
            base_hash="",
            new_hash="",
            group_id=group,
            has_secret_change=False,
        )
        store.commit(revision)
    assert proposals.get(item["id"])["state"] == "pending"


def test_configuration_zip_ignores_foreign_journal_with_pending_proposal(
    tmp_path, monkeypatch
):
    import io
    import sqlite3
    import zipfile

    from api import config
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from services.route_policy import enforce, get_principal

    foreign = draft([change()])
    journal = RevisionStore()
    file = tmp_path / "foreign.db"
    with journal._connect() as source, sqlite3.connect(file) as dest:
        source.backup(dest)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.write(file, journal.path.name)
        zip_file.writestr("ai-agent.local.yaml", "barge_in:\n  enabled: true\n")
    new_state = tmp_path / "another-installation"
    new_state.mkdir()
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(new_state))
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(config.router, prefix="/api/config")
    app.dependency_overrides[get_principal] = lambda: REQUESTER
    response = TestClient(app).post(
        "/api/config/import",
        files={"file": ("backup.zip", archive.getvalue(), "application/zip")},
    )
    assert response.status_code == 200
    assert proposals.get(foreign["id"]) is None
    from pathlib import Path
    import settings

    assert "enabled: true" in Path(settings.LOCAL_CONFIG_PATH).read_text()
