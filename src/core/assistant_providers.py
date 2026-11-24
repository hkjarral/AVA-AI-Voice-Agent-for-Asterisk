"""Configured text adapters eligible for the operator assistant. No network or credential reads."""
import ipaddress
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
    result = []
    hosted_order = ("openai_llm", "groq_llm", "deepseek_llm")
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
            if not local or not ollama_supports_tools(model):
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


def opted_in_provider(settings):
    if hasattr(settings, "model_dump"):
        settings = settings.model_dump()
    if isinstance(settings, dict) and settings.get("enabled") is True and isinstance(settings.get("provider"), str):
        return settings["provider"] or None
    return None
