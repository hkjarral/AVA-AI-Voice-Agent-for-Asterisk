import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.testing import FakePrincipal
from assistant.tools import calls
from src.core.call_stages import explain
from src.core.call_history import CallRecord
from datetime import datetime, timezone


READER = FakePrincipal("calls.read")
FIXTURES = Path(__file__).resolve().parents[4] / "tests/fixtures/call_stage_cases"


def reply(text=None, calls=()):
    return {"provider": "fixture_llm", "model": "fixture-text",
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
    assert answer.text == "The greeting failed." and answer.model.model == "fixture-text"
    assert [(entry.name, entry.ok) for entry in answer.tool_trace] == [("get_call", True), ("get_call_stages", True)]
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
    assert answer.model is None and answer.text.startswith("No model was used.")
    assert deterministic["failing_stage"] in answer.text and deterministic["next_step"] in answer.text
    assert answer.evidence == deterministic["evidence"] and answer.not_observed == deterministic["not_observed"]
    plain = await runtime.ask(READER, "Explain")
    assert plain.model is None and "configure" in plain.text.lower()
    assert "private provider" not in (answer.text + plain.text)


@pytest.mark.asyncio
async def test_internal_transport_refuses_redirect_and_uses_only_configured_engine(monkeypatch):
    import httpx
    from api import system
    from assistant import runtime
    requests = []
    def respond(req):
        requests.append(req)
        return httpx.Response(307, headers={"Location": "https://another.invalid"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(runtime.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(system, "_ai_engine_health_urls", lambda path: ["http://engine.invalid" + path])
    monkeypatch.setattr(system, "_get_health_api_token", lambda: "synthetic-transport-token")
    with pytest.raises(runtime.CompletionUnavailable):
        await runtime._complete({"messages": [], "tools": [], "max_tokens": 1})
    assert [str(req.url) for req in requests] == ["http://engine.invalid/assistant/complete"]
    assert requests[0].headers["Authorization"] == "Bearer synthetic-transport-token"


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
    assert "answer transfer | FAIL" in capsys.readouterr().out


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
