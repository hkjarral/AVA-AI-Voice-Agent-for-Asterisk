"""Configured text adapters eligible for the operator assistant. No network or credential reads."""
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

# Models known to support tool calling
_TOOL_CAPABLE_MODELS = {
    "llama3.2", "llama3.1", "llama3", "llama3.2:1b", "llama3.2:3b",
    "mistral", "mistral-nemo", "mistral:7b",
    "qwen2.5", "qwen2.5:7b", "qwen2.5:14b", "qwen2",
    "command-r", "command-r-plus",
    "nemotron", "granite3-dense",
}


def ollama_supports_tools(model):
    return model.split(":")[0].lower() in _TOOL_CAPABLE_MODELS


OPERATOR_PROFILE_VERSION = 1


def operator_profile(kind, endpoint, model):
    """Only the two qualified operator models use this isolated inference profile."""
    if kind != "openai" or model not in {"gpt-6-luna", "gpt-6-sol"}:
        return None
    try:
        url = urlsplit(endpoint)
        if (url.scheme != "https" or url.hostname != "api.openai.com" or url.port not in (None, 443)
                or url.path.rstrip("/") != "/v1" or url.username is not None or url.password is not None
                or url.query or url.fragment):
            return None
    except (TypeError, ValueError):
        return None
    return {"version": OPERATOR_PROFILE_VERSION, "api": "chat_completions",
            "reasoning_effort": "none", "service_tier": "default"}


@dataclass(frozen=True)
class ProviderChoice:
    provider: str
    model: str
    kind: str
    endpoint: str
    operator_profile: dict | None = None


def qualification_id(kind, endpoint, provider, model):
    """Stable qualification for one selected model, adapter and effective API base. Never publish the URL."""
    if kind not in ("openai", "ollama", "minimax") or not isinstance(endpoint, str):
        return None
    if not endpoint or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in endpoint):
        return None
    try:
        parsed = urlsplit(endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            return None
        port = parsed.port
        if port == 0:
            return None
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        parts = [provider, model, kind, parsed.scheme, parsed.hostname, port, parsed.path.rstrip("/")]
    except ValueError:
        return None
    profile = operator_profile(kind, endpoint, model)
    if profile is not None:
        parts.append(profile)
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _local(host):
    if host in {"localhost", "host.docker.internal", "host.containers.internal", "ollama"}:
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,255}")


def _override(config):
    """The operator's model choice for the selected provider, or (None, None)."""
    settings = getattr(config, "operator_assistant", None)
    if hasattr(settings, "model_dump"):
        settings = settings.model_dump()
    if not isinstance(settings, dict):
        return None, None
    provider, model = settings.get("provider"), settings.get("model")
    if isinstance(provider, str) and isinstance(model, str) and MODEL_ID.fullmatch(model):
        return provider, model
    return None, None


def _choices(config):
    result = []
    hosted_order = ("openai_llm", "groq_llm", "deepseek_llm")
    override_provider, override_model = _override(config)
    for key, settings in config.providers.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,95}", key):
            continue
        if (not isinstance(settings, dict) or not key.endswith("_llm") or settings.get("enabled") is False
                or settings.get("tools_enabled") is False or settings.get("use_realtime")
                or not isinstance(settings.get("capabilities", ["llm"]), (tuple, list))
                or "llm" not in settings.get("capabilities", ["llm"])):
            continue
        kind = settings.get("type")
        if kind not in ("openai", "ollama", "minimax"):
            continue
        model = override_model if key == override_provider else settings.get("chat_model") or settings.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        endpoint = settings.get("chat_base_url") or settings.get("base_url") or {
            "openai": "https://api.openai.com/v1", "ollama": "http://localhost:11434",
            "minimax": "https://api.minimax.io/v1",
        }[kind]
        try:
            url = urlsplit(endpoint)
            if qualification_id(kind, endpoint, key, model) is None:
                continue
            local = _local(url.hostname)
        except (ValueError, TypeError):
            continue
        if kind == "ollama":
            if not local or not ollama_supports_tools(model):
                continue
            priority = 1
        elif kind == "minimax":
            priority = 3
        else:
            if url.hostname == "api.openai.com" and model.startswith("gpt-6.2-"):
                continue
            priority = 0 if local else 2
        result.append((priority, hosted_order.index(key) if key in hosted_order else 3, key, ProviderChoice(key, model, kind, endpoint, operator_profile(kind, endpoint, model))))
    return [item[-1] for item in sorted(result)]


def rejection_reason(settings):
    """First reason an enabled "_llm" entry that _choices rejected is not offered to the assistant."""
    if settings.get("type") == "google":
        return "google"
    if settings.get("use_realtime"):
        return "realtime"
    if settings.get("tools_enabled") is False:
        return "no_tools"
    model = settings.get("chat_model") or settings.get("model")
    if not isinstance(model, str) or not model.strip():
        return "no_model"
    return "unsupported_type"


def select_provider(config, *, available=None):
    """Select the first eligible configured model, optionally restricted to observed availability."""
    return next((c for c in _choices(config) if available is None or c.provider in available), None)


def opted_in_provider(settings):
    if hasattr(settings, "model_dump"):
        settings = settings.model_dump()
    if isinstance(settings, dict) and settings.get("enabled") is True and isinstance(settings.get("provider"), str):
        return settings["provider"] or None
    return None
