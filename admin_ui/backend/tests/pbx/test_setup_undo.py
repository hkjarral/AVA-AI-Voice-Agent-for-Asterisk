import pytest

from services import pbx_setup as setup
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


@pytest.mark.asyncio
async def test_undo_removes_replaced_bindings_and_names_only_later_operator_edits(setup_runtime):
    r = setup_runtime
    r.env = b"ASTERISK_ARI_USERNAME=operator\nOTHER=initial\n"
    p = await setup.preview(ADMIN, runtime=r)
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "applied"
    r.env = r.env.replace(
        next(line for line in r.env.splitlines() if line.startswith(b"ASTERISK_ARI_PASSWORD=")),
        b"ASTERISK_ARI_PASSWORD=operator-later",
    )
    result = await setup.undo(ADMIN, runtime=r)
    assert result.outcome == "applied"
    assert b"ASTERISK_ARI_USERNAME=" not in r.env
    assert b"ASTERISK_ARI_PASSWORD=operator-later" in r.env
    assert "ASTERISK_ARI_USERNAME" not in result.message and "ASTERISK_ARI_PASSWORD" in result.message
    assert "not kept" in result.message
    assert "operator-later" not in result.message


@pytest.mark.asyncio
async def test_undo_removes_both_owned_values_without_reinstating_old_credentials(setup_runtime):
    r = setup_runtime
    unrelated = b"# leave alone\nOTHER='preserved'\n"
    r.env = unrelated + b"ASTERISK_ARI_USERNAME=previous\nASTERISK_ARI_PASSWORD=previous-secret\n"
    plan = await setup.preview(ADMIN, runtime=r)
    assert (await setup.apply(plan.plan_id, ADMIN, consent=True, runtime=r)).outcome == "applied"
    result = await setup.undo(ADMIN, runtime=r)
    assert result.outcome == "applied" and r.env == unrelated
    assert "not kept" in result.message and "previous-secret" not in result.message


@pytest.mark.asyncio
async def test_undo_preserves_absence_of_an_initially_missing_dotenv(setup_runtime):
    r = setup_runtime
    r.env = None
    original = r.detect

    async def detect():
        if r.env is None:
            r.env = b""
            try:
                return await original()
            finally:
                r.env = None
        return await original()

    r.detect = detect
    p = await setup.preview(ADMIN, runtime=r)
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "applied"
    assert (await setup.undo(ADMIN, runtime=r)).outcome == "applied"
    assert r.env is None


@pytest.mark.asyncio
async def test_failed_undo_reinstates_installed_state_and_can_retry(setup_runtime):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "applied"
    installed = r.raw.copy()
    credentials = r.env
    original = r.history

    async def reject(*args, undo=False, **kwargs):
        if undo:
            raise RuntimeError
        return await original(*args, undo=undo, **kwargs)

    r.history = reject
    result = await setup.undo(ADMIN, runtime=r)
    assert result.outcome == "rolled_back" and r.raw == installed and r.env == credentials
    r.history = original
    assert (await setup.undo(ADMIN, runtime=r)).outcome == "applied"


@pytest.mark.asyncio
@pytest.mark.parametrize("already_installed", [False, True])
async def test_confirmation_binds_to_the_reviewed_ownership_set(setup_runtime, already_installed):
    runtime = setup_runtime
    if already_installed:
        old = await setup.preview(ADMIN, runtime=runtime)
        assert (
            await setup.apply(old.plan_id, ADMIN, consent=True, runtime=runtime)
        ).outcome == "applied"
    reviewed = setup.ownership_proof(setup._ownership())

    async def new_agents():
        return [{"slug": "second", "is_active": True}]

    runtime.agents = new_agents
    latest = await setup.preview(ADMIN, runtime=runtime)
    assert (await setup.apply(latest.plan_id, ADMIN, consent=True, runtime=runtime)).outcome == "applied"
    before = runtime.raw.copy(), list(runtime.actions)
    refused = await setup.undo(ADMIN, expected_ownership=reviewed, runtime=runtime)
    assert refused.outcome == "refused" and refused.message == "ownership_changed"
    assert (runtime.raw, runtime.actions) == before
    assert (
        await setup.undo(
            ADMIN, expected_ownership=setup.ownership_proof(setup._ownership()), runtime=runtime
        )
    ).outcome == "applied"
