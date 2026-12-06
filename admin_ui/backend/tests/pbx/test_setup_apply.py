import os
from pathlib import Path
import stat

import pytest

from services import pbx_journal
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


def test_journal_durably_indexes_private_preimages_before_any_writing_step(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    with pbx_journal.lock():
        with pytest.raises(pbx_journal.JournalError, match="busy"):
            with pbx_journal.lock():
                pass
        row = pbx_journal.create("a" * 32, ADMIN.id, action="apply")
        for kind in ("dialplan", "ari", "env"):
            raw = f"private-old-{kind}".encode()
            pbx_journal.save_preimage(row, kind, raw, path="/fixture/" + kind, existed=True)
        assert pbx_journal.open_run()["run_id"] == row["run_id"]
        assert pbx_journal.read_preimage(row, "ari") == b"private-old-ari"
        assert all(
            stat.S_IMODE(path.stat().st_mode) == 0o600
            for path in (tmp_path / "pbx-setup").rglob("*")
            if path.is_file()
        )
        assert "private-old" not in (tmp_path / "pbx-setup" / row["run_id"] / "journal.json").read_text()
        assert "private-old" not in str(pbx_journal.open_run())
        with pytest.raises(pbx_journal.JournalError):
            pbx_journal.read_preimage(row, "../env")
    assert pbx_journal.mark_interrupted()["state"] == "interrupted"


def test_unconfigured_private_state_cannot_create_a_journal(tmp_path, monkeypatch):
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR", raising=False)
    with pytest.raises(pbx_journal.JournalError, match="private_state_unavailable"):
        with pbx_journal.lock():
            pass


def test_corrupt_preimage_refuses_recovery_without_revealing_private_bytes(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    with pbx_journal.lock():
        row = pbx_journal.create("b" * 32, ADMIN.id, action="apply")
        pbx_journal.save_preimage(row, "ari", b"private-original", path="/fixture/ari", existed=True)
        path = tmp_path / "pbx-setup" / row["run_id"] / "ari.before"
        path.write_bytes(b"not-the-original")
        with pytest.raises(pbx_journal.JournalError, match="^corrupt_preimage$"):
            pbx_journal.read_preimage(row, "ari")


@pytest.mark.asyncio
async def test_opaque_plan_and_true_consent_bind_the_private_candidate(setup_runtime):
    from services import pbx_setup as setup
    from pbx_helper.blocks import find_block

    runtime = setup_runtime
    first = await setup.preview(ADMIN, runtime=runtime)
    second = await setup.preview(ADMIN, runtime=runtime)
    assert first.plan_id != second.plan_id and first.plan.model_dump() == second.plan.model_dump()
    assert (await setup.apply(first.plan_id, ADMIN, consent=False, runtime=runtime)).outcome == "refused"
    result = await setup.apply(first.plan_id, ADMIN, consent=True, runtime=runtime)
    assert result.outcome == "applied" and len(runtime.revisions) == 1
    candidate = runtime.probes[-1][1]
    assert candidate.encode() in find_block(runtime.raw["ari"]).body
    assert candidate.encode() in runtime.env and candidate not in repr(first)
    assert setup._candidates.lookup(second.plan_id, ADMIN.id).password.get_secret_value() != candidate
    assert not list(Path(os.environ["AAVA_ADMIN_STATE_DIR"]).rglob("*.before"))
    assert candidate not in str(result.model_dump()) + repr(runtime.revisions)
    before = tuple(runtime.actions)
    assert (await setup.apply(first.plan_id, ADMIN, consent=True, runtime=runtime)).outcome == "applied"
    assert tuple(runtime.actions) == before
    assert (await setup.apply(second.plan_id, ADMIN, consent=True, runtime=runtime)).outcome == "refused"


@pytest.mark.asyncio
async def test_open_plan_requires_authenticated_human_admin_and_proven_idle(setup_runtime):
    from services import pbx_setup as setup

    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    for kind in ("service", "token", "viewer"):
        actor = Principal(
            "user" if kind == "viewer" else kind,
            ADMIN.id,
            "nonadmin",
            frozenset({"config.read"}),
            kind != "viewer",
        )
        assert (await setup.apply(p.plan_id, actor, consent=True, runtime=r)).outcome == "refused"
    r.idle = False
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "refused"
    assert not r.actions


@pytest.mark.asyncio
async def test_undo_is_surgical_and_retains_operator_updates(setup_runtime):
    from services import pbx_setup as setup

    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "applied"
    r.raw["dialplan"] += b"; another operator edit\n"
    result = await setup.undo(ADMIN, runtime=r)
    assert result.outcome == "applied"
    assert r.raw["dialplan"] == r.original["dialplan"] + b"; another operator edit\n"
    assert r.raw["ari"] == r.original["ari"] and r.env == r.original_env
    assert not list(Path(os.environ["AAVA_ADMIN_STATE_DIR"]).rglob("*.before"))


def test_terminal_cleanup_also_clears_interrupted_private_staging(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    with pbx_journal.lock():
        row = pbx_journal.create("f" * 32, ADMIN.id, action="apply")
        folder = tmp_path / "pbx-setup" / row["run_id"]
        staging = folder / (".pending-" + "1" * 32)
        staging.write_bytes(b"fixture-interrupted-preimage")
        staging.chmod(0o600)
        unrelated = folder / "operator-note"
        unrelated.write_text("retain me")
        pbx_journal.finish(row, "refused")
        assert not staging.exists() and unrelated.exists()


@pytest.mark.asyncio
async def test_privileged_local_console_uses_immutable_owner_and_rejects_imitator(setup_runtime):
    from services.pbx_host_identity import HOST_CLI
    from services import pbx_setup as setup
    from types import SimpleNamespace

    candidate = await setup.preview(HOST_CLI, runtime=setup_runtime)
    impostor = SimpleNamespace(kind="host", id=HOST_CLI.id, is_admin=True, on_behalf_of=None)
    assert (
        await setup.apply(candidate.plan_id, impostor, consent=True, runtime=setup_runtime)
    ).outcome == "refused"
    assert not setup_runtime.actions
    actor = setup._actor(HOST_CLI, write=True)
    assert (actor.id, actor.type, actor.principal_id) == ("local console", "system", HOST_CLI.id)
    assert (
        await setup.apply(candidate.plan_id, HOST_CLI, consent=True, runtime=setup_runtime)
    ).outcome == "applied"
    assert (
        await setup.apply(candidate.plan_id, HOST_CLI, consent=True, runtime=setup_runtime)
    ).outcome == "applied"


def test_environment_proof_distinguishes_absent_bare_and_literal_values():
    from services import pbx_setup as setup
    from services.fs import STANDALONE_ENV

    row = {"proof_key": "11" * 32}
    assert len({setup._private_digest(row, "field", v) for v in (None, STANDALONE_ENV, "None", "")}) == 4


@pytest.mark.asyncio
async def test_connection_checks_use_last_verified_setup_and_current_agent_roster(setup_runtime, monkeypatch):
    from services import connection_check, pbx_setup, pbx_detect

    runtime = setup_runtime
    monkeypatch.setattr(pbx_detect, "DEFAULT_SOCKET", "/fixture/asterisk.ctl")
    endpoint = [b"synthetic"]
    monkeypatch.setattr(pbx_detect, "_target_digest", lambda: endpoint[0])
    monkeypatch.setattr(pbx_setup, "_runtime", lambda given: given or runtime)
    plan = await pbx_setup.preview(ADMIN, runtime=runtime)
    assert (await pbx_setup.apply(plan.plan_id, ADMIN, consent=True, runtime=runtime)).outcome == "applied"
    facts = await connection_check._setup()
    assert facts.dialplan_loaded is True and facts.dialplan_current is True
    from types import SimpleNamespace
    recent = [None]
    monkeypatch.setattr(pbx_detect, "recent_dialplan_block", lambda: recent[0])
    recent[0] = SimpleNamespace(present=True, body_sha256="changed", observed_at=float("inf"))
    facts = await connection_check._setup()
    assert facts.dialplan_loaded is True and facts.dialplan_current is False
    recent[0] = None
    original = runtime.agents
    async def changed():
        return [*(await original()), {"slug": "new-route", "is_active": True}]
    monkeypatch.setattr(runtime, "agents", changed)
    facts = await connection_check._setup()
    assert facts.dialplan_loaded is True and facts.dialplan_current is False
    monkeypatch.setattr(runtime, "agents", original)
    endpoint[0] = b"other"
    assert (await connection_check._setup()).dialplan_loaded is None
    endpoint[0] = b"synthetic"
    assert (await pbx_setup.undo(ADMIN, runtime=runtime)).outcome == "applied"
    assert (await connection_check._setup()).dialplan_loaded is None
