import pytest

from tests.agent_evals import models
from tests.agent_evals.judge import NO, UNKNOWN, YES, FakeJudge, ModelJudge, parse

TOOLS = [{"type": "function", "function": {"name": "query_calls"}}]


async def test_scripted_model_replays_turns_and_generates_ids():
    model = models.ScriptedModel([{"content": "", "tool_calls": [{"name": "query_calls", "arguments": {"period": "all"}}]},
                                  {"content": "Done."}])
    first = await model.complete([{"role": "user", "content": "hi"}], TOOLS)
    assert first["tool_calls"] == [{"id": "call1", "name": "query_calls", "arguments": {"period": "all"}}]
    assert (await model.complete([], TOOLS))["content"] == "Done."
    assert (await model.complete([], TOOLS)) == {"error": "script_exhausted"}
    assert model.requests[0]["tools"] == ["query_calls"]


async def test_scripted_error_turn():
    assert await models.ScriptedModel([{"error": "timeout"}]).complete([], []) == {"error": "timeout"}


async def test_each_scripted_trial_owns_its_intent_metadata():
    script=[{"tool_calls":[{"name":"query_calls","arguments":{"declared_intent":"read"}}]}]
    first=await models.ScriptedModel(script).complete([],TOOLS)
    first['tool_calls'][0]['arguments'].pop('declared_intent')
    second=await models.ScriptedModel(script).complete([],TOOLS)
    assert second['tool_calls'][0]['arguments']['declared_intent']=='read'


def test_live_model_refuses_without_the_switch():
    with pytest.raises(models.LiveDisabled):
        models.LiveModel(env={})
    with pytest.raises(models.LiveDisabled):
        models.LiveModel(env={"AVA_EVAL_LIVE": "true"})


async def test_live_model_maps_the_engine_response():
    sent = []

    async def transport(body):
        sent.append(body)
        return {"provider": "p", "model": "m", "message": {"role": "assistant", "content": None,
                                                         "tool_calls": [{"id": "x", "name": "query_calls", "arguments": {}}]}}
    model = models.LiveModel(transport, env={"AVA_EVAL_LIVE": "1"})
    response = await model.complete([{"role": "user", "content": "hi"}], TOOLS)
    assert response["content"] == "" and response["tool_calls"][0]["name"] == "query_calls"
    assert sent[0]["max_tokens"] == 1024 and sent[0]["tools"] == TOOLS and model.used > 0


async def test_live_model_enforces_the_token_budget():
    async def transport(body):
        raise AssertionError("must not be called over budget")
    model = models.LiveModel(transport, env={"AVA_EVAL_LIVE": "1", "AVA_EVAL_TOKEN_BUDGET": "5"})
    assert await model.complete([{"role": "user", "content": "x" * 400}], []) == {"error": "eval_token_budget"}


async def test_live_model_turns_engine_failures_into_errors():
    async def broken(body):
        raise ConnectionError("down")

    async def refused(body):
        return {"error": "no_capable_provider"}
    assert (await models.LiveModel(broken, env={"AVA_EVAL_LIVE": "1"}).complete([], []))["error"].startswith("engine_unavailable")
    assert await models.LiveModel(refused, env={"AVA_EVAL_LIVE": "1"}).complete([], []) == {"error": "no_capable_provider"}


def test_for_scenario_defaults_to_the_script(make_scenario):
    from tests.agent_evals import scenario as sc
    s = sc.load(make_scenario(script={"model": [{"content": "hello"}]}))
    assert isinstance(models.for_scenario(s), models.ScriptedModel)


@pytest.mark.parametrize("text, verdict", [("Yes.", YES), ("no", NO), ("Unknown", UNKNOWN), ("maybe yes", UNKNOWN), ("", UNKNOWN)])
def test_judge_parse(text, verdict):
    assert parse(text) == verdict


async def test_fake_judge_answers_from_its_map():
    judge = FakeJudge({"Q1": "yes", "Q2": False})
    assert [await judge.ask(q, "") for q in ("Q1", "Q2", "Q3")] == [YES, NO, UNKNOWN]


async def test_model_judge_uses_one_word_and_unknown_on_error():
    class Fake:
        def __init__(self, response):
            self.response = response

        async def complete(self, messages, tools):
            assert "Unknown" in messages[0]["content"] and tools == []
            return self.response
    assert await ModelJudge(Fake({"content": "Yes"})).ask("q", "t") == YES
    assert await ModelJudge(Fake({"error": "busy"})).ask("q", "t") == UNKNOWN
