import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.pipelines.ollama import OllamaLLMAdapter


def _history(turns, system=True):
    """Build synthetic completed conversation turns with an optional system prompt."""
    messages = [{"role": "system", "content": "You are a phone agent."}] if system else []
    for i in range(turns):
        messages.append({"role": "user", "content": f"u{i}"})
        messages.append({"role": "assistant", "content": f"a{i}"})
    return messages


def test_short_history_is_sent_unchanged():
    messages = _history(3)

    assert OllamaLLMAdapter._recent_messages(messages) == messages


def test_long_history_keeps_system_prompt_and_latest_messages():
    messages = _history(8)

    recent = OllamaLLMAdapter._recent_messages(messages)

    assert len(recent) == 10
    assert recent[0] == {"role": "system", "content": "You are a phone agent."}
    assert recent[1:] == messages[-9:]


def test_long_history_without_system_prompt_keeps_latest_messages():
    messages = _history(8, system=False)

    assert OllamaLLMAdapter._recent_messages(messages) == messages[-10:]


@pytest.mark.asyncio
async def test_generate_preserves_system_prompt_in_long_history_payload():
    """Capture the actual HTTP request so bypassing the trim helper fails this test."""
    adapter = OllamaLLMAdapter(SimpleNamespace())
    await adapter.open_call("long-history", {})
    history = _history(8)
    adapter._sessions["long-history"]["messages"] = copy.deepcopy(history)
    expected_messages = [*history, {"role": "user", "content": "Latest question"}]
    captured = {}
    response = SimpleNamespace(
        status=200,
        json=AsyncMock(return_value={"message": {"content": "Latest answer"}}),
    )

    def post(url, **kwargs):
        # Snapshot before generate appends the assistant reply to session history.
        captured["url"] = url
        captured["payload"] = copy.deepcopy(kwargs["json"])
        return MagicMock(
            __aenter__=AsyncMock(return_value=response),
            __aexit__=AsyncMock(return_value=None),
        )

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    try:
        result = await adapter.generate("long-history", "Latest question", {}, {})

        assert captured["url"].endswith("/api/chat")
        sent = captured["payload"]["messages"]
        assert len(sent) == 10
        assert sent[0] == history[0]
        assert sent[1:] == expected_messages[-9:]
        assert result.text == "Latest answer"
    finally:
        await adapter.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options,context,expected_prompt",
    [
        ({"system_prompt": "Call instructions"}, {}, "Call instructions"),
        ({}, {"system_prompt": "Legacy instructions"}, "Legacy instructions"),
        (
            {"system_prompt": "Call instructions"},
            {"system_prompt": "Legacy instructions"},
            "Call instructions",
        ),
    ],
)
async def test_generate_initializes_and_retains_resolved_prompt(options, context, expected_prompt):
    """An empty live-call session must receive its prompt before history is trimmed."""
    adapter = OllamaLLMAdapter(SimpleNamespace())
    captured = []
    response = SimpleNamespace(
        status=200,
        json=AsyncMock(return_value={"message": {"content": "Answer"}}),
    )

    def post(url, **kwargs):
        captured.append(copy.deepcopy(kwargs["json"]["messages"]))
        return MagicMock(
            __aenter__=AsyncMock(return_value=response),
            __aexit__=AsyncMock(return_value=None),
        )

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    try:
        for turn in range(8):
            result = await adapter.generate("new-call", f"Question {turn}", context, options)
            assert result.text == "Answer"
            assert captured[-1][0] == {"role": "system", "content": expected_prompt}
            assert captured[-1][-1] == {"role": "user", "content": f"Question {turn}"}
            assert len(captured[-1]) <= 10
        assert len(captured[-1]) == 10
    finally:
        await adapter.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_reply", ["", "Checking the next step."])
async def test_full_tool_chain_retains_caller_and_every_result_with_replayed_history(tool_reply):
    """The last, tools-disabled continuation still needs the question and all four results."""
    adapter = OllamaLLMAdapter(SimpleNamespace())
    sent = []
    response = SimpleNamespace(
        status=200,
        json=AsyncMock(return_value={"message": {"content": tool_reply}}),
    )

    def post(url, **kwargs):
        sent.append(copy.deepcopy(kwargs["json"]))
        return MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=None))

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    history = _history(8, system=False)
    question = "Verify my PIN, read my messages, then tell me what needs a reply."
    options = {"system_prompt": "Call instructions", "tools": []}
    try:
        await adapter.generate("chain", question, {"prior_messages": history}, options)
        history.append({"role": "user", "content": question})
        for invocation in ("a1", "b1", "c1", "d1"):
            if tool_reply:
                history.append({"role": "assistant", "content": tool_reply})
            history.extend([
                {"role": "assistant", "content": None, "tool_calls": [{"id": invocation, "type": "function"}]},
                {"role": "tool", "content": f"Result {invocation}", "tool_call_id": invocation},
            ])
            await adapter.generate("chain", "", {"prior_messages": history}, options)

        messages = sent[-1]["messages"]
        assert len(messages) <= 10
        assert messages[0] == {"role": "system", "content": "Call instructions"}
        assert {"role": "user", "content": question} in messages
        for invocation in ("a1", "b1", "c1", "d1"):
            assert sum(f"The tool returned: Result {invocation}" in m["content"] for m in messages) == 1
        assert not any(m["role"] == "assistant" and not m["content"] for m in messages)
        assert "tools" not in sent[-1]
    finally:
        await adapter.stop()


@pytest.mark.asyncio
async def test_repeated_caller_question_remains_the_latest_user_turn():
    adapter = OllamaLLMAdapter(SimpleNamespace())
    sent = []
    response = SimpleNamespace(status=200, json=AsyncMock(return_value={"message": {"content": "Answer"}}))

    def post(url, **kwargs):
        sent.append(copy.deepcopy(kwargs["json"]["messages"]))
        return MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=None))

    adapter._session = SimpleNamespace(closed=False, post=post, close=AsyncMock())
    question = "Please repeat that."
    history = []
    try:
        for _ in range(8):
            await adapter.generate("repeated", question, {"prior_messages": history}, {})
            history.extend([{"role": "user", "content": question}, {"role": "assistant", "content": "Answer"}])
        assert len(sent[-1]) == 10
        assert sent[-1][-1] == {"role": "user", "content": question}
        assert sum(m == {"role": "user", "content": question} for m in sent[-1]) == 5
    finally:
        await adapter.stop()
