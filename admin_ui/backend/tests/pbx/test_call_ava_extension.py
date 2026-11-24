"""The operator route and ordinary Agent route occupy independent reviewed slots."""
import pytest
from pbx_helper import blocks, extensions, ops
from services import pbx_setup as setup
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)
PHONE = "ava-system-phone"
SLOT = "system:call_ava"


@pytest.mark.asyncio
async def test_separate_slots_preview_apply_verify_collision_and_remove(setup_runtime, monkeypatch):
    runtime = setup_runtime
    helper = runtime.helper
    async def checked(d, req, **kwargs):
        if req["op"] == "check_extension":
            routes = extensions.routes(blocks.find_block(runtime.loaded["dialplan"]).body.decode())
            entry = routes.get(req["number"])
            return {"result": "managed", "context": entry[0]} if entry else {"result": "free"}
        return await helper(d, req, **kwargs)
    monkeypatch.setattr(runtime, "helper", checked)

    async def apply(selection, target):
        p = await setup.preview(ADMIN, runtime=runtime, test_extension=selection, extension_target=target)
        run = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=runtime)
        assert run.outcome == "applied"
        return await setup.installed_extensions(await runtime.detect(), runtime)

    regular = {"agent": "desk", "number": "0781"}
    phone = {"agent": PHONE, "number": "0782"}
    assert await apply(regular, "desk") == [regular]
    assert await apply(phone, SLOT) == [regular, phone]
    from services import call_ava_routes, pbx_setup_runtime
    monkeypatch.setattr(pbx_setup_runtime, "Runtime", lambda: runtime)
    assert await call_ava_routes.verified_extension() == phone["number"]
    other = (await runtime.detect()).model_copy(update={"config_dir": "/fixture/other"})
    assert await setup.installed_extensions(other, runtime) is None
    initial = runtime.raw["dialplan"]
    body = blocks.find_block(initial).body.decode()
    assert body.count("[from-internal-custom]") == 1
    assert "[ava-system-phone]\nexten => s,1,Stasis(ava-fixture,ava-system-phone)\n same => n,Hangup()" in body
    assert "Goto(ava-system-phone,s,1)" in body

    with pytest.raises(setup.Refused, match="extension"):
        await setup.preview(ADMIN, runtime=runtime, test_extension={**phone, "number":"0781"}, extension_target=SLOT)
    assert await apply(None, "desk") == [phone]
    lines = runtime.lines
    monkeypatch.setattr(runtime, "lines", lambda n: [] if n == PHONE else lines(n))
    assert await setup.installed_extensions(await runtime.detect(), runtime) is None
    monkeypatch.setattr(runtime, "lines", lines)
    assert await apply(regular, "desk") == [regular, phone]
    assert await apply(None, SLOT) == [regular]
    assert b"[ava-system-phone]" not in runtime.raw["dialplan"]


def test_explicit_selector_is_required_even_when_agent_slug_matches():
    from api.pbx import PlanRequest
    args = {"number":"0782", "agent":PHONE}
    assert PlanRequest(test_extension=args, extension_target=SLOT).extension_target == SLOT
    agents = [{"slug":PHONE, "is_active":1}]
    for target in (None, PHONE, "desk"):
        with pytest.raises(setup.Refused):
            setup._select_extension(agents, {}, args, target)


def test_helper_accepts_only_reviewed_fixed_phone_context():
    body = "[ava-system-phone]\nexten => s,1,Stasis(ava-fixture,ava-system-phone)\n same => n,Hangup()\n[from-internal-custom]\nexten => 0782,1,Goto(ava-system-phone,s,1)\n"
    request = {"op":"write_dialplan", "run_id":"a"*32, "stage":".ava-"+"b"*32+"-dialplan.tmp",
               "expected_sha256":"a"*64, "proof_key":"b"*64, "contexts":[PHONE, extensions.CONTEXT], "body":body}
    assert ops._validate(request) == "write_dialplan"
    for wrong in (body.replace("ava-fixture,ava-system-phone", "ava-fixture,other"),
                  body.replace("same => n,Hangup()", "same => n,Echo()"),
                  body.replace("Stasis(", "NoOp("),
                  body.replace("[ava-system-phone]", "[ava-system-phone]  "),
                  body + "exten => 789,1,Goto(ava-system-phone,s,1)\n"):
        with pytest.raises(ops.OperationError):
            ops._validate({**request, "body":wrong})
