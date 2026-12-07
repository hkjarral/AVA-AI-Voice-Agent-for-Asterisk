"""Model listing, quick check and key setup for the operator assistant.

Probes reuse the provider validation controls (URL shape, blocked metadata and
special-use hosts, HTTPS for public hosts, bounded timeouts, no redirects).
Nothing here stores a check result, and no key is logged or returned.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import yaml

from services.provider_validation import (
    OFFICIAL_HOSTS, ProbeTarget, ProviderValidationError, probe_target, validate_target, validate_url_shape,
)
from src.core.assistant_providers import MODEL_ID, _choices, ollama_supports_tools
from src.utils.provider_catalog import provider_catalog

logger = logging.getLogger(__name__)

VENDORS = {
    "openai": ("https://api.openai.com/v1", "OpenAI"),
    "groq": ("https://api.groq.com/openai/v1", "Groq"),
    "deepseek": ("https://api.deepseek.com", "DeepSeek"),
    "openrouter": ("https://openrouter.ai/api/v1", "OpenRouter"),
    "xai": ("https://api.x.ai/v1", "xAI"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "Gemini"),
}
_HOSTS = {
    "api.openai.com": "openai", "api.groq.com": "groq", "api.deepseek.com": "deepseek",
    "openrouter.ai": "openrouter", "api.x.ai": "xai", "generativelanguage.googleapis.com": "gemini",
    "api.minimax.io": "minimax", "api.minimaxi.com": "minimax", "api.telnyx.com": "telnyx",
}
PING = {"type": "function", "function": {
    "name": "ping", "description": "Connection check. Call this tool once.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}}
_MAX_MODELS = 2000
_restart = {"task": None, "started_at": None, "outcome": None}


class ModelsError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def catalog_vendor(entry):
    if entry.get("type") == "ollama":
        return "ollama"
    base = entry.get("chat_base_url") or entry.get("base_url") or VENDORS["openai"][0]
    try:
        return _HOSTS.get((urlsplit(str(base)).hostname or "").lower())
    except ValueError:
        return None


def catalog_models(vendor):
    providers = provider_catalog()["providers"]
    return list(providers.get(vendor, {}).get("models", {}).get("llm", [])) if vendor else []


_NOT_CHAT = ("transcribe", "tts", "whisper", "embed", "realtime", "audio", "image", "dall-e",
             "moderation", "sora", "search", "computer-use", "babbage", "davinci", "nano-banana", "robotics",
             "-live", "omni-")
_OPENAI_CHAT = re.compile(r"(gpt-|chatgpt-|o[0-9])")
_DATED = re.compile(r"(.+)-(?:\d{4}-\d{2}-\d{2}|\d{4})$")


def chat_ids(ids, vendor):
    """Drop speech, image, embedding and other non-chat ids; OpenAI keeps only its chat families."""
    return [model for model in ids if not any(word in model.lower() for word in _NOT_CHAT)
            and (vendor != "openai" or _OPENAI_CHAT.match(model.lower()))]


def _row(model, known, vendor, present):
    entry = known.get(model)
    if vendor == "ollama":
        tools = ollama_supports_tools(model)
    else:
        tools = entry.get("chat_tools", True) if entry else None
    retired = bool(entry and entry.get("status") == "deprecated")
    dated = _DATED.fullmatch(model)
    return {"id": model, "note": entry.get("assistant_note") if entry else None, "tools": tools,
            "deprecated": retired, "retired": retired, "snapshot": bool(dated and dated.group(1) in present)}


def ordered_rows(ids, vendor):
    """Chat models: catalog-known first, then alphabetical; snapshots and retired ids after, for "Show all"."""
    catalog = catalog_models(vendor)
    known = {item["id"]: item for item in catalog}
    present = set(chat_ids(ids, vendor))
    first = [item["id"] for item in catalog if item["id"] in present]
    rows = [_row(model, known, vendor, present) for model in first + sorted(present - set(first))]
    main = [row for row in rows if not (row["snapshot"] or row["retired"])]
    return main + [row for row in rows if row["snapshot"] or row["retired"]], len(rows) - len(main)


def _target(name, entry):
    if entry.get("type") == "ollama":
        base = str(entry.get("base_url") or "http://localhost:11434").strip().rstrip("/")
        validate_url_shape(base)
        return ProbeTarget(url=base + "/api/tags", base_url=base, role="llm", kind="ollama")
    return probe_target(name, {**entry, "capabilities": ["llm"]})


def _headers(target, key):
    if target.kind == "ollama":
        return {}
    no_auth = key.strip().lower() == "not-needed"
    if not key or any(ord(c) < 32 or ord(c) == 127 for c in key) or not key.isascii():
        raise ModelsError("invalid", "The API key for this provider is missing or not valid")
    if no_auth and (urlsplit(target.url).hostname or "").lower() in OFFICIAL_HOSTS:
        raise ModelsError("invalid", "This provider needs an API key")
    return {} if no_auth else {"Authorization": f"Bearer {key}"}


async def _listed(client, name, entry, key):
    """Model ids offered to this key, from one bounded listing request."""
    try:
        target = _target(name, entry)
        await validate_target(target)
    except ProviderValidationError as exc:
        raise ModelsError("invalid", str(exc)) from None
    response = await client.get(target.url, headers=_headers(target, key))
    if 300 <= response.status_code < 400:
        raise ModelsError("invalid", f"The provider returned HTTP {response.status_code}; redirects are disabled")
    if response.status_code in (401, 403):
        raise ModelsError("rejected", "The provider rejected this key")
    if response.status_code != 200:
        raise ModelsError("unreachable", f"The provider returned HTTP {response.status_code}")
    try:
        doc = response.json()
        rows = doc.get("models" if target.kind == "ollama" else "data")
        if not isinstance(rows, list):
            raise ValueError
    except (ValueError, AttributeError):
        raise ModelsError("invalid", "The provider returned an invalid model list") from None
    field = "name" if target.kind == "ollama" else "id"
    ids = [row[field] for row in rows[:_MAX_MODELS] if isinstance(row, dict) and isinstance(row.get(field), str)
           and MODEL_ID.fullmatch(row[field])]
    return target, ids


def _client():
    return httpx.AsyncClient(timeout=10.0, follow_redirects=False)


async def list_models(name, entry, key):
    vendor = catalog_vendor(entry)
    try:
        async with asyncio.timeout(20.0), _client() as client:
            _, ids = await _listed(client, name, entry, key)
        rows, hidden = ordered_rows(ids, vendor)
        return {"provider": name, "source": "local" if vendor == "ollama" else "vendor",
                "models": rows, "hidden_count": hidden, "error": None}
    except ModelsError as exc:
        error = {"code": exc.code, "message": exc.message}
    except (httpx.TimeoutException, TimeoutError, httpx.RequestError):
        error = {"code": "unreachable", "message": "Could not reach the provider"}
    rows, hidden = ordered_rows([item["id"] for item in catalog_models(vendor)], vendor)
    return {"provider": name, "source": "static", "error": error, "models": rows, "hidden_count": hidden}


def _offered(target, ids, model):
    return model in ids or (target.kind == "ollama" and model + ":latest" in ids)


async def is_listed(name, entry, key, model):
    try:
        async with asyncio.timeout(20.0), _client() as client:
            target, ids = await _listed(client, name, entry, key)
    except (ModelsError, httpx.TimeoutException, TimeoutError, httpx.RequestError):
        return False
    return _offered(target, ids, model)


def _failed(code, message, *, listed=False):
    return {"ok": False, "listed": listed, "tool_call": None, "latency_ms": None,
            "error": {"code": code, "message": message}}


async def quick_check(name, entry, key, model):
    """At most two requests: the model listing, then one tool-call completion. Nothing is stored."""
    started = time.monotonic()
    listed = False
    try:
        async with asyncio.timeout(15.0), _client() as client:
            target, ids = await _listed(client, name, entry, key)
            if not _offered(target, ids, model):
                return _failed("not_listed", "This key is not offered that model")
            listed = True
            url = target.base_url + ("/v1/chat/completions" if target.kind == "ollama" else "/chat/completions")
            lowered = model.lower()
            modern = (urlsplit(url).hostname or "").lower() == "api.openai.com" and lowered.startswith(
                ("gpt-5", "gpt-6", "o1", "o3", "o4"))
            payload = {"model": model, "messages": [{"role": "user", "content": "Call the ping tool."}],
                       "tools": [PING], "max_completion_tokens" if modern else "max_tokens": 64}
            if modern and lowered.startswith("gpt-6-luna"):
                payload["reasoning_effort"] = "none"
            response = await client.post(url, headers=_headers(target, key), json=payload)
            if response.status_code in (401, 403):
                return _failed("rejected", "The provider rejected this key", listed=True)
            if response.status_code != 200:
                return _failed("rejected", f"The provider refused the request (HTTP {response.status_code})", listed=True)
            try:
                message = response.json()["choices"][0]["message"]
                calls = message.get("tool_calls") or []
                called = any(isinstance(c, dict) and (c.get("function") or {}).get("name") == "ping" for c in calls)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                called = False
    except ModelsError as exc:
        return _failed(exc.code, exc.message)
    except (httpx.TimeoutException, TimeoutError):
        return _failed("timeout", "The provider did not answer within 15 seconds", listed=listed)
    except httpx.RequestError:
        return _failed("unreachable", "Could not reach the provider", listed=listed)
    if not called:
        return {"ok": False, "listed": True, "tool_call": False, "latency_ms": None,
                "error": {"code": "no_tool_call", "message": "The model answered without calling the tool"}}
    return {"ok": True, "listed": True, "tool_call": True,
            "latency_ms": int((time.monotonic() - started) * 1000), "error": None}


def saved_entry(provider):
    """The merged provider entry and the key the Admin validators would use for it."""
    from api import config
    providers = config._read_merged_config_dict().get("providers") or {}
    entry = providers.get(provider) if isinstance(providers, dict) else None
    if not isinstance(entry, dict):
        return None, ""
    key = "" if entry.get("type") == "ollama" else config._modular_validation_key(provider, entry)
    return entry, key


async def _busy():
    """Calls, sessions or channels in progress; None when the engine cannot confirm it."""
    from api import system
    try:
        data = await system._fetch_ai_engine_sessions_stats()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    counts = [data[k] for k in ("active_calls", "active_sessions", "asterisk_channels") if k in data]
    if not counts or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
        return None
    return max(counts)


async def _run_restart():
    from api import system
    try:
        result = await system.restart_container("ai_engine")
        _restart["outcome"] = "done" if isinstance(result, dict) and result.get("status") == "success" else "failed"
    except Exception:
        logger.warning("Assistant engine restart did not complete")
        _restart["outcome"] = "failed"


def restart_pending():
    task = _restart["task"]
    return task is not None and not task.done()


async def start_engine_restart():
    """Start the existing engine restart only on a confirmed idle engine. Repeat calls never start a second one."""
    if restart_pending():
        return {"required": True, "started": True, "waiting_for_calls": 0, "reason": None}
    busy = await _busy()
    if busy is None:
        return {"required": True, "started": False, "waiting_for_calls": None, "reason": "unavailable"}
    if busy:
        return {"required": True, "started": False, "waiting_for_calls": busy, "reason": "active_calls"}
    _restart.update(started_at=datetime.now(timezone.utc).isoformat(), outcome=None,
                    task=asyncio.create_task(_run_restart()))
    return {"required": True, "started": True, "waiting_for_calls": 0, "reason": None}


def restart_status():
    return {"pending": restart_pending(), "last": {"started_at": _restart["started_at"], "outcome": _restart["outcome"]}}


async def hot_reload():
    from api import system
    try:
        result = await system.reload_ai_engine()
    except Exception:
        logger.warning("Assistant selection saved; engine hot reload did not complete")
        return False
    return result.get("status") == "success"


class NotEligible(Exception):
    pass


def save_selection(enabled, provider, model, *, actor):
    """Write operator_assistant {enabled, provider, model} to the local override with history."""
    from api import config
    import settings
    from services.config_state import file_hash, read_file
    from services.config_writers import write_yaml
    from src.config import AppConfig

    original = read_file(settings.LOCAL_CONFIG_PATH)
    local = config._safe_load_no_duplicates(original.decode()) if original else {}
    local = local or {}
    base = config._read_base_config_dict()
    old = config._deep_merge_dicts(base, local)
    entry = (old.get("providers") or {}).get(provider)
    if enabled and not isinstance(entry, dict):
        raise NotEligible
    if "operator_assistant" in local and local["operator_assistant"] is None:
        section = dict.fromkeys(base.get("operator_assistant") or {})
    else:
        section = dict(local.get("operator_assistant") or {})
    if enabled:
        section.update(enabled=True, provider=provider, model=model)
    else:
        # Turning the assistant off never depends on the vendor; keep the saved choice unless one is sent.
        section.update(enabled=False, **{k: v for k, v in (("provider", provider), ("model", model)) if v is not None})
    local["operator_assistant"] = section
    flip = enabled and provider == "groq_llm" and entry.get("tools_enabled") is False
    if flip:
        providers = local.setdefault("providers", {})
        providers[provider] = {**(providers.get(provider) or {}), "tools_enabled": True}
    new = config._deep_merge_dicts(base, local)
    AppConfig.model_fields["operator_assistant"].annotation(**{k: v for k, v in new["operator_assistant"].items() if k in ("enabled", "provider", "model")})
    if enabled and provider not in [c.provider for c in _choices(SimpleNamespace(
            providers=new.get("providers") or {}, operator_assistant=new["operator_assistant"]))]:
        raise NotEligible
    decision = config.classify_config_change(old, new)
    write_yaml(yaml.safe_dump(local, sort_keys=False, allow_unicode=True), actor=actor,
               summary="Assistant model changed", expected_hash=file_hash(original),
               apply_steps=decision.apply_plan())
    return decision.restart_required


def agent_enabled():
    """operator_assistant.agent.enabled from the merged configuration; off unless exactly true."""
    from api import config
    section = config._read_merged_config_dict().get("operator_assistant") or {}
    agent = section.get("agent") if isinstance(section, dict) else None
    return isinstance(agent, dict) and agent.get("enabled") is True


def save_agent_enabled(enabled, *, actor):
    """Write operator_assistant.agent.enabled to the local override with history."""
    from api import config
    import settings
    from services.config_state import file_hash, read_file
    from services.config_writers import write_yaml

    with config._CONFIG_UPDATE_LOCK:
        original = read_file(settings.LOCAL_CONFIG_PATH)
        local = (config._safe_load_no_duplicates(original.decode()) if original else {}) or {}
        base = config._read_base_config_dict()
        old = config._deep_merge_dicts(base, local)
        section = dict(local.get("operator_assistant") or {})
        section["agent"] = {**(section.get("agent") or {}), "enabled": bool(enabled)}
        local["operator_assistant"] = section
        new = config._deep_merge_dicts(base, local)
        decision = config.classify_config_change(old, new)
        write_yaml(yaml.safe_dump(local, sort_keys=False, allow_unicode=True), actor=actor,
                   summary="AVA agent " + ("turned on" if enabled else "turned off") + " for chat answers",
                   expected_hash=file_hash(original), apply_steps=decision.apply_plan())
    return decision.restart_required


def _slug(label):
    words = re.findall(r"[a-z0-9]+", (label or "").lower())
    return "_".join(words)[:40].strip("_") or "custom"


def _first_model(vendor, ids):
    """The catalog default when this key is offered it, else the first usable catalog model, else the first id."""
    catalog = provider_catalog()["providers"].get(vendor, {})
    preferred = (catalog.get("defaults") or {}).get("chat_model")
    usable = [m["id"] for m in catalog_models(vendor)
              if m.get("chat_tools", True) is not False and m.get("status") != "deprecated" and m["id"] in ids]
    if preferred in usable:
        return preferred
    return usable[0] if usable else (sorted(ids)[0] if ids else None)


def _save_new_key(stem, entry):
    from api import config
    with config._CONFIG_UPDATE_LOCK:
        current = config._read_merged_config_dict()
        providers = current.setdefault("providers", {})
        # Assistant eligibility requires the "_llm" suffix, so number before it.
        name, number = f"{stem}_llm", 2
        while name in providers:
            name, number = f"{stem}_{number}_llm", number + 1
        providers[name] = entry
        config.persist_config_content(yaml.safe_dump(current, default_flow_style=False, sort_keys=False))
    return name


async def reuse_google_key(source):
    """Add gemini_llm on the OpenAI-compatible Gemini API, copying only the Google entry's key reference."""
    from assistant.settings import key_reference
    entry, key = await asyncio.to_thread(saved_entry, source)
    reference = key_reference(entry) if isinstance(entry, dict) and entry.get("type") == "google" else None
    if not reference:
        raise ModelsError("invalid", "That provider has no saved Google key to reuse")
    base = VENDORS["gemini"][0]
    try:
        async with asyncio.timeout(20.0), _client() as client:
            _, ids = await _listed(client, "gemini_llm", {"type": "openai", "chat_base_url": base}, key)
    except (httpx.TimeoutException, TimeoutError, httpx.RequestError):
        raise ModelsError("unreachable", "Could not reach the provider") from None
    model = _first_model("gemini", ids)
    if model is None:
        raise ModelsError("invalid", "The provider listed no models for this key")
    name = await asyncio.to_thread(_save_new_key, "gemini", {
        "type": "openai", "capabilities": ["llm"], "enabled": True, "tools_enabled": True,
        "chat_base_url": base, "chat_model": model, **reference})
    return {"provider": name, "chat_base_url": base, "chat_model": model}


async def add_key(vendor, api_key, base_url, label):
    """Probe the key, then add a text provider through the full YAML save path (secret migration, history)."""
    base = str(base_url if vendor == "other" else VENDORS[vendor][0]).strip().rstrip("/")
    stem = _slug(label) if vendor == "other" else vendor
    probe = {"type": "openai", "chat_base_url": base}
    try:
        async with asyncio.timeout(20.0), _client() as client:
            _, ids = await _listed(client, f"{stem}_llm", probe, api_key)
    except (httpx.TimeoutException, TimeoutError, httpx.RequestError):
        raise ModelsError("unreachable", "Could not reach the provider") from None
    model = _first_model(vendor, ids)
    if model is None:
        raise ModelsError("invalid", "The provider listed no models for this key")
    entry = {"type": "openai", "capabilities": ["llm"], "enabled": True, "tools_enabled": True,
             "chat_base_url": base, "chat_model": model, "api_key": api_key}
    name = await asyncio.to_thread(_save_new_key, stem, entry)
    return {"provider": name, "chat_base_url": base, "chat_model": model}
