import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.testing import FakePrincipal
from assistant.tools import calls
from services.principal import Principal
from src.core.call_stages import explain
from src.core.call_history import CallRecord
from datetime import datetime, timezone


READER = FakePrincipal("calls.read")
FIXTURES = Path(__file__).resolve().parents[4] / "tests/fixtures/call_stage_cases"


def reply(text=None, calls=()):
    return {"provider": "fixture_llm", "model": "fixture-text", "model_binding": "1" * 64,
            "message": {"role": "assistant", "content": text, "tool_calls": list(calls)}}


def invoke(name, args, identifier):
    return {"id": identifier, "name": name, "arguments": args}


class Script:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def __call__(self, body):
        from src.core.assistant_model import _validate
        _validate(body)
        self.requests.append(copy.deepcopy(body))
        result = next(self.turns)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def fixture_call(monkeypatch):
    record = json.loads((FIXTURES / "key-full-rtp.json").read_text())["record"]
    record["caller_number"] = "+12025550143"
    record["external_metadata"] = {"api_key": "fixture-private-value"}
    record["conversation_history"] = [{"role": "user", "content": "private fixture transcript"}]
    now = datetime.now(timezone.utc)
    record = {**vars(CallRecord(call_id="synthetic", start_time=now, end_time=now)), **record}
    store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=SimpleNamespace(**record)))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    return record


@pytest.fixture(autouse=True)
def opted_in_fixture(monkeypatch, tmp_path):
    from assistant import runtime
    from assistant.limits import AskLimits
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled":True,"provider":"fixture_llm"})
    monkeypatch.setattr(runtime, "AskLimits", lambda: AskLimits(tmp_path / "asks.db", per_user=100))


@pytest.mark.asyncio
async def test_two_rounds_use_same_principal_and_the_engine_message_contract(fixture_call, monkeypatch):
    from assistant import runtime
    tool = invoke("get_call", {"call_id": "synthetic"}, "read")
    stages = invoke("get_call_stages", {"call_id": "synthetic"}, "explain")
    script = Script(reply(calls=[tool]), reply(calls=[stages]), reply("The greeting failed."))
    monkeypatch.setattr(runtime, "_complete", script)
    actual = runtime.call_tool
    principals = []
    async def observed(principal, *args):
        principals.append(principal)
        return await actual(principal, *args)
    monkeypatch.setattr(runtime, "call_tool", observed)
    answer = await runtime.ask(READER, "What happened?", call_id="synthetic")
    assert principals == [READER, READER]
    assert answer.commentary == "The greeting failed." and answer.failing_stage == "greeting" and answer.model.model == "fixture-text"
    assert [(entry.name, entry.ok) for entry in answer.tool_trace] == [("get_call_stages", True), ("get_call", True), ("get_call_stages", True)]
    assert answer.evidence == explain(fixture_call)["evidence"] and answer.not_observed == explain(fixture_call)["not_observed"]
    offered = {spec["function"]["name"] for spec in script.requests[0]["tools"]}
    assert "get_call" in offered and "get_call_logs" not in offered
    messages = script.requests[-1]["messages"]
    tool_messages = [m for m in messages if m["role"] == "tool"]
    assert all("untrusted_tool_result" in m["content"] for m in tool_messages)
    wire = json.dumps(tool_messages)
    assert "fixture-private-value" not in wire and "private fixture transcript" not in wire
    assert "0143" in wire and "2025550143" not in wire


@pytest.mark.asyncio
async def test_bad_arguments_are_safe_results_and_the_model_can_continue(monkeypatch):
    from assistant import runtime
    script = Script(reply(calls=[invoke("get_call", {"wrong": "private-value"}, "x")]), reply("No call was found."))
    monkeypatch.setattr(runtime, "_complete", script)
    answer = await runtime.ask(READER, "Explain")
    assert answer.tool_trace[0].ok is False and answer.text == "No call was found."
    result = script.requests[-1]["messages"][-1]["content"]
    assert "bad_args" in result and "private-value" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("per_round,expected", [(1, 6), (4, 12)])
async def test_stop_at_tool_budget_without_running_extra_calls(monkeypatch, per_round, expected):
    from assistant import runtime
    script = Script(*[reply(calls=[invoke("get_call", {}, f"r{n}t{i}") for i in range(per_round)]) for n in range(7)])
    monkeypatch.setattr(runtime, "_complete", script)
    answer = await runtime.ask(READER, "Explain")
    assert len(answer.tool_trace) == expected and len(script.requests) <= 6
    assert "limit" in answer.text.lower()


@pytest.mark.asyncio
async def test_engine_unavailability_renders_deterministic_explanation_or_settings_hint(fixture_call, monkeypatch):
    from assistant import runtime
    monkeypatch.setattr(runtime, "_complete", AsyncMock(side_effect=RuntimeError("private provider diagnostic")))
    deterministic = explain(fixture_call)
    answer = await runtime.ask(READER, "Explain", call_id="synthetic")
    assert answer.model is None and "Delivery to fixture_llm could not be confirmed." in answer.disclosure
    assert deterministic["failing_stage"] in answer.text and deterministic["next_step"] in answer.text
    assert answer.evidence == deterministic["evidence"] and answer.not_observed == deterministic["not_observed"]
    plain = await runtime.ask(READER, "Explain")
    assert plain.model is None and "providers page" in plain.text.lower()
    assert "private provider" not in (answer.text + plain.text)


@pytest.mark.asyncio
async def test_internal_transport_refuses_redirect_and_uses_only_configured_engine(tmp_path, monkeypatch):
    import httpx
    from api import system
    from assistant import runtime
    requests = []
    def respond(req):
        requests.append(req)
        return httpx.Response(307, headers={"Location": "https://another.invalid"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(runtime.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(system, "_ai_engine_health_urls", lambda path: ["http://127.0.0.1" + path])
    monkeypatch.setattr(system, "_get_health_api_token", lambda: "synthetic-transport-token")
    from services import engine_pairing
    state, trust = tmp_path / "state", tmp_path / "trust"
    state.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    with pytest.raises(runtime.CompletionUnavailable):
        await runtime._complete({"messages": [], "tools": [], "max_tokens": 1})
    assert [str(req.url) for req in requests] == ["http://127.0.0.1/assistant/complete"]
    assert "Authorization" not in requests[0].headers and "X-AVA-Signature" in requests[0].headers


@pytest.mark.asyncio
async def test_malformed_provider_message_uses_fallback_without_returning_raw_error(monkeypatch):
    from assistant import runtime
    monkeypatch.setattr(runtime, "_complete", AsyncMock(return_value={"provider":"p", "model":"m", "message": 42}))
    assert (await runtime.ask(READER, "Explain")).model is None


@pytest.mark.asyncio
async def test_eval_uses_synthetic_stage_evidence_and_distinguishes_model_failure_and_wrong_answer(monkeypatch, tmp_path, capsys):
    from assistant import runtime
    import importlib.util
    spec = importlib.util.spec_from_file_location("eval_explain", Path(__file__).with_name("eval_explain.py"))
    evaluation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(evaluation)

    async def scripted(body):
        _user = json.loads(body["messages"][1]["content"])
        assert [s["function"]["name"] for s in body["tools"]] == ["get_call_stages"]
        if body["messages"][-1]["role"] == "user":
            return reply(calls=[invoke("get_call_stages", {"call_id": _user["call_id"]}, "stages")])
        stage_info = json.loads(body["messages"][-1]["content"])["untrusted_tool_result"]
        details = stage_info["explain"]
        verdict = details["failing_stage"] or ("insufficient evidence" if any(
            stage["status"] == "unknown" for stage in stage_info["stages"]) else "no failure observed")
        return reply(verdict + "\nSynthetic scripted answer.")
    monkeypatch.setattr(runtime, "_complete", scripted)
    assert await evaluation.evaluate()
    count = len(list(FIXTURES.glob("*.json")))
    assert f"{count}/{count} fixture answers matched" in capsys.readouterr().out
    sample = tmp_path / "sample.json"
    sample.write_bytes((FIXTURES / "key-full-rtp.json").read_bytes())
    monkeypatch.setattr(runtime, "_complete", AsyncMock(side_effect=RuntimeError()))
    assert not await evaluation.evaluate(tmp_path)
    assert "no model result" in capsys.readouterr().out
    monkeypatch.setattr(runtime, "_complete", Script(reply(calls=[invoke("get_call_stages", {"call_id":"fixture-1"}, "stages")]),
                                                     reply("transfer")))
    assert not await evaluation.evaluate(tmp_path)
    assert "answer inconsistent commentary | FAIL" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_eval_rejects_a_provider_change_inside_a_fixture(monkeypatch, tmp_path, capsys):
    from assistant import runtime
    import importlib.util
    spec = importlib.util.spec_from_file_location("eval_explain", Path(__file__).with_name("eval_explain.py"))
    evaluation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(evaluation)
    (tmp_path / "sample.json").write_bytes((FIXTURES / "key-full-rtp.json").read_bytes())
    other = reply("greeting")
    other["model"] = "another-text-model"
    monkeypatch.setattr(runtime, "_complete", Script(reply(calls=[invoke("get_call_stages", {"call_id":"fixture-1"}, "stage")]), other))
    assert not await evaluation.evaluate(tmp_path)
    assert "model changed" in capsys.readouterr().out.lower()


@pytest.mark.asyncio
async def test_call_context_requires_selected_stage_evidence_but_general_question_does_not(fixture_call, monkeypatch):
    from assistant import runtime
    monkeypatch.setattr(runtime, "_complete", AsyncMock(return_value=reply("The greeting succeeded.")))
    answer = await runtime.ask(READER,"Explain this call",call_id="synthetic")
    assert answer.model is None and answer.evidence == explain(fixture_call)["evidence"]
    assert answer.tool_trace[0].name == "get_call_stages"
    general = await runtime.ask(READER,"What can you help with?")
    assert general.model is not None and not general.tool_trace


@pytest.mark.asyncio
async def test_every_tool_handoff_uses_first_engine_binding_and_rejects_an_unbound_engine(monkeypatch):
    from assistant import runtime
    first = reply(calls=[invoke("call_stats", {}, "read")])
    first["model_binding"] = "1" * 64
    final = reply("Observed.")
    final["model_binding"] = first["model_binding"]
    script = Script(first, final)
    monkeypatch.setattr(runtime, "_complete", script)
    tool = AsyncMock(return_value={"total":2})
    monkeypatch.setattr(runtime, "call_tool", tool)
    result = await runtime.ask(READER,"How many calls?")
    assert result.text == "Observed."
    assert [request["model_binding"] for request in script.requests] == ["auto", "1" * 64]
    tool.reset_mock()
    del first["model_binding"]
    script = Script(first,final)
    monkeypatch.setattr(runtime, "_complete", script)
    result = await runtime.ask(READER,"How many calls?")
    assert result.model is None and len(script.requests) == 1
    tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_ask_route_disconnect_stops_current_completion_or_tool(monkeypatch):
    import asyncio
    from fastapi import FastAPI
    from api.assistant import ask_router
    from assistant import runtime
    from services.principal import get_principal

    app = FastAPI()
    app.include_router(ask_router)
    app.dependency_overrides[get_principal] = lambda: READER
    for phase in ("model","tool"):
        started, stopped = asyncio.Event(), asyncio.Event()
        calls_made=[]
        async def wait():
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()
        async def complete(*_):
            calls_made.append("model")
            if phase == "model": return await wait()
            return {**reply(calls=[invoke("call_stats", {}, "r")]), "model_binding":"2"*64}
        async def tool(*_):
            calls_made.append("tool")
            return await wait()
        monkeypatch.setattr(runtime,"_complete",complete)
        monkeypatch.setattr(runtime,"call_tool",tool)
        messages = asyncio.Queue()
        await messages.put({"type":"http.request","body":b'{"question":"How many calls?"}',"more_body":False})
        path = "/api/assistant/ask"
        scope = {"type":"http","asgi":{"version":"3.0"},"method":"POST","scheme":"http","path":path,
                 "root_path":"","raw_path":path.encode(),"query_string":b"","headers":[(b"content-type",b"application/json")],
                 "server":("test",80),"client":("test",1),"http_version":"1.1"}
        task = asyncio.create_task(app(scope,messages.get,AsyncMock()))
        try:
            await asyncio.wait_for(started.wait(),1)
            await messages.put({"type":"http.disconnect"})
            await asyncio.wait_for(stopped.wait(),1)
            await asyncio.wait_for(task,1)
            assert calls_made == (["model"] if phase == "model" else ["model","tool"])
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)


def test_ask_route_rejects_whitespace_and_strips_valid_input(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import assistant
    from services.principal import get_principal
    app=FastAPI()
    app.include_router(assistant.ask_router)
    app.dependency_overrides[get_principal]=lambda: READER
    ask=AsyncMock(return_value=assistant.Answer(text="Observed"))
    monkeypatch.setattr(assistant,"ask",ask)
    with TestClient(app) as client:
        assert client.post("/api/assistant/ask",json={"question":"  "}).status_code == 422
        ask.assert_not_awaited()
        assert client.post("/api/assistant/ask",json={"question":"  Hello?  "}).status_code == 200
    ask.assert_awaited_once_with(READER, "Hello?",call_id=None)


@pytest.mark.asyncio
async def test_selected_call_limit_returns_all_recorded_stages_and_provider_disclosure(fixture_call, monkeypatch):
    from assistant import runtime
    script = Script(*[reply(calls=[invoke("get_call", {"call_id": "synthetic"}, f"r{n}")]) for n in range(6)])
    monkeypatch.setattr(runtime, "_complete", script)
    answer = await runtime.ask(READER, "Explain", call_id="synthetic")
    assert answer.failing_stage == explain(fixture_call)["failing_stage"] and len(answer.stages) == 9
    assert answer.evidence == explain(fixture_call)["evidence"]
    assert answer.commentary is None and answer.model is None
    assert "Call data was sent to fixture_llm" in answer.disclosure


@pytest.mark.asyncio
async def test_contradictory_model_and_refusal_never_replace_recorded_finding(fixture_call, monkeypatch):
    from assistant import runtime
    for text in ("The failing stage was transfer.", "I cannot answer this question.", ""):
        script = Script(reply(calls=[invoke("get_call_stages", {"call_id":"synthetic"}, "s")]), reply(text))
        monkeypatch.setattr(runtime, "_complete", script)
        answer = await runtime.ask(READER, "Explain", call_id="synthetic")
        assert answer.failing_stage == explain(fixture_call)["failing_stage"]
        assert len(answer.stages) == 9 and answer.commentary is None and text not in (answer.text,) and answer.model is None
        assert "fixture_llm" in answer.disclosure
        if "transfer" in text:
            assert "inconsistent" in answer.disclosure
        assert 'failing_stage' in script.requests[0]["messages"][0]["content"]


@pytest.mark.asyncio
async def test_selected_call_cannot_choose_another_comparison_or_enumerate_other_calls(fixture_call, monkeypatch):
    from assistant import runtime
    script = Script(reply(calls=[invoke("compare_calls", {"call_id":"synthetic","other":"unrelated"}, "a"),
                                      invoke("list_calls", {}, "b")]), reply("No other calls were read."))
    monkeypatch.setattr(runtime, "_complete", script)
    reader = AsyncMock(wraps=runtime.call_tool)
    monkeypatch.setattr(runtime, "call_tool", reader)
    await runtime.ask(READER, "Explain", call_id="synthetic")
    assert all(call.args[1] == "get_call_stages" for call in reader.await_args_list)
    assert "list_calls" not in {s["function"]["name"] for s in script.requests[0]["tools"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(("delivery","reported"), [("confirmed","Call data was sent"), ("none","No model was used"), ("unknown","could not be confirmed")])
async def test_first_engine_failure_discloses_only_confirmed_provider_delivery(fixture_call, monkeypatch, delivery, reported):
    from assistant import runtime
    monkeypatch.setattr(runtime, "_complete", AsyncMock(side_effect=runtime.CompletionUnavailable(delivery)))
    result = await runtime.ask(READER, "Explain", call_id="synthetic")
    assert reported in result.disclosure and len(result.stages) == 9


@pytest.mark.asyncio
async def test_no_failure_finding_discards_a_model_that_blames_the_greeting(monkeypatch):
    from assistant import runtime
    from src.core.call_stages import STAGES
    evidence = {"found":True,"stages":[{"name":stage,"status":"ok"} for stage in STAGES],
                "explain":{"failing_stage":None,"evidence":["Observed call completion."],"not_observed":[],"next_step":"Review the recorded events."}}
    monkeypatch.setattr(runtime, "call_tool", AsyncMock(return_value=evidence))
    monkeypatch.setattr(runtime, "_complete", Script(reply("The failing stage was greeting.")))
    answer = await runtime.ask(READER, "Explain", call_id="synthetic")
    assert answer.failing_stage is None and len(answer.stages) == 9
    assert answer.commentary is None and "inconsistent" in answer.disclosure
    assert "no failing stage" in answer.text


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["off", "limited", "unavailable", "open-failed"])
async def test_selected_call_always_has_its_builtin_explanation(fixture_call, monkeypatch, tmp_path, mode):
    import sqlite3
    from assistant import runtime
    from assistant.limits import AskLimits

    principal = FakePrincipal("calls.read")
    principal.id = "explain-review"
    quota = AskLimits(tmp_path / "usage.db", per_user=1)
    if mode == "limited":
        quota.release(quota.acquire(principal.id))
    elif mode == "unavailable":
        def unavailable(_account):
            raise sqlite3.OperationalError("Synthetic database error")
        monkeypatch.setattr(quota, "acquire", unavailable)

    def budget():
        if mode == "off":
            pytest.fail("A local explanation touched the model budget")
        if mode == "open-failed":
            raise OSError("Synthetic state directory error")
        return quota

    monkeypatch.setattr(runtime, "AskLimits", budget)
    monkeypatch.setattr(runtime, "settings", lambda: {"enabled":mode != "off", "provider":"fixture_llm"})
    complete = AsyncMock()
    monkeypatch.setattr(runtime, "_complete", complete)
    for _ in range(21 if mode == "off" else 1):
        answer = await runtime.ask(principal, "Explain this call", call_id="synthetic")
        assert answer.failing_stage == explain(fixture_call)["failing_stage"]
        assert len(answer.stages) == 9 and answer.evidence and answer.model is None
        assert "No model was used" in answer.disclosure
        if mode != "off":
            assert "built-in explanation" in answer.disclosure
    complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_initial_model_prompt_carries_only_observed_stage_times(fixture_call, monkeypatch):
    from assistant import runtime
    script = Script(reply("The greeting failed."))
    monkeypatch.setattr(runtime, "_complete", script)
    answer = await runtime.ask(FakePrincipal("calls.read"), "Explain", call_id="synthetic")
    system = script.requests[0]["messages"][0]["content"]
    finding = json.loads(system.split("consistent with it: ", 1)[1])
    assert finding["stages"] == [{"name":stage.name, "status":stage.status, "at_ms":stage.at_ms} for stage in answer.stages]
    assert any(stage.at_ms is not None for stage in answer.stages)


@pytest.mark.asyncio
async def test_release_error_keeps_completed_call_explanation(fixture_call, monkeypatch):
    import sqlite3
    from assistant import runtime
    from unittest.mock import Mock

    quota = Mock()
    quota.acquire.return_value = "slot"
    quota.release.side_effect = sqlite3.OperationalError("Synthetic release failure")
    monkeypatch.setattr(runtime, "AskLimits", lambda: quota)
    monkeypatch.setattr(runtime, "_complete", Script(reply("The greeting failed.")))
    answer = await runtime.ask(FakePrincipal("calls.read"), "Explain", call_id="synthetic")
    assert answer.failing_stage == explain(fixture_call)["failing_stage"]
    assert len(answer.stages) == 9
    quota.release.assert_called_once_with("slot")


@pytest.mark.asyncio
@pytest.mark.parametrize(("command", "question", "expected"), [
    ("queue show Reception", "How is the queue doing?", False),
    ("queue show Reception", "Check the Reception queue.", True),
    ("queue show Reception", "Check reception.", False),
    ("queue show Reception", "Check Reception-East.", False),
    ("queue show Reception", "Please check Reception.", True),
    ("module show like chan_Test-2.so", "Which modules are loaded?", False),
    ("module show like chan_Test-2.so", "Check chan_Test-2.so.", True),
    ("module show like chan_Test-2.so", "Check chan_Test-2.so.disabled.", False),
    ("module show like res_pjsip.so", "Is the PJSIP module running?", True),
])
async def test_named_pbx_read_target_must_come_from_operator_words(monkeypatch, command, question, expected):
    from assistant import runtime

    requested = invoke("pbx_curated_read", {"command": command}, "display")
    monkeypatch.setattr(runtime, "_complete", Script(reply(calls=[requested]), reply("The queue check completed.")))
    execute = AsyncMock(return_value={"coverage": "known", "data": {"queued_callers": 1}})
    monkeypatch.setattr(runtime, "call_tool", execute)
    person = Principal("user", "fixture-user", "operator", frozenset({"config.read", "calls.read"}), False)
    answer = await runtime.ask(person, question)
    assert execute.await_count == int(expected)
    if not expected:
        assert "exact" in answer.text.lower() and "queue" in answer.text.lower()


@pytest.mark.asyncio
async def test_pbx_read_cannot_reuse_a_name_from_tool_output(monkeypatch):
    from assistant import runtime

    fixed = invoke("pbx_curated_read", {"command": "queue show"}, "inventory")
    selected = invoke("pbx_curated_read", {"command": "queue show Reception"}, "named")
    model = Script(reply(calls=[fixed]), reply(calls=[selected]), reply("The check completed."))
    monkeypatch.setattr(runtime, "_complete", model)
    execute = AsyncMock(return_value={"coverage": "known", "data": {"name": "Reception"}})
    monkeypatch.setattr(runtime, "call_tool", execute)
    person = Principal("user", "fixture-user", "operator", frozenset({"config.read", "calls.read"}), False)
    answer = await runtime.ask(person, "Show queue status.")
    execute.assert_awaited_once_with(person, fixed["name"], fixed["arguments"])
    assert [(step.name, step.ok) for step in answer.tool_trace] == [(fixed["name"], True), (selected["name"], False)]
    assert "exact" in answer.text.lower()
