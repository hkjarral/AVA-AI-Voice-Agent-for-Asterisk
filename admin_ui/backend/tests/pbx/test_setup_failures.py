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


@pytest.mark.asyncio
@pytest.mark.parametrize("listed,read_only", [(False,None), (True,True)])
async def test_successful_ari_write_requires_observed_listed_read_write_login(setup_runtime, monkeypatch, listed, read_only):
    runtime=setup_runtime
    candidate=await setup.preview(ADMIN,runtime=runtime)
    helper=runtime.helper
    failures=[]
    async def changed_proof(d,req,*,write=False):
        reply=await helper(d,req,write=write)
        if req["op"]=="read_state" and reply["user_listed"] and not failures:
            failures.append(True)
            return {**reply,"user_listed":listed,"read_only":read_only}
        return reply
    monkeypatch.setattr(runtime,"helper",changed_proof)
    result=await setup.apply(candidate.plan_id,ADMIN,consent=True,runtime=runtime)
    assert failures and result.outcome=="rolled_back" and "ari" in result.message.lower(), (result.message,runtime.actions)
    assert runtime.loaded==runtime.original and runtime.raw==runtime.original
    assert not runtime.probes and journal.open_run() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure",["env","engine","loaded_state"])
async def test_report_truth_on_env_engine_or_observed_restore_failure(setup_runtime, monkeypatch, failure):
    runtime=setup_runtime
    candidate=await setup.preview(ADMIN,runtime=runtime)
    helper, persist, recreate = runtime.helper, runtime.persist_env, runtime.recreate
    rolling_back=False
    injected=False
    async def failed_receipt(*args, **kwargs):
        nonlocal rolling_back
        if not rolling_back:
            rolling_back=True
            raise OSError("fixture final commit failed")
        return 1
    async def env(before,after,actor):
        nonlocal injected
        if rolling_back and failure=="env":
            injected=True
            raise OSError("fixture private env")
        return await persist(before,after,actor)
    async def engine():
        nonlocal injected
        if rolling_back and failure=="engine":
            injected=True
            return False
        return await recreate()
    async def proof(d,req,*,write=False):
        nonlocal injected
        reply=await helper(d,req,write=write)
        if rolling_back and failure=="loaded_state" and req["op"]=="read_state" and runtime.raw==runtime.original:
            injected=True
            return {**reply,"user_listed":True,"read_only":True}
        return reply
    monkeypatch.setattr(runtime,"history",failed_receipt)
    monkeypatch.setattr(runtime,"persist_env",env)
    monkeypatch.setattr(runtime,"recreate",engine)
    monkeypatch.setattr(runtime,"helper",proof)
    result=await setup.apply(candidate.plan_id,ADMIN,consent=True,runtime=runtime)
    assert injected and result.outcome=="rollback_failed" and result.recovery, (result.message,runtime.actions)
    assert journal.open_run()["run_id"]==candidate.plan_id
    assert "fixture private env" not in result.model_dump_json()
    if failure=="loaded_state":
        assert runtime.raw==runtime.original and runtime.env==runtime.original_env
    elif failure=="env":
        assert runtime.env!=runtime.original_env
    else:
        assert runtime.env==runtime.original_env
    monkeypatch.setattr(runtime,"persist_env",persist)
    monkeypatch.setattr(runtime,"recreate",recreate)
    monkeypatch.setattr(runtime,"helper",helper)
    recovered=await setup.resolve(candidate.plan_id,ADMIN,runtime=runtime)
    assert recovered.outcome=="rolled_back" and journal.open_run() is None
