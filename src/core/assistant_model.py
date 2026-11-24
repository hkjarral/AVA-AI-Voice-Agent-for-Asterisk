"""Isolated, bounded operator text completions.

1. Native OpenAI-compatible servers keep tool-capable text inference on the local network.
2. Local Ollama advertises installed models and has an adapter tool-capability check.
3. Hosted OpenAI-compatible adapters share Chat Completions, in OpenAI, Groq, DeepSeek,
   then configured name order.
4. MiniMax has a dedicated Chat Completions adapter that honors the requested output cap.

Telnyx strips the token cap with tools. Local WS and modular Google generate text without
structured tool calls. Realtime voice configurations are never text-model candidates.
"""

import asyncio
import hmac
import ipaddress
import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp
from aiohttp import web


READ_TOOLS = frozenset({
    "list_calls", "call_stats", "list_active_calls", "get_call", "get_call_stages", "compare_calls",
    "get_call_logs", "latency_by_stack", "system_health", "provider_health", "list_agents",
    "get_agent", "effective_settings", "list_changes", "get_change",
})
_MAX_BODY = 128 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class InvalidRequest(ValueError):
    pass


class ProviderError(Exception):
    pass


class PeerDisconnected(Exception):
    pass


@dataclass(frozen=True)
class ProviderChoice:
    provider: str
    model: str
    kind: str
    endpoint: str


def _local(host):
    if host in {"localhost", "host.docker.internal", "host.containers.internal", "ollama"}:
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _choices(config):
    from src.pipelines.ollama import OllamaLLMAdapter

    result = []
    hosted_order = ("openai_llm", "groq_llm", "deepseek_llm")
    for key, settings in config.providers.items():
        if (not isinstance(settings, dict) or not key.endswith("_llm") or settings.get("enabled") is False
                or settings.get("tools_enabled") is False or settings.get("use_realtime")
                or not isinstance(settings.get("capabilities", ["llm"]), (tuple, list))
                or "llm" not in settings.get("capabilities", ["llm"])):
            continue
        kind = settings.get("type")
        if kind not in ("openai", "ollama", "minimax"):
            continue
        model = settings.get("chat_model") or settings.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        endpoint = settings.get("chat_base_url") or settings.get("base_url") or {
            "openai": "https://api.openai.com/v1", "ollama": "http://localhost:11434",
            "minimax": "https://api.minimax.io/v1",
        }[kind]
        try:
            url = urlsplit(endpoint)
            if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
                continue
            local = _local(url.hostname)
        except (ValueError, TypeError):
            continue
        if kind == "ollama":
            if not local or not OllamaLLMAdapter._model_supports_tools(model):
                continue
            priority = 1
        elif kind == "minimax":
            priority = 3
        else:
            if url.hostname == "api.openai.com" and model.startswith("gpt-6.2-"):
                continue
            priority = 0 if local else 2
        result.append((priority, hosted_order.index(key) if key in hosted_order else 3, key, ProviderChoice(key, model, kind, endpoint)))
    return [item[-1] for item in sorted(result)]


def select_provider(config, *, available=None):
    """Select the first eligible configured model, optionally restricted to observed availability."""
    return next((c for c in _choices(config) if available is None or c.provider in available), None)


async def _read_bounded(stream, limit, error):
    body = bytearray()
    async for chunk in stream.iter_chunked(16384):
        if len(body) + len(chunk) > limit:
            raise error()
        body.extend(chunk)
    try:
        result = json.loads(body)
        json.dumps(result, allow_nan=False)
        return result
    except (ValueError, UnicodeError, RecursionError):
        raise error() from None


def _call(call, offered, *, incoming):
    from src.pipelines.base import parse_tool_call_arguments

    error = InvalidRequest if incoming else ProviderError
    if not isinstance(call, dict):
        raise error()
    fn = call.get("function", call)
    if not isinstance(fn, dict) or fn.get("name") not in offered:
        raise error()
    identifier = call.get("id") if incoming else call.get("id") or "call_" + uuid4().hex
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise error()
    raw = fn.get("arguments", {})
    try:
        args = raw if isinstance(raw, dict) else parse_tool_call_arguments(raw)
    except (ValueError, TypeError, RecursionError):
        raise error() from None
    return {"id":identifier, "name":fn["name"], "arguments":args}


def _validate(body):
    if not isinstance(body, dict) or body.keys() - {"messages", "tools", "max_tokens", "model_binding"}:
        raise InvalidRequest()
    binding = body.get("model_binding")
    if "model_binding" in body and (
        not isinstance(binding, str) or (binding != "auto" and not re.fullmatch(r"[0-9a-f]{64}", binding))
    ):
        raise InvalidRequest()
    limit = body.get("max_tokens", 1024)
    tools = body.get("tools", [])
    messages = body.get("messages")
    if (type(limit) is not int or not 1 <= limit <= 2000 or not isinstance(tools, list) or len(tools) > len(READ_TOOLS)
            or not isinstance(messages, list) or not 1 <= len(messages) <= 64):
        raise InvalidRequest()
    schemas = {}
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type", "function") != "function":
            raise InvalidRequest()
        fn = tool.get("function", tool)
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or fn["name"] not in READ_TOOLS or fn["name"] in schemas:
            raise InvalidRequest()
        params = fn.get("parameters")
        if not isinstance(params, dict) or params.get("type") != "object" or not isinstance(fn.get("description", ""), str):
            raise InvalidRequest()
        schemas[fn["name"]] = {"type":"function","function":{"name":fn["name"],"description":fn.get("description",""),"parameters":params}}
    wire = []
    ids = {}
    for msg in messages:
        if not isinstance(msg, dict) or not isinstance(msg.get("role"), str) or msg["role"] not in ("user","system","assistant","tool"):
            raise InvalidRequest()
        role, content = msg["role"], msg.get("content")
        if not isinstance(content, str) and not (role == "assistant" and content is None):
            raise InvalidRequest()
        item = {"role":role,"content":content}
        if role == "assistant":
            calls = msg.get("tool_calls", [])
            if not isinstance(calls, list) or len(calls) > 12 or (not content and not calls):
                raise InvalidRequest()
            for call in calls:
                parsed = _call(call, schemas, incoming=True)
                if parsed["id"] in ids:
                    raise InvalidRequest()
                ids[parsed["id"]] = parsed["name"]
                item.setdefault("tool_calls", []).append({"type":"function","id":parsed["id"],
                    "function":{"name":parsed["name"],"arguments":json.dumps(parsed["arguments"], allow_nan=False)}})
        elif role == "tool":
            identifier = msg.get("tool_call_id")
            if not isinstance(identifier, str) or identifier not in ids:
                raise InvalidRequest()
            item["tool_call_id"] = identifier
        wire.append(item)
    return AssistantTurn(wire, schemas, limit, binding)


class AssistantTurn(dict):
    """A typed context created by the health endpoint, never by live call routing."""

    def __init__(self, messages, schemas, limit, binding=None):
        super().__init__(messages=messages)
        self.schemas = schemas
        self.limit = limit
        self.binding = binding

    def ollama_messages(self):
        result, ids = [], {}
        for message in self["messages"]:
            item = dict(message)
            if item.get("tool_calls"):
                calls = []
                for call in item["tool_calls"]:
                    fn = call["function"]
                    ids[call["id"]] = fn["name"]
                    calls.append({"function":{"name":fn["name"],"arguments":json.loads(fn["arguments"])}})
                item["tool_calls"] = calls
                item["content"] = item["content"] or ""
            if item["role"] == "tool":
                item["tool_name"] = ids[item.pop("tool_call_id")]
            result.append(item)
        return result

    async def send(self, session, url, payload, *, headers=None, ollama=False):
        from src.pipelines.base import LLMResponse

        if self.schemas:
            payload["tools"] = list(self.schemas.values())
        async with session.post(url, json=payload, headers=headers, allow_redirects=False) as response:
            if response.status != 200:
                raise ProviderError()
            doc = await _read_bounded(response.content, _MAX_BODY, ProviderError)
        try:
            message = doc["message"] if ollama else doc["choices"][0]["message"]
            text = message.get("content")
            raw = message.get("tool_calls", [])
            if (not isinstance(text, (str, type(None))) or not isinstance(raw, list) or len(raw) > 12
                    or (not text and not raw)):
                raise ProviderError()
            calls = [_call(call, self.schemas, incoming=False) for call in raw]
            if len({call["id"] for call in calls}) != len(calls):
                raise ProviderError()
            # Do not let a receiver echo transport credentials into an operator response.
            authorization = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
            if authorization and json.dumps(authorization, ensure_ascii=False)[1:-1] in json.dumps([text, calls], ensure_ascii=False):
                raise ProviderError()
            return LLMResponse(text=text or "", tool_calls=calls)
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise ProviderError() from None


class AssistantModel:
    def __init__(self):
        self._binding_key = secrets.token_bytes(32)
        self.timeout = 30
        self.in_flight = 0

    def _binding(self, choice):
        # Stateless across requests. A restart, reload to another endpoint, or model
        # change invalidates the binding without retaining prompts or credentials.
        identity = json.dumps([choice.provider, choice.model, choice.kind, choice.endpoint],
                              ensure_ascii=False, separators=(",", ":")).encode()
        return hmac.digest(self._binding_key, identity, "sha256").hex()

    async def _while_connected(self, engine, request, turn):
        # Other health routes may perform durable writes. Only observe disconnects
        # for this cancellable completion instead of changing the shared AppRunner.
        async def disconnect():
            while request.transport is not None and not request.transport.is_closing():
                await asyncio.sleep(0.1)

        operation = asyncio.create_task(self.complete(engine, turn))
        closed = asyncio.create_task(disconnect())
        try:
            done, _ = await asyncio.wait((operation, closed), return_when=asyncio.FIRST_COMPLETED)
            if closed in done:
                raise PeerDisconnected()
            return operation.result()
        finally:
            for task in (operation, closed):
                task.cancel()
            await asyncio.gather(operation, closed, return_exceptions=True)

    async def handle(self, engine, request):
        if self.in_flight >= 2:
            return web.json_response({"error":"busy"}, status=429)
        self.in_flight += 1
        try:
            async with asyncio.timeout(self.timeout):
                if request.content_type != "application/json":
                    raise InvalidRequest()
                if request.content_length and request.content_length > _MAX_BODY:
                    return web.json_response({"error":"request_too_large"}, status=413)
                body = await _read_bounded(request.content, _MAX_BODY, InvalidRequest)
                try:
                    turn = _validate(body)
                except (ValueError, RecursionError, TypeError):
                    raise InvalidRequest() from None
                result = await self._while_connected(engine, request, turn)
                if result is None:
                    return web.json_response({"error":"no_capable_provider"}, status=503)
                choice, reply = result
                response = {"provider": choice.provider, "model": choice.model,
                            "message": {"role": "assistant", "content": reply.text or None, "tool_calls": reply.tool_calls}}
                if turn.binding is not None:
                    response["model_binding"] = self._binding(choice)
                return web.json_response(response)
        except PeerDisconnected:
            return web.json_response({"error": "client_disconnected"}, status=499)
        except InvalidRequest:
            return web.json_response({"error":"invalid_request"}, status=400)
        except asyncio.TimeoutError:
            return web.json_response({"error":"timeout"}, status=504)
        except Exception:
            return web.json_response({"error":"provider_error"}, status=502)
        finally:
            self.in_flight -= 1

    async def complete(self, engine, turn):
        from src.pipelines.minimax import MiniMaxLLMAdapter
        from src.pipelines.ollama import OllamaLLMAdapter
        from src.pipelines.openai import OpenAILLMAdapter, _make_http_headers

        expected = {"openai":OpenAILLMAdapter, "minimax":MiniMaxLLMAdapter, "ollama":OllamaLLMAdapter}
        for choice in _choices(engine.config):
            if turn.binding not in (None, "auto") and not hmac.compare_digest(turn.binding, self._binding(choice)):
                continue
            options = {"chat_model":choice.model, "model":choice.model, "max_tokens":turn.limit,
                       "max_completion_tokens":turn.limit, "tools":list(turn.schemas), "use_realtime":False}
            endpoint_option = "base_url" if choice.kind == "ollama" else "chat_base_url"
            options[endpoint_option] = choice.endpoint
            component = engine.pipeline_orchestrator._build_component(choice.provider, options)
            if not isinstance(component, expected[choice.kind]):
                continue
            try:
                merged = component._compose_options(options)
                local = choice.kind == "ollama"
                if not local:
                    key = merged.get("api_key")
                    if not key or key in choice.provider or key in choice.model:
                        continue
                base = merged["base_url" if local else "chat_base_url"].rstrip("/")
                headers = None if local else _make_http_headers(merged)
                # Confirm the configured model is actually installed or available to
                # this credential before sending any messages. A listing costs no tokens.
                await component._ensure_session()
                try:
                    async with component._session.get(base + ("/api/tags" if local else "/models"), headers=headers,
                            timeout=aiohttp.ClientTimeout(total=3), allow_redirects=False) as response:
                        if response.status != 200:
                            continue
                        doc = await _read_bounded(response.content, 512 * 1024, ProviderError)
                    rows = doc.get("models" if local else "data", []) if isinstance(doc, dict) else []
                    if not isinstance(rows, list) or not any(isinstance(row, dict) and row.get("name" if local else "id")
                            in ({choice.model, choice.model+":latest"} if local else {choice.model}) for row in rows):
                        continue
                except (aiohttp.ClientError, OSError, ProviderError):
                    continue
                reply = await component.generate("assistant-" + uuid4().hex, "", turn, options)
                return choice, reply
            finally:
                await component.stop()
        return None
