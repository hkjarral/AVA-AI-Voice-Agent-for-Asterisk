"""Isolated Agent text turns. No call transport, tool execution or persistence."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import web
from pydantic import ValidationError

from src.config.provider_instances import is_full_agent_provider, is_modular_provider_key, provider_kind
from src.core.agent_test_schema import MAX_BODY, Saved, TestConversation, TurnError
from src.core.assistant_model import InvalidRequest, _read_bounded
from src.core.assistant_providers import opted_in_provider
from src.core.route_persona import render_persona
from src.core.transport_orchestrator import ContextConfig
from src.tools.base import ToolPhase


@dataclass(frozen=True)
class ModelPath:
    provider: str
    model: str
    kind: str
    mode: str
    options: dict


_KINDS = {"openai", "ollama", "minimax", "telnyx", "google", "local"}


def _path(config, key, options, mode):
    providers = config.providers
    raw = providers.get(key)
    if raw is None:
        raw = providers.get(key.rsplit("_", 1)[0])
    if not isinstance(raw, dict) or raw.get("enabled") is False or not key.endswith("_llm"):
        return None
    kind = raw.get("type") or key.rsplit("_", 1)[0]
    if kind in {"llm", "modular"}:
        kind = key.rsplit("_", 1)[0]
    kind = {"telenyx": "telnyx"}.get(kind, kind)
    if kind not in _KINDS:
        return None
    if kind in {"openai", "telnyx", "minimax"} and not raw.get("api_key"):
        return None
    if kind == "google" and not any(
        (
            raw.get("api_key"),
            raw.get("credentials_path"),
            os.getenv("GOOGLE_API_KEY"),
            os.getenv("GOOGLE_APPLICATION_CREDENTIALS"),
        )
    ):
        return None
    if raw.get("use_realtime") or options.get("use_realtime"):
        return None
    merged = {**raw, **options}
    for key_name in ("chat_base_url", "llm_base_url", "base_url", "ws_url"):
        if merged.get(key_name):
            target = urlsplit(merged[key_name])
            if target.username or target.password or target.query or target.fragment:
                return None
    model = merged.get("chat_model") or merged.get("model") or merged.get("llm_model")
    if not model and kind == "ollama":
        model = "llama3.2"
    if not model:
        from src.config import (
            GoogleProviderConfig,
            MiniMaxLLMProviderConfig,
            OpenAIProviderConfig,
            TelnyxLLMProviderConfig,
        )

        klass = {
            "openai": OpenAIProviderConfig,
            "google": GoogleProviderConfig,
            "minimax": MiniMaxLLMProviderConfig,
            "telnyx": TelnyxLLMProviderConfig,
        }.get(kind)
        if klass:
            field = "llm_model" if kind == "google" else "chat_model"
            default = klass.model_fields.get(field)
            model = default.default if default is not None else None
    if not isinstance(model, str) or not model.strip():
        if kind != "local":
            return None
        model = "Local AI server"
    return ModelPath(key, model, kind, mode, options)


def _model_path(config, provider, pipeline):
    if pipeline:
        entry = config.pipelines[pipeline]
        path = _path(config, entry.llm, (entry.options or {}).get("llm") or {}, "native_text")
        if path:
            return path
    else:
        block = config.providers[provider]
        kind = provider_kind(provider, block)
        # A compatible wire format is insufficient evidence of vendor identity.
        vendors = {
            "openai_realtime": ("openai", "api.openai.com"),
            "grok": ("openai", "api.x.ai"),
            "google_live": ("google", "generativelanguage.googleapis.com"),
        }
        if kind == "local":
            # Keep a named Local Agent on its configured Local AI Server.
            transport = {key: block[key] for key in ("ws_url", "auth_token") if block.get(key)}
            return ModelPath(
                "local_llm", block.get("llm_model") or "Local AI server", "local", "native_text", transport
            )
        if kind in vendors:
            vendor, host = vendors[kind]
            for key, raw in config.providers.items():
                choice = _path(config, key, {}, "native_text")
                if not choice or choice.kind != vendor:
                    continue
                endpoint = raw.get("chat_base_url") or raw.get("llm_base_url") or raw.get("base_url")
                default = "api.openai.com" if vendor == "openai" else "generativelanguage.googleapis.com"
                url = urlsplit(endpoint or "https://" + default)
                if (
                    url.scheme == "https"
                    and url.hostname == host
                    and url.port in (None, 443)
                    and not url.username
                    and not url.password
                    and not url.query
                    and not url.fragment
                ):
                    return choice
    fallback = opted_in_provider(config.operator_assistant)
    if fallback:
        from src.core.assistant_providers import _choices

        if any(c.provider == fallback for c in _choices(config)):
            return _path(config, fallback, {}, "stand_in")
    return None


def _resolve(engine, req):
    config = engine.config
    if isinstance(req.agent, Saved):
        name = req.agent.slug
        context = engine.transport_orchestrator.get_context_config(name, "ai_agent")
        if not context:
            raise TurnError("unknown_agent")
    else:
        draft = req.agent.draft
        name = draft.display_name
        if draft.engine not in config.pipelines and draft.engine not in config.providers:
            raise TurnError("invalid_request")
        context = ContextConfig(
            agent_slug=name,
            greeting=draft.greeting,
            prompt=draft.prompt,
            tools=draft.tools,
            voice=draft.voice,
            provider=None if draft.engine in config.pipelines else draft.engine,
            pipeline=draft.engine if draft.engine in config.pipelines else None,
            tool_configs=draft.advanced.tool_configs,
            hangup_policy=draft.advanced.hangup_policy,
            in_call_http_tools=draft.advanced.in_call_http_tools,
            disable_global_in_call_tools=draft.advanced.disable_global_in_call_tools,
        )
    from src.core.transport_orchestrator import selected_provider, use_default_pipeline
    from src.pipelines.orchestrator import selected_pipeline_name

    registered = {
        key
        for key, block in config.providers.items()
        if isinstance(block, dict)
        and block.get("enabled", True)
        and not is_modular_provider_key(key)
        and is_full_agent_provider(key, block)
    }
    override = req.route.value if req.route else None
    if override and req.route.selector == "provider" and override not in registered:
        raise TurnError("invalid_request")
    if (
        override
        and req.route.selector == "pipeline"
        and (override not in config.pipelines or override in registered)
    ):
        raise TurnError("invalid_request")
    selected = selected_provider(override, context, config.default_provider, config.default_provider)
    provider = selected if selected in registered else config.default_provider
    requested = (None if override in registered else override) if override else context.pipeline
    if requested and requested not in config.pipelines:
        raise TurnError("invalid_request")
    pipeline = (
        selected_pipeline_name(requested, config.active_pipeline, config.pipelines)
        if use_default_pipeline(requested, provider, registered)
        else None
    )
    if not pipeline and provider not in registered:
        raise TurnError("invalid_request")
    return context, name, None if pipeline else provider, pipeline


def _credentials(config):
    values = set()

    def visit(data):
        if isinstance(data, dict):
            for name, value in data.items():
                name = str(name).lower()
                if isinstance(value, str) and value:
                    if name.endswith(("_key_env", "_token_env", "_password_env")):
                        value = os.environ.get(value)
                        if value:
                            values.add(value)
                    elif name in {"authorization", "key", "password", "token"} or name.endswith(
                        ("_token", "_key", "_secret", "_password")
                    ):
                        values.add(value)
                        if name == "authorization" and value.lower().startswith("bearer "):
                            values.add(value[7:])
                elif isinstance(value, (dict, list)):
                    visit(value)
        elif isinstance(data, list):
            for value in data:
                visit(value)

    visit(config.providers)
    return values


def _no_reflections(value, private):
    if isinstance(value, str):
        if any(secret in value for secret in private):
            raise TurnError("provider_error")
    elif isinstance(value, dict):
        for key, item in value.items():
            _no_reflections(key, private)
            _no_reflections(item, private)
    elif isinstance(value, list):
        for item in value:
            _no_reflections(item, private)


def _tool_definitions(engine, context):
    # Read the current generation. Live-call binding also attaches notification
    # state and a summary generator; a typed test only needs tool definitions.
    registry = engine._tool_registry_for_session(None)
    generation = getattr(engine, "_tool_generation", None)
    inline = context.in_call_http_tools or []
    if generation is not None:
        effective = generation.for_agent(context.tool_configs)
        if isinstance(inline, dict) and inline:
            registry = registry.clone()
            registry.initialize_in_call_http_tools_from_config(
                inline,
                cache_key="typed-test",
                reserved_tool_names=(effective.config.get("tools") or {}).keys(),
            )
    names = list(context.tools or []) + list(inline)
    disabled = context.disable_global_in_call_tools or []
    if disabled is True:
        disabled = [
            tool.definition.name
            for tool in registry.get_tools_for_context(ToolPhase.IN_CALL)
            if tool.definition.is_global
        ]
    tools = registry.get_tools_for_context(ToolPhase.IN_CALL, names, disabled)
    return {tool.definition.name: tool.definition.to_openai_schema() for tool in tools}


class AgentTestTurns:
    def __init__(self, *, timeout=30):
        self.in_flight = 0
        self.timeout = timeout

    @asynccontextmanager
    async def _slot(self):
        if self.in_flight >= 2:
            raise TurnError("busy")
        self.in_flight += 1
        try:
            async with asyncio.timeout(self.timeout):
                yield
        except TimeoutError:
            raise TurnError("timeout") from None
        except TurnError:
            raise
        except Exception:
            raise TurnError("provider_error") from None
        finally:
            self.in_flight -= 1

    async def run(self, engine, body):
        async with self._slot():
            return await self._validated(engine, body)

    async def _validated(self, engine, body):
        try:
            request = TestConversation.model_validate(body)
        except (ValidationError, RecursionError):
            raise TurnError("invalid_request") from None
        return await self._run(engine, request)

    async def _run(self, engine, req):
        started = perf_counter()
        private = _credentials(engine.config)
        _no_reflections(req.model_dump(), private)
        ctx, name, provider, pipeline = await asyncio.to_thread(_resolve, engine, req)
        path = _model_path(engine.config, provider, pipeline)
        resolved = perf_counter()
        session = SimpleNamespace(
            call_id="typed-" + uuid4().hex,
            context_name=name,
            caller_name=req.caller.name if req.caller else None,
            caller_number=req.caller.number if req.caller else None,
        )
        persona = render_persona(
            engine.config, ctx, provider, pipeline, session, instant=datetime.now(timezone.utc).astimezone()
        )
        rendered = perf_counter()
        result = {
            "reply": "",
            "would_call": [],
            "notes": [],
            "engine": {
                "provider": path.provider if path else provider or pipeline,
                "model": path.model if path else None,
                "mode": path.mode if path else "native_text",
            },
        }
        if path and path.mode == "stand_in":
            result["notes"].append(
                f"{path.provider} / {path.model} is a stand-in. Timing and wording will differ on a real call."
            )
        elif provider and path and path.provider != provider:
            result["notes"].append("This route uses a text adapter from the same provider.")
        model_seconds = 0.0
        if not req.messages:
            result["greeting"] = persona.greeting
        else:
            if not path:
                raise TurnError("no_text_path")
            schemas = _tool_definitions(engine, ctx)
            messages = [{"role": "system", "content": persona.prompt}] if persona.prompt else []
            messages.extend(m.model_dump() for m in req.messages)
            _no_reflections([messages, schemas], private)
            began = perf_counter()
            first = await self.complete(engine, path, messages, schemas)
            model_seconds += perf_counter() - began
            _no_reflections([first.text, first.tool_calls], private)
            if first.tool_calls:
                calls = first.tool_calls
                if len(calls) > 12 or any(c["name"] not in schemas for c in calls):
                    raise TurnError("provider_error")
                result["would_call"] = [{"tool": c["name"], "arguments": c["arguments"]} for c in calls]
                messages.append(
                    {
                        "role": "assistant",
                        "content": first.text or None,
                        "tool_calls": [
                            {
                                "type": "function",
                                "id": c["id"],
                                "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])},
                            }
                            for c in calls
                        ],
                    }
                )
                if "_google_parts" in first.metadata:
                    messages[-1]["_google_parts"] = first.metadata["_google_parts"]
                messages.extend(
                    {
                        "role": "tool",
                        "tool_call_id": c["id"],
                        "content": "tool not executed in a typed test",
                    }
                    for c in calls
                )
                began = perf_counter()
                first = await self.complete(engine, path, messages, {})
                model_seconds += perf_counter() - began
                if first.tool_calls:
                    raise TurnError("provider_error")
            if not first.text:
                raise TurnError("provider_error")
            result["reply"] = first.text
        _no_reflections(result, private)
        if len(json.dumps(result, allow_nan=False).encode()) > MAX_BODY - 1024:
            raise TurnError("provider_error")
        total = round((perf_counter() - started) * 1000)
        resolve_ms = round((resolved - started) * 1000)
        render_ms = round((rendered - started) * 1000) - resolve_ms
        model_ms = min(round(model_seconds * 1000), total - resolve_ms - render_ms)
        timing = (
            ("resolve", resolve_ms, "Agent and route"),
            ("render", render_ms, "Caller template"),
            ("model", model_ms, "Text generation" if req.messages else "No model request"),
            ("tools", total - resolve_ms - render_ms - model_ms, "Definitions and simulated results"),
        )
        result["trace"] = [{"step": step, "ms": ms, "detail": detail} for step, ms, detail in timing]
        result["total_ms"] = total
        return result

    async def complete(self, engine, path, messages, schemas):
        from src.core.agent_test_adapters import generate

        return await generate(engine, path, messages, schemas)

    async def handle(self, engine, request):
        async def disconnected():
            while request.transport is not None and not request.transport.is_closing():
                await asyncio.sleep(0.1)

        try:
            async with self._slot():
                if request.content_type != "application/json":
                    raise TurnError("invalid_request")
                if request.content_length and request.content_length > MAX_BODY:
                    raise TurnError("request_too_large")
                try:
                    body = await _read_bounded(request.content, MAX_BODY, InvalidRequest)
                except InvalidRequest:
                    raise TurnError("invalid_request") from None
                operation = asyncio.create_task(self._validated(engine, body))
                closed = asyncio.create_task(disconnected())
                try:
                    done, _ = await asyncio.wait((operation, closed), return_when=asyncio.FIRST_COMPLETED)
                    if closed in done:
                        raise TurnError("client_disconnected")
                    return web.json_response(operation.result())
                finally:
                    for task in (operation, closed):
                        task.cancel()
                    await asyncio.gather(operation, closed, return_exceptions=True)
        except TurnError as error:
            return web.json_response({"error": error.code, "reason": error.reason}, status=error.status)
