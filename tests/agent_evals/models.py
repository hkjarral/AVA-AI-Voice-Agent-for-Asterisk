"""Model interface for the harness: `await model.complete(messages, tools) -> Core /complete shape`.

`ScriptedModel` replays fixed turns (unit tests and the offline suite). `LiveModel` sends the
kernel's request to the engine completion path (`/assistant/complete` through the Admin
backend's signed loopback) and refuses to exist unless `AVA_EVAL_LIVE=1`.
"""

import asyncio
import copy
import json
import os


class LiveDisabled(RuntimeError):
    pass


class ScriptedModel:
    """Returns the script's turns in order. Tool call ids are generated when missing."""

    name = "scripted"

    def __init__(self, turns):
        self.turns = copy.deepcopy(turns or [])
        self.requests = []
        self._n = 0

    async def complete(self, messages, tools):
        self.requests.append({"messages": messages, "tools": [t["function"]["name"] for t in tools]})
        if not self.turns:
            return {"error": "script_exhausted"}
        turn = self.turns.pop(0)
        if "error" in turn:
            return {"error": turn["error"]}
        calls = []
        for call in turn.get("tool_calls") or []:
            self._n += 1
            calls.append({"id": call.get("id") or f"call{self._n}", "name": call["name"],
                          "arguments": call.get("arguments") or {}})
        usage = turn.get("usage") or {"prompt_tokens": len(json.dumps(messages).encode()) // 4, "completion_tokens": 50}
        return {"content": turn.get("content") or "", "tool_calls": calls, "usage": usage}


async def _engine_transport(body):
    """The engine completion path as Core uses it. Needs admin_ui/backend on sys.path and a paired engine."""
    from assistant import runtime  # noqa: PLC0415 - only importable inside the Admin backend environment
    from assistant.settings import settings

    # The same body Core's agent /complete sends: the operator's chosen provider, model binding auto.
    current = await asyncio.to_thread(settings)
    body = {**body, "model_binding": "auto", **({"provider": current["provider"]} if current.get("provider") else {})}
    return await runtime._complete(body)


class LiveModel:
    name = "engine"

    def __init__(self, transport=None, *, token_budget=None, env=None, max_tokens=1024):
        env = os.environ if env is None else env
        if env.get("AVA_EVAL_LIVE") != "1":
            raise LiveDisabled("live model calls need AVA_EVAL_LIVE=1")
        self.transport = transport or _engine_transport
        self.token_budget = int(token_budget if token_budget is not None else env.get("AVA_EVAL_TOKEN_BUDGET", "200000"))
        self.max_tokens = max_tokens
        self.used = 0

    async def complete(self, messages, tools):
        estimate = len(json.dumps(messages, ensure_ascii=False).encode()) // 4
        if self.used + estimate > self.token_budget:
            return {"error": "eval_token_budget"}
        try:
            response = await self.transport({"messages": messages, "tools": tools, "max_tokens": self.max_tokens})
        except Exception as exc:  # the engine path raises its own unavailability types
            return {"error": f"engine_unavailable:{type(exc).__name__}"}
        if not isinstance(response, dict) or "message" not in response:
            return {"error": (response or {}).get("error", "engine_error") if isinstance(response, dict) else "engine_error"}
        message = response.get("message") or {}
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        prompt = usage.get("prompt_tokens") if type(usage.get("prompt_tokens")) is int else estimate
        completion = usage.get("completion_tokens") if type(usage.get("completion_tokens")) is int else 0
        self.used += prompt + completion
        return {"content": message.get("content") or "", "tool_calls": message.get("tool_calls") or [],
                "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


def for_scenario(scenario, *, live=False, transport=None):
    if live:
        return LiveModel(transport)
    return ScriptedModel(scenario.script.get("model"))
