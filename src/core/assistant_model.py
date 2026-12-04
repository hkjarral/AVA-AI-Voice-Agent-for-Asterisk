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
import json
import logging
import re
import secrets
from src.core.assistant_providers import _choices, opted_in_provider, qualification_id, select_provider
from uuid import uuid4

import aiohttp
from aiohttp import web


_FAILURE_CODES=frozenset({'busy','no_capable_provider','client_disconnected','invalid_request','timeout','provider_error',
    'discovery_timeout','discovery_connection','discovery_http','discovery_not_listed','discovery_invalid_catalog','discovery_response_error'})


def _failure_info(phase,code,*,status=None,delivery='none'):
    # Never format provider errors, URLs, identities, configuration or request data.
    phase=phase if phase in {'handler','discovery'} else 'unknown'
    code=code if code in _FAILURE_CODES else 'unknown'
    status=status if type(status) is int and 100<=status<=599 else None
    delivery=delivery if delivery in {'none','unknown','confirmed'} else 'unknown'
    logging.getLogger(__name__).info('operator_model_failure phase=%s code=%s status=%s delivery=%s',phase,code,status,delivery)


READ_TOOLS = frozenset({
    "cancel_pending", "self_description",
    "list_calls", "find_contact", "call_stats", "list_active_calls", "get_call", "get_call_stages", "compare_calls",
    "pbx_trunk_status", "pbx_extension_status", "pbx_live_calls", "pbx_diagnose", "pbx_curated_read",
    "get_call_logs", "latency_by_stack", "system_health", "provider_health", "list_agents",
    "get_agent", "effective_settings", "list_changes", "get_change", "search_knowledge",
    # This connector offers only fixed, passive reads.
    "fm_count_extensions", "fm_count_trunks", "fm_list_extensions", "fm_list_trunks",
    "fm_list_ringgroups", "fm_get_ringgroup", "fm_module_status", "frogman_extension_context",
    # Agent phase 1 reads (catalog and primitives); advertised only to a version-2 Core.
    "discover", "ava_read", "query_calls", "search_logs", "query_metrics",
})
# 1 = original reads; 2 = agent primitives; 3 = request-safe cancel/description reads.
ASSISTANT_TOOLS_VERSION = 3
ASSISTANT_TOOLS = READ_TOOLS | {"propose_agent_create", "propose_agent_update", "propose_setting_change"}
_MODEL_TOOLS = ASSISTANT_TOOLS | {"request_action", "prepare_agent_text_update"}
_MAX_BODY = 128 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


class InvalidRequest(ValueError):
    pass


class ProviderError(Exception):
    pass


class PeerDisconnected(Exception):
    pass


async def _read_bounded(stream, limit, error):
    body = bytearray()
    async for chunk in stream.iter_chunked(16384):
        if len(body) + len(chunk) > limit:
            raise error()
        body.extend(chunk)
    return _decode_json(body, error)


def _decode_json(body, error):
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
    if not isinstance(body, dict) or body.keys() - {"messages", "tools", "max_tokens", "model_binding", "provider", "qualification"}:
        raise InvalidRequest()
    provider = body.get("provider")
    if "provider" in body and (not isinstance(provider, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,95}", provider)):
        raise InvalidRequest()
    qualification = body.get("qualification")
    if "qualification" in body and (
        not isinstance(qualification, str) or not re.fullmatch(r"[0-9a-f]{64}", qualification)
    ):
        raise InvalidRequest()
    binding = body.get("model_binding")
    if "model_binding" in body and (
        not isinstance(binding, str) or (binding != "auto" and not re.fullmatch(r"[0-9a-f]{64}", binding))
    ):
        raise InvalidRequest()
    limit = body.get("max_tokens", 1024)
    tools = body.get("tools", [])
    messages = body.get("messages")
    if (type(limit) is not int or not 1 <= limit <= 2000 or not isinstance(tools, list) or len(tools) > len(_MODEL_TOOLS)
            or not isinstance(messages, list) or not 1 <= len(messages) <= 64):
        raise InvalidRequest()
    schemas = {}
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type", "function") != "function":
            raise InvalidRequest()
        fn = tool.get("function", tool)
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or fn["name"] not in _MODEL_TOOLS or fn["name"] in schemas:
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
                # History may cite a known tool that this request no longer offers (a verification
                # round offers reads only); the provider accepts that, so validate against the allowlist.
                parsed = _call(call, _MODEL_TOOLS, incoming=True)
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
    return AssistantTurn(wire, schemas, limit, binding, provider, qualification)


class AssistantTurn(dict):
    """A typed context created by the health endpoint, never by live call routing."""

    def __init__(self, messages, schemas, limit, binding=None, provider=None, qualification=None):
        super().__init__(messages=messages)
        self.schemas = schemas
        self.provider = provider
        self.qualification = qualification
        self.delivery = "none"
        self.operator_profile = None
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

        if self.operator_profile is not None:
            payload["reasoning_effort"] = self.operator_profile["reasoning_effort"]
            payload["service_tier"] = self.operator_profile["service_tier"]
        if self.schemas:
            payload["tools"] = list(self.schemas.values())
        self.delivery = "unknown"
        async with session.post(url, json=payload, headers=headers, allow_redirects=False) as response:
            self.delivery = "confirmed"
            if response.status != 200:
                raise ProviderError()
            doc = await _read_bounded(response.content, _MAX_BODY, ProviderError)
        try:
            message = doc["message"] if ollama else doc["choices"][0]["message"]
            if message.get("refusal"):
                raise ProviderError()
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
        parts = [choice.provider, choice.model, choice.kind, choice.endpoint]
        profile = getattr(choice, "operator_profile", None)
        if profile is not None:
            parts.append(profile)
        identity = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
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

    async def handle(self, engine, request, raw_body):
        if self.in_flight >= 2:
            _failure_info('handler','busy',status=429)
            return web.json_response({"error":"busy"}, status=429)
        self.in_flight += 1
        turn = None
        try:
            async with asyncio.timeout(self.timeout):
                if request.content_type != "application/json":
                    raise InvalidRequest()
                body = _decode_json(raw_body, InvalidRequest)
                try:
                    turn = _validate(body)
                except (ValueError, RecursionError, TypeError):
                    raise InvalidRequest() from None
                result = await self._while_connected(engine, request, turn)
                if result is None:
                    _failure_info('handler','no_capable_provider',status=503,delivery=turn.delivery)
                    return web.json_response({"error":"no_capable_provider"}, status=503)
                choice, reply = result
                response = {"provider": choice.provider, "model": choice.model,
                            "message": {"role": "assistant", "content": reply.text or None, "tool_calls": reply.tool_calls}}
                if choice.operator_profile is not None:
                    response["operator_profile"] = choice.operator_profile
                if turn.binding is not None:
                    response["model_binding"] = self._binding(choice)
                    response["qualification"] = qualification_id(choice.kind, choice.endpoint, choice.provider, choice.model)
                return web.json_response(response)
        except PeerDisconnected:
            _failure_info('handler','client_disconnected',status=499,delivery=turn.delivery if turn else 'none')
            return web.json_response({"error": "client_disconnected"}, status=499)
        except InvalidRequest:
            _failure_info('handler','invalid_request',status=400,delivery=turn.delivery if turn else 'none')
            return web.json_response({"error":"invalid_request"}, status=400)
        except asyncio.TimeoutError:
            _failure_info('handler','timeout',status=504,delivery=turn.delivery if turn else 'none')
            return web.json_response({"error":"timeout"}, status=504, headers={"X-AVA-Delivery": turn.delivery if turn else "none"})
        except Exception:
            _failure_info('handler','provider_error',status=502,delivery=turn.delivery if turn else 'none')
            return web.json_response({"error":"provider_error"}, status=502, headers={"X-AVA-Delivery": turn.delivery if turn else "none"})
        finally:
            self.in_flight -= 1

    async def complete(self, engine, turn):
        from src.pipelines.minimax import MiniMaxLLMAdapter
        from src.pipelines.ollama import OllamaLLMAdapter
        from src.pipelines.openai import OpenAILLMAdapter, _make_http_headers

        expected = {"openai":OpenAILLMAdapter, "minimax":MiniMaxLLMAdapter, "ollama":OllamaLLMAdapter}
        selected = opted_in_provider(getattr(engine.config, "operator_assistant", None))
        if not selected or (turn.provider is not None and turn.provider != selected):
            return None
        for choice in _choices(engine.config):
            if choice.provider != selected:
                continue
            if turn.qualification is not None and turn.qualification != qualification_id(choice.kind, choice.endpoint, choice.provider, choice.model):
                continue
            if turn.binding not in (None, "auto") and not hmac.compare_digest(turn.binding, self._binding(choice)):
                continue
            options = {"chat_model":choice.model, "model":choice.model, "max_tokens":turn.limit,
                       "max_completion_tokens":turn.limit, "tools":list(turn.schemas), "use_realtime":False}
            if choice.operator_profile is not None:
                options["reasoning_effort"] = choice.operator_profile["reasoning_effort"]
            turn.operator_profile = choice.operator_profile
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
                if qualification_id(choice.kind, base, choice.provider, choice.model) != qualification_id(choice.kind, choice.endpoint, choice.provider, choice.model):
                    continue
                headers = None if local else _make_http_headers(merged)
                # Confirm the configured model is actually installed or available to
                # this credential before sending any messages. A listing costs no tokens.
                await component._ensure_session()
                try:
                    async with component._session.get(base + ("/api/tags" if local else "/models"), headers=headers,
                            timeout=aiohttp.ClientTimeout(total=3), allow_redirects=False) as response:
                        if response.status != 200:
                            _failure_info('discovery','discovery_http',status=response.status)
                            continue
                        doc = await _read_bounded(response.content, 512 * 1024, ProviderError)
                    rows = doc.get("models" if local else "data", []) if isinstance(doc, dict) else []
                    if not isinstance(rows, list):
                        _failure_info('discovery','discovery_invalid_catalog')
                        continue
                    if not any(isinstance(row, dict) and row.get("name" if local else "id")
                            in ({choice.model, choice.model+":latest"} if local else {choice.model}) for row in rows):
                        _failure_info('discovery','discovery_not_listed')
                        continue
                except TimeoutError:
                    _failure_info('discovery','discovery_timeout')
                    continue
                except (aiohttp.ClientConnectionError,OSError):
                    _failure_info('discovery','discovery_connection')
                    continue
                except aiohttp.ClientError:
                    _failure_info('discovery','discovery_response_error')
                    continue
                except ProviderError:
                    _failure_info('discovery','discovery_invalid_catalog')
                    continue
                reply = await component.generate("assistant-" + uuid4().hex, "", turn, options)
                return choice, reply
            finally:
                await component.stop()
        return None
