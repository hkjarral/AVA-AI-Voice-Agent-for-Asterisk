import pytest

from services import pbx_journal as journal, pbx_setup as setup
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step",
    [
        "idle",
        "check_access",
        "capture",
        "dialplan",
        "ari",
        "engine_login",
        "env",
        "engine",
        "apps",
        "history",
    ],
)
@pytest.mark.parametrize("failure", ["error", "false_proof"])
async def test_each_failure_restores_initial_bytes_and_loaded_state(
    setup_runtime, monkeypatch, step, failure
):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    monkeypatch.setattr(setup, "_APP_TIMEOUT", 0.025, raising=False)
    monkeypatch.setattr(setup, "_APP_POLL", 0.002, raising=False)
    triggered = False

    def fail(value):
        nonlocal triggered
        triggered = True
        if failure == "error":
            raise RuntimeError("fixture-private-error")
        return value

    real = r.helper

    async def helper(d, req, *, write=False):
        result = await real(d, req, write=write)
        op = req["op"]
        if not triggered and step == "check_access" and op == "check_access":
            return fail({"targets": []})
        if not triggered and step == "capture" and op == "read_target":
            return fail({**result, "sha256": "a" * 64})
        if (
            not triggered
            and step in ("dialplan", "ari")
            and op == ("write_dialplan" if step == "dialplan" else "write_ari_user")
        ):
            return fail({**result, "written_sha256": "b" * 64})
        if step == "apps" and op == "apps":
            return fail({"apps": []})
        return result

    monkeypatch.setattr(r, "helper", helper)
    for name, selected in [
        ("engine_idle", "idle"),
        ("probe", "engine_login"),
        ("recreate", "engine"),
        ("history", "history"),
    ]:
        if step == selected:
            old = getattr(r, name)

            async def fault(*args, **kwargs):
                if not triggered:
                    return fail(False)
                return await old(*args, **kwargs)

            monkeypatch.setattr(r, name, fault)
    if step == "env":
        original = r.persist_env

        async def env(before, after, actor):
            if not triggered:
                if failure == "error":
                    await original(before, after, actor)
                return fail(None)
            return await original(before, after, actor)

        monkeypatch.setattr(r, "persist_env", env)
    result = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    assert triggered
    expected = "refused" if step in ("idle", "check_access", "capture") else "rolled_back"
    assert (
        result.outcome == expected
        and r.raw == r.original
        and r.loaded == r.original
        and r.env == r.original_env
    )
    label = {"check_access": "access", "engine_login": "engine_login"}.get(step, step)
    assert label in result.message.lower()
    assert "fixture-private-error" not in result.model_dump_json()
    assert journal.open_run() is None


@pytest.mark.asyncio
async def test_failed_restore_stays_open_and_can_be_resolved(setup_runtime, monkeypatch):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.helper

    async def helper(d, req, *, write=False):
        result = await real(d, req, write=write)
        if req["op"] == "write_ari_user":
            raise RuntimeError
        if req["op"] == "restore" and req["target"] == "ari":
            raise RuntimeError
        return result

    monkeypatch.setattr(r, "helper", helper)
    result = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    assert (
        result.outcome == "rollback_failed"
        and "ari" in result.message
        and journal.open_run()["run_id"] == p.plan_id
    )
    assert journal.read_preimage(journal.get(p.plan_id), "ari") == r.original["ari"]
    assert (await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)).outcome == "refused"
    monkeypatch.setattr(r, "helper", real)
    result = await setup.resolve(p.plan_id, ADMIN, runtime=r)
    assert result.outcome == "rolled_back" and journal.open_run() is None and r.raw == r.original


@pytest.mark.asyncio
async def test_rejected_first_compare_does_not_reload_or_touch_operator_replacement(
    setup_runtime, monkeypatch
):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.helper

    class ComparisonRejected(RuntimeError):
        before_write = True

    async def stale(d, req, *, write=False):
        if req["op"] == "write_dialplan":
            r.raw["dialplan"] = b"; concurrent operator content\n"
            raise ComparisonRejected
        return await real(d, req, write=write)

    r.helper = stale
    result = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    assert (
        result.outcome == "refused"
        and not r.actions
        and r.raw["dialplan"] == b"; concurrent operator content\n"
    )


@pytest.mark.asyncio
async def test_unknown_first_outcome_never_removes_an_unrecognized_operator_block(setup_runtime):
    from pbx_helper.blocks import apply_block

    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.helper
    operator = apply_block(b"; original\n", b"[operator]\nexten => s,1,Hangup()\n")

    async def lost(d, req, *, write=False):
        if req["op"] == "write_dialplan":
            r.raw["dialplan"] = operator
            raise TimeoutError
        return await real(d, req, write=write)

    r.helper = lost
    result = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    assert result.outcome == "rollback_failed" and not r.actions and r.raw["dialplan"] == operator


@pytest.mark.asyncio
async def test_loaded_dialplan_proof_binds_to_the_discovered_include(setup_runtime):
    r = setup_runtime
    candidate = await setup.preview(ADMIN, runtime=r)
    original = r.helper

    async def other_source(d, req, *, write=False):
        reply = await original(d, req, write=write)
        if req["op"] == "read_state" and reply["contexts"].get("ava-selftest"):
            reply["contexts"] = {
                name: [line.replace("[extensions_custom.conf]", "[other.conf]") for line in lines]
                for name, lines in reply["contexts"].items()
            }
        return reply

    r.helper = other_source
    result = await setup.apply(candidate.plan_id, ADMIN, consent=True, runtime=r)
    assert result.outcome == "rolled_back" and r.raw == r.original
    assert all("ari" not in action for action in r.actions)


@pytest.mark.asyncio
async def test_surgical_restore_verifies_both_bytes_and_loaded_state(setup_runtime):
    from pbx_helper.blocks import apply_block

    r = setup_runtime
    candidate = await setup.preview(ADMIN, runtime=r)
    original = r.helper

    async def inconsistent(d, req, *, write=False):
        reply = await original(d, req, write=write)
        if req["op"] == "write_dialplan":
            r.raw["dialplan"] += b"; concurrent unrelated edit\n"
            raise TimeoutError
        if req["op"] == "restore":
            r.raw["dialplan"] = apply_block(r.raw["dialplan"], b"[unverified]\n")
        return reply

    r.helper = inconsistent
    assert (
        await setup.apply(candidate.plan_id, ADMIN, consent=True, runtime=r)
    ).outcome == "rollback_failed"
