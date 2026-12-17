"""Verified provider catalog shared with generated Admin UI data.

Loading happens once at import; helpers return copies so callers cannot mutate
another call's catalog. Regenerate frontend data with generate_provider_catalog.py.
"""
from copy import deepcopy
import json
from pathlib import Path
from typing import Any

_CATALOG = json.loads(Path(__file__).with_suffix('.json').read_text(encoding='utf-8'))

# Fast-mode conversational models share the Developer API tool and turn lifecycle.
GOOGLE_FAST_LIVE_MODELS = {
    "gemini-4-live": "Gemini 4 Live",
    "gemini-live-1": "Gemini Live 1",
}


def provider_catalog() -> dict[str, Any]:
    return deepcopy(_CATALOG)

def provider_default(provider: str, field: str) -> Any:
    return deepcopy(_CATALOG['providers'][provider]['defaults'][field])

def provider_models(provider: str, role: str) -> list[dict[str, Any]]:
    return deepcopy(_CATALOG['providers'][provider].get('models', {}).get(role, []))

def provider_voices(provider: str, role: str) -> list[dict[str, str]]:
    return deepcopy(_CATALOG['providers'][provider].get('voices', {}).get(role, []))

def provider_voice_ids(provider: str, model: str) -> list[str]:
    return list(_CATALOG['providers'][provider].get('voice_models', {}).get(model, []))


def webhook_summary_model(base_url: str | None) -> str:
    """Legacy webhooks without a selected provider follow the SDK endpoint."""
    # HTTP fragments never reach the server. Preserve every path separator
    # and query component since the SDK appends to the raw request target.
    if base_url is None or base_url.partition("#")[0] in (
        "https://api.openai.com/v1", "https://api.openai.com/v1/",
    ):
        return "gpt-6-luna"
    return "gpt-4o-mini"
