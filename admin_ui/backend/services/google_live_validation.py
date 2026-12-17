from typing import Any, Dict, List, Optional

from src.utils.provider_catalog import GOOGLE_FAST_LIVE_MODELS, provider_default, provider_models


def refresh_vertex_credentials(path):
    """One bounded Google token exchange; no model call or configured-host redirect."""
    import asyncio
    import json
    import os
    import stat
    from pathlib import Path
    from urllib.parse import urlsplit
    from google.oauth2 import service_account
    import httpx

    if not isinstance(path,str) or "\x00" in path or ".." in Path(path).parts:
        raise ValueError("Invalid Vertex credentials path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 262144:
            raise ValueError("Invalid Vertex credentials")
        encoded = os.read(fd, 262145)
        if len(encoded) > 262144:
            raise ValueError("Invalid Vertex credentials")
        document = json.loads(encoded)
    finally:
        os.close(fd)

    def permitted(url):
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in {"oauth2.googleapis.com", "accounts.google.com"}
                and parsed.path in {"/token", "/o/oauth2/token"} and parsed.port in {None,443}
                and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment)

    if not isinstance(document,dict) or not permitted(document.get("token_uri", "")):
        raise ValueError("Vertex credentials must use Google's token service")
    credentials = service_account.Credentials.from_service_account_info(
        document, scopes=["https://www.googleapis.com/auth/cloud-platform"])
    used = False

    async def exchange(url, method, body, headers):
        async with asyncio.timeout(3), httpx.AsyncClient(timeout=3,follow_redirects=False,trust_env=False) as client:
            async with client.stream(method,url,content=body,headers=headers) as response:
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks)>65536:
                        raise ValueError("Oversized token response")
                if 300 <= response.status_code < 400:
                    raise ValueError("Token redirects are not permitted")
                from types import SimpleNamespace
                return SimpleNamespace(status=response.status_code, data=bytes(chunks), headers=dict(response.headers))

    def request(url,method="GET",body=None,headers=None,**kwargs):
        nonlocal used
        if used or not permitted(url):
            raise ValueError("Only one Google token exchange is permitted")
        used = True
        return asyncio.run(exchange(url,method,body,headers))

    credentials.refresh(request)
    return credentials


GOOGLE_LIVE_DEFAULT_MODEL = provider_default("google_live", "llm_model")
GOOGLE_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
GOOGLE_LIVE_PREFERRED_MODELS = [
    GOOGLE_LIVE_DEFAULT_MODEL,
    "gemini-2.5-flash-native-audio-latest",
    "gemini-2.5-flash-native-audio-preview-12-2025",
    "gemini-2.5-flash-native-audio-preview-09-2025",
    "gemini-3.1-flash-live-preview",
    "gemini-live-2.5-flash-native-audio",
    "gemini-live-2.5-flash-preview-native-audio-09-2025",
    "gemini-live-2.5-flash-preview",
    "gemini-4-live",
]

GOOGLE_LIVE_OPT_IN_MODELS = frozenset(GOOGLE_FAST_LIVE_MODELS) | {"gemini-3.8-live-extended-thinking"}
GOOGLE_LIVE_DEVELOPER_MODELS = frozenset(
    model["id"] for model in provider_models("google_live", "live")
    if model.get("api") in {"both", "developer"}
) | {"gemini-live-2.5-flash-preview"}  # Existing Developer API alias.

GOOGLE_LIVE_DISCOVERY_WARNING = (
    "Google API key validated, but Google's models endpoint did not advertise "
    "Live-capable models for this key. Setup will continue using the default "
    f"Gemini Live model ({GOOGLE_LIVE_DEFAULT_MODEL}). If calls fail, verify "
    "Live API access, billing/quota, and model availability in AI Studio."
)


def extract_google_live_models(models: List[Dict[str, Any]]) -> List[str]:
    """Discover supported conversational models using the Bidi transport.

    Translation, transcription and Duplex require separate workflows. Discovery
    must not turn a newly advertised model into a conversational default.
    """
    live_models: List[str] = []
    for model in models:
        methods = model.get("supportedGenerationMethods", [])
        if "bidiGenerateContent" in methods:
            model_name = model.get("name", "").removeprefix("models/")
            if model_name in GOOGLE_LIVE_DEVELOPER_MODELS and model_name not in live_models:
                live_models.append(model_name)
    return live_models


def select_google_live_model(live_models: List[str]) -> Optional[str]:
    """Pick the best available Google Live model using preferred order."""
    for preferred_model in GOOGLE_LIVE_PREFERRED_MODELS:
        if preferred_model in live_models:
            return preferred_model
    return None


def build_google_key_validation_result(models: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Build the Admin UI key-validation response for Google Developer API keys.

    `models.list` is useful for discovery, but it is not a reliable hard gate for
    Live API access across free-tier and preview-model projects. A successful
    models response proves the key is usable; missing Live model metadata should
    warn the operator rather than blocking setup.
    """
    live_models = extract_google_live_models(models)

    if not live_models:
        return {
            "valid": True,
            "message": GOOGLE_LIVE_DISCOVERY_WARNING,
            "warning": GOOGLE_LIVE_DISCOVERY_WARNING,
            "selected_model": GOOGLE_LIVE_DEFAULT_MODEL,
            "available_models": [],
        }

    selected_model = select_google_live_model(live_models)
    if selected_model:
        return {
            "valid": True,
            "message": f"Google API key is valid. Live model '{selected_model}' is available.",
            "selected_model": selected_model,
            "available_models": live_models,
        }

    warning = (
        "Google API key is valid. The discovered Live models require explicit "
        "selection in the Google Live provider form. Setup keeps the default "
        f"model ({GOOGLE_LIVE_DEFAULT_MODEL}); verify access before calling."
    )
    return {
        "valid": True,
        "message": warning,
        "warning": warning,
        "selected_model": GOOGLE_LIVE_DEFAULT_MODEL,
        "available_models": live_models,
    }
