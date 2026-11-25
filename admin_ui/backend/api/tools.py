"""
Tools API endpoints for testing HTTP tools before saving.
"""
import asyncio
from copy import deepcopy

from fastapi import APIRouter, HTTPException, Request
from services.private_inputs import PrivateInputRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from typing import Dict, Any, Optional, List, Literal
import httpx
import json
import re
import os
import logging
import math
import time
import ipaddress
import socket
import yaml
from string import Formatter
from urllib.parse import urlparse, quote, quote_plus
from settings import get_setting
from . import config as config_api
from src.tools.http.template import TemplateError, _PLACEHOLDER, body_media_type, render_template
from src.tools.http.template_contract import assert_valid_template, render_request, request_preview, validate_template, variable_catalog
from services.yaml_secrets import credential_literals, has_markers, mask_config, restore_config, url_origin
from services.ari_endpoint_discovery import DestinationReview, validate_additions

router = APIRouter(route_class=PrivateInputRoute)
logger = logging.getLogger(__name__)


async def _a2a_request(request: Request):
    """Read bounded JSON without echoing credential-bearing validation input."""
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            raise HTTPException(413, "A2A request is too large")
        raw.extend(chunk)
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Expected an A2A settings object") from None


@router.post("/a2a/credentials")
async def stage_a2a_credentials(request: Request):
    """Write an immutable private credential and return only its managed reference."""
    from uuid import uuid4
    raw = await _a2a_request(request)
    token = raw.get("token")
    if set(raw) != {"token"} or not isinstance(token, str) or not 1 <= len(token) <= 4096 or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise HTTPException(422, "Enter a valid Bearer token of at most 4096 characters")
    identifier = "a2a-tool-" + uuid4().hex
    await asyncio.to_thread(config_api._write_provider_secret, identifier, "api-key", token.encode())
    return {"bearer_token_file": config_api._provider_secret_path(identifier, "api-key")}


@router.post("/a2a/validate")
async def validate_a2a_settings(request: Request):
    """Validate draft A2A settings without contacting the remote service."""
    from services.a2a_tools import validate_document
    raw = await _a2a_request(request)
    name, doc = raw.get("name"), raw.get("config")
    if not isinstance(name, str) or not isinstance(doc, dict):
        raise HTTPException(422, "Enter a tool name and A2A settings")
    _validate_tool_name(name, max_length=64)
    cfg = _load_cfg()
    previous = (cfg.get("in_call_tools") or {}).get(name)
    if _raw_name_exists(cfg, name) and (not isinstance(previous, dict) or previous.get("kind") != "a2a_agent"):
        raise HTTPException(409, "That tool name is already in use")
    doc = _restore_tool_settings({"in_call_tools": {name: doc}}, cfg)["in_call_tools"][name]
    validate_document(name, doc, previous)
    return {"valid": True}


@router.get("/a2a/{name}/usage")
def get_a2a_usage(name: str):
    """Return saved Agent assignments before offering tool deletion."""
    from services.a2a_tools import agent_usage
    _validate_tool_name(name, max_length=64)
    return {"agents": agent_usage({name})[name]}


@router.post("/transfer-destinations/validate")
async def review_transfer_destinations(review: DestinationReview):
    """Validate reviewed additions against the current draft, without saving."""
    return validate_additions(review)


# Default test values for template variables
DEFAULT_TEST_VALUES = {
    "caller_number": "+15551234567",
    "called_number": "+18005551234",
    "caller_name": "Test Caller",
    "caller_id": "+15551234567",
    "call_id": "1234567890.123",
    "context_name": "test-context",
    "campaign_id": "test-campaign",
    "lead_id": "test-lead-123",
}


class StoredSecret(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set: StrictBool


class StoredURL(StoredSecret):
    origin: str


class TestHTTPRequest(BaseModel):
    """Request model for testing HTTP tools."""
    tool_name: Optional[str] = None
    url: str | StoredURL
    method: str = "GET"
    headers: Dict[str, str | StoredSecret] = {}
    query_params: Dict[str, str | StoredSecret] = {}
    body_template: Optional[str] = None
    timeout_ms: int = 5000
    test_values: Dict[str, str] = {}
    phase: Literal["pre_call", "in_call", "post_call"] = "pre_call"
    generate_summary: bool = False


class TestHTTPResponse(BaseModel):
    """Response model for HTTP tool test results."""
    success: bool
    status_code: Optional[int] = None
    response_time_ms: float
    headers: Dict[str, str] = {}
    body: Optional[Any] = None
    body_raw: Optional[str] = None
    error: Optional[str] = None
    resolved_url: str
    resolved_body: Optional[str] = None
    suggested_mappings: List[Dict[str, str]] = []
    error_code: Optional[str] = None
    template_variable: Optional[str] = None


class HTTPTemplateReview(BaseModel):
    phase: Literal["pre_call", "in_call", "post_call"]
    config: Dict[str, Any]


@router.post("/http-templates/validate")
async def review_http_template(request: HTTPTemplateReview):
    """Synthetic validation/preview only: no credential lookup, LLM, or HTTP."""
    try:
        config = dict(request.config)
        saved_url = config.get("url")
        if isinstance(saved_url, dict) and set(saved_url) == {"origin", "set"}:
            config["url"] = url_origin(saved_url["origin"]) or "https://example.invalid"
        elif isinstance(saved_url, str) and has_markers(saved_url):
            config["url"] = url_origin(saved_url) or "https://example.invalid"
        for field in ("body_template", "payload_template"):
            template = config.get(field)
            if isinstance(template, str) and has_markers(template):
                # null is valid as an unquoted JSON scalar and as literal text
                # inside a JSON string. Preview never resolves the real value.
                config[field] = re.sub(r"«secret:[^«»]+»", "null", template)
        for field in ("headers", "query_params"):
            if isinstance(config.get(field), dict):
                config[field] = {k: "<stored>" if isinstance(v, dict) else v for k, v in config[field].items()}
        result = validate_template(config, request.phase)
        if isinstance(result.get("preview"), dict):
            result["preview"]["url"] = url_origin(result["preview"]["url"])
        return mask_config(result, display_only=True)
    except (TypeError, ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="Invalid HTTP template configuration shape") from None


def _validate_http_tool_template(doc: Dict[str, Any], phase: str) -> None:
    if doc.get("kind") in {"pushover", "a2a_agent"}:
        return
    try:
        assert_valid_template(doc, phase)
    except TemplateError as exc:
        raise HTTPException(status_code=422, detail={"message": exc.public_message(), **exc.diagnostics()}) from None


def _substitute_variables(template: str, values: Dict[str, str]) -> str:
    """
    Substitute template variables like {caller_number} and ${ENV_VAR}.
    """
    environments = {match.group(1): get_setting(match.group(1), default="")
                    for match in _PLACEHOLDER.finditer(template) if match.group(1)}
    return render_template(template, values, environ=environments)


def _normalize_template(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    return s or None


def _format_pretty_html(text: str) -> str:
    # Keep in sync with AI Engine email tools.
    safe = (text or "")
    safe = safe.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    safe = safe.replace('"', "&quot;").replace("'", "&#39;")
    safe = safe.replace("\r\n", "\n").replace("\r", "\n")
    return safe.replace("\n", "<br/>\n")


def _load_email_template_defaults() -> Dict[str, Any]:
    """
    Load default templates/variable reference from the main project tree.

    The Admin UI container mounts the repo at /app/project (PROJECT_ROOT), but for local
    dev we also fall back to resolving the repo root relative to this file.
    """
    import sys
    import importlib

    global _EMAIL_TEMPLATE_DEFAULTS_CACHE
    if _EMAIL_TEMPLATE_DEFAULTS_CACHE is not None:
        return _EMAIL_TEMPLATE_DEFAULTS_CACHE

    project_root = os.environ.get("PROJECT_ROOT")
    if not project_root:
        here = os.path.abspath(os.path.dirname(__file__))
        project_root = os.path.abspath(os.path.join(here, "..", "..", "..", ".."))

    if not os.path.isdir(project_root) or not os.path.isdir(os.path.join(project_root, "src")):
        raise HTTPException(
            status_code=503,
            detail=f"Project source not mounted yet at PROJECT_ROOT={project_root}",
        )

    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            importlib.invalidate_caches()
            from src.tools.business.email_templates import (  # type: ignore
                DEFAULT_SEND_EMAIL_SUMMARY_HTML_TEMPLATE,
                DEFAULT_REQUEST_TRANSCRIPT_HTML_TEMPLATE,
                EMAIL_TEMPLATE_VARIABLES,
            )
            _EMAIL_TEMPLATE_DEFAULTS_CACHE = {
                "send_email_summary": DEFAULT_SEND_EMAIL_SUMMARY_HTML_TEMPLATE,
                "request_transcript": DEFAULT_REQUEST_TRANSCRIPT_HTML_TEMPLATE,
                "variables": EMAIL_TEMPLATE_VARIABLES,
            }
            return _EMAIL_TEMPLATE_DEFAULTS_CACHE
        except Exception as e:  # pragma: no cover - environment-specific
            last_exc = e
            time.sleep(0.15 * (attempt + 1))
            continue

    logger.exception("Failed to load email template defaults", exc_info=last_exc)
    raise HTTPException(
        status_code=503,
        detail=f"Failed to load email templates from project: {last_exc}",
    ) from last_exc

    # Unreachable; kept for type checkers.
    return {}


_EMAIL_TEMPLATE_DEFAULTS_CACHE: Optional[Dict[str, Any]] = None


class EmailTemplateDefaultsResponse(BaseModel):
    send_email_summary: str
    request_transcript: str
    variables: List[Dict[str, str]]


@router.get("/email-templates/defaults", response_model=EmailTemplateDefaultsResponse)
async def get_email_template_defaults():
    """Return default HTML templates and variable reference for email tools."""
    return _load_email_template_defaults()


class EmailTemplatePreviewRequest(BaseModel):
    tool: str
    html_template: Optional[str] = None
    include_transcript: Optional[bool] = True
    test_values: Dict[str, str] = {}


class EmailTemplatePreviewResponse(BaseModel):
    success: bool
    html: Optional[str] = None
    error: Optional[str] = None


@router.post("/email-templates/preview", response_model=EmailTemplatePreviewResponse)
async def preview_email_template(request: EmailTemplatePreviewRequest):
    """
    Render a Jinja2 email template using safe test values for preview.

    Templates are sandboxed. If no `html_template` is provided, the default template
    for the requested tool is used.
    """
    from jinja2.sandbox import SandboxedEnvironment

    defaults = _load_email_template_defaults()
    tool = (request.tool or "").strip()
    if tool not in ("send_email_summary", "request_transcript"):
        raise HTTPException(status_code=400, detail="Unsupported tool; use send_email_summary or request_transcript")

    default_template = defaults[tool]
    override = _normalize_template(request.html_template)
    template_str = override or default_template

    # Merge default test values with caller-provided overrides.
    test_values = {**DEFAULT_TEST_VALUES, **(request.test_values or {})}

    # Email-specific placeholders
    transcript_text = (
        "[00:00:03] Caller: Hi, I need help with my account.\n"
        "[00:00:06] Agent: Sure — what seems to be the issue?\n"
        "[00:00:12] Caller: I can’t log in.\n"
    )

    variables: Dict[str, Any] = {
        "call_id": test_values.get("call_id", "1234567890.123"),
        "context_name": test_values.get("context_name", "test-context"),
        "recipient_email": "caller@example.com",
        "call_date": "2026-02-05 12:34:56",
        "call_start_time": "2026-02-05 12:34:56",
        "call_end_time": "2026-02-05 12:37:11",
        "duration": "2m 15s",
        "duration_seconds": 135,
        "caller_name": test_values.get("caller_name", "Test Caller"),
        "caller_number": test_values.get("caller_number", "+15551234567"),
        "called_number": test_values.get("called_number", "+18005551234"),
        "outcome": "caller_hangup",
        "call_outcome": "caller_hangup",
        "hangup_initiator": "caller",
        "include_transcript": bool(request.include_transcript) if request.include_transcript is not None else True,
        "transcript": transcript_text,
        "transcript_html": _format_pretty_html(transcript_text),
        "transcript_note": None,
    }

    env = SandboxedEnvironment(autoescape=False)
    try:
        rendered = env.from_string(template_str).render(**variables)
        # Prevent accidental huge responses (and keep UI responsive)
        if len(rendered) > 500_000:
            raise ValueError("Rendered HTML too large for preview")
        return EmailTemplatePreviewResponse(success=True, html=rendered)
    except Exception as e:
        return EmailTemplatePreviewResponse(success=False, error=str(e))


class ToolParameterInfo(BaseModel):
    name: str
    type: str
    description: str
    required: bool = False
    enum: Optional[Any] = None
    default: Optional[Any] = None


class ToolDefinitionInfo(BaseModel):
    name: str
    description: str
    category: str = ""
    phase: str = ""
    is_global: bool = False
    requires_channel: bool = False
    max_execution_time: int = 0
    timeout_ms: Optional[Any] = None
    output_variables: Optional[Any] = None
    parameters: List[ToolParameterInfo] = []
    has_input_schema: bool = False
    source: str = "builtin"  # builtin | http | mcp | unknown


class ToolCatalogResponse(BaseModel):
    tools: List[ToolDefinitionInfo]
    source: str = "ai_engine"  # ai_engine | local_fallback


def _ai_engine_base_urls() -> list[str]:
    """Return candidate ai-engine health base URLs (no trailing /health)."""
    candidates: list[str] = []
    env = os.getenv("HEALTH_CHECK_AI_ENGINE_URL")
    if env:
        candidates.append(env.replace("/health", ""))
    candidates.extend(["http://127.0.0.1:15000", "http://ai-engine:15000", "http://ai_engine:15000"])
    out: list[str] = []
    for c in candidates:
        c = (c or "").strip().rstrip("/")
        if c and c not in out:
            out.append(c)
    return out


def _safe_jsonable(obj: Any, *, max_depth: int = 5, max_items: int = 50, depth: int = 0) -> Any:
    if depth >= max_depth:
        return str(obj)
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in list(obj.items())[:max_items]:
            out[str(k)] = _safe_jsonable(v, max_depth=max_depth, max_items=max_items, depth=depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [_safe_jsonable(v, max_depth=max_depth, max_items=max_items, depth=depth + 1) for v in list(obj)[:max_items]]
    return str(obj)


def _http_tool_names_from_config(cfg: dict) -> set[str]:
    names: set[str] = set()
    tools_block = cfg.get("tools") if isinstance(cfg, dict) else None
    if isinstance(tools_block, dict):
        for name, tool_cfg in tools_block.items():
            if not isinstance(name, str) or not name:
                continue
            if not isinstance(tool_cfg, dict):
                continue
            kind = str(tool_cfg.get("kind") or "").strip()
            if kind in ("generic_http_lookup", "generic_webhook", "pushover"):
                names.add(name)
    in_call = cfg.get("in_call_tools") if isinstance(cfg, dict) else None
    if isinstance(in_call, dict):
        for name, tool_cfg in in_call.items():
            if not isinstance(name, str) or not name:
                continue
            if not isinstance(tool_cfg, dict):
                continue
            kind = str(tool_cfg.get("kind") or "in_call_http_lookup").strip()
            if kind in {"in_call_http_lookup", "pushover", "a2a_agent"}:
                names.add(name)
    return names


def _classify_tool_source(name: str, http_tool_names: set[str], a2a_tool_names=None) -> str:
    """Best-effort classification of a tool's origin (builtin / http / mcp).

    LOW-T6: the engine does not expose an authoritative `source` field on its
    tool definitions (`/tools/definitions`), so this is a heuristic. To reduce
    mislabeling during an MCP/config reload race, we order checks by reliability:

    1. The `mcp_` prefix is intrinsic to the exposed name (MCPTool always sets
       `exposed_name = mcp_{server}_{tool}`; see src/tools/mcp_tool.py), so it is
       a stable discriminator that does not depend on live engine state.
    2. Membership in `http_tool_names` is derived from the merged YAML config
       (the `kind` field), which is the source of truth for HTTP tools and is
       independent of whether the engine has finished (re)registering them.
    3. Everything else is a builtin.

    If a future engine release adds an explicit `source` on tool definitions,
    prefer it over this heuristic at the call site.
    """
    if name in (a2a_tool_names or set()):
        return "a2a"
    if name.startswith("mcp_"):
        return "mcp"
    if name in http_tool_names:
        return "http"
    return "builtin"


@router.get("/catalog", response_model=ToolCatalogResponse)
async def get_tool_catalog():
    """
    Return a read-only tool catalog for Admin UI.

    Prefers ai-engine's live view (includes MCP tools), falls back to local
    best-effort initialization from merged YAML config.
    """
    merged_cfg: dict = {}
    try:
        merged_cfg = config_api._read_merged_config_dict() or {}
        if not isinstance(merged_cfg, dict):
            merged_cfg = {}
    except Exception:
        merged_cfg = {}

    http_tool_names = _http_tool_names_from_config(merged_cfg)
    a2a_tool_names = {
        name for name, doc in (merged_cfg.get("in_call_tools") if isinstance(merged_cfg.get("in_call_tools"), dict) else {}).items()
        if isinstance(doc, dict) and doc.get("kind") == "a2a_agent"
    }

    # Preferred: ask ai-engine (authoritative for what is actually registered/runnable).
    for base in _ai_engine_base_urls():
        url = f"{base}/tools/definitions"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url)
            if resp.status_code != 200:
                continue
            data = resp.json() if resp.content else {}
            tools = data.get("tools") if isinstance(data, dict) else None
            if not isinstance(tools, list):
                continue

            out: List[ToolDefinitionInfo] = []
            for item in tools:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                # LOW-T6: prefer an engine-provided authoritative source if present;
                # otherwise fall back to the (robustified) heuristic.
                engine_source = str(item.get("source") or "").strip().lower()
                if name in a2a_tool_names:
                    source = "a2a"
                elif engine_source in ("builtin", "http", "mcp", "a2a"):
                    source = engine_source
                else:
                    source = _classify_tool_source(name, http_tool_names, a2a_tool_names)

                params_raw = item.get("parameters") if isinstance(item.get("parameters"), list) else []
                params_out: List[ToolParameterInfo] = []
                for p in params_raw:
                    if not isinstance(p, dict):
                        continue
                    params_out.append(
                        ToolParameterInfo(
                            name=str(p.get("name") or ""),
                            type=str(p.get("type") or ""),
                            description=str(p.get("description") or ""),
                            required=bool(p.get("required", False)),
                            enum=_safe_jsonable(p.get("enum")),
                            default=_safe_jsonable(p.get("default")),
                        )
                    )

                out.append(
                    ToolDefinitionInfo(
                        name=name,
                        description=str(item.get("description") or ""),
                        category=str(item.get("category") or ""),
                        phase=str(item.get("phase") or ""),
                        is_global=bool(item.get("is_global", False)),
                        requires_channel=bool(item.get("requires_channel", False)),
                        max_execution_time=int(item.get("max_execution_time") or 0),
                        timeout_ms=_safe_jsonable(item.get("timeout_ms")),
                        output_variables=_safe_jsonable(item.get("output_variables")),
                        parameters=params_out,
                        has_input_schema=bool(item.get("has_input_schema", False)),
                        source=source,
                    )
                )
            return ToolCatalogResponse(tools=out, source="ai_engine")
        except httpx.ConnectError as exc:
            logger.debug("Tool catalog fetch failed (connect)", error=str(exc), base_url=base)
            continue
        except Exception as exc:
            logger.debug("Tool catalog fetch failed", error=str(exc), base_url=base)
            continue

    # Fallback: local best-effort tool registry init.
    try:
        project_root = os.environ.get("PROJECT_ROOT")
        if not project_root:
            here = os.path.abspath(os.path.dirname(__file__))
            project_root = os.path.abspath(os.path.join(here, "..", "..", "..", ".."))

        import sys
        if project_root and project_root not in sys.path:
            sys.path.insert(0, project_root)

        from src.tools.registry import tool_registry  # type: ignore
        tool_registry.clear()
        tool_registry.initialize_default_tools()
        tools_cfg = merged_cfg.get("tools") if isinstance(merged_cfg, dict) else {}
        in_call_cfg = merged_cfg.get("in_call_tools") if isinstance(merged_cfg, dict) else {}
        if isinstance(tools_cfg, dict):
            tool_registry.initialize_http_tools_from_config(tools_cfg)
        if isinstance(in_call_cfg, dict):
            tool_registry.initialize_in_call_http_tools_from_config(
                in_call_cfg,
                cache_key="global",
                skip_invalid_a2a=True,
                reserved_tool_names=(tools_cfg if isinstance(tools_cfg, dict) else {}).keys(),
            )

        out: List[ToolDefinitionInfo] = []
        for d in tool_registry.get_definitions():
            name = str(getattr(d, "name", "") or "").strip()
            if not name:
                continue
            source = _classify_tool_source(name, http_tool_names, a2a_tool_names)  # LOW-T6
            params_out: List[ToolParameterInfo] = []
            for p in (getattr(d, "parameters", None) or []):
                params_out.append(
                    ToolParameterInfo(
                        name=str(getattr(p, "name", "")),
                        type=str(getattr(p, "type", "")),
                        description=str(getattr(p, "description", "")),
                        required=bool(getattr(p, "required", False)),
                        enum=_safe_jsonable(getattr(p, "enum", None)),
                        default=_safe_jsonable(getattr(p, "default", None)),
                    )
                )
            out.append(
                ToolDefinitionInfo(
                    name=name,
                    description=str(getattr(d, "description", "")),
                    category=str(getattr(getattr(d, "category", None), "value", "") or ""),
                    phase=str(getattr(getattr(d, "phase", None), "value", "") or ""),
                    is_global=bool(getattr(d, "is_global", False)),
                    requires_channel=bool(getattr(d, "requires_channel", False)),
                    max_execution_time=int(getattr(d, "max_execution_time", 0) or 0),
                    timeout_ms=_safe_jsonable(getattr(d, "timeout_ms", None)),
                    output_variables=_safe_jsonable(getattr(d, "output_variables", [])),
                    parameters=params_out,
                    has_input_schema=bool(getattr(d, "input_schema", None)),
                    source=source,
                )
            )
        return ToolCatalogResponse(tools=out, source="local_fallback")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to build tool catalog: {str(e)}")


def _extract_json_paths(obj: Any, prefix: str = "") -> List[Dict[str, str]]:
    """
    Extract all JSON paths from a response object for suggested mappings.
    Returns list of {path, value, type} for each leaf node.
    """
    paths = []
    
    if isinstance(obj, dict):
        for key, value in obj.items():
            new_prefix = f"{prefix}.{key}" if prefix else key
            if isinstance(value, (dict, list)):
                paths.extend(_extract_json_paths(value, new_prefix))
            else:
                paths.append({
                    "path": new_prefix,
                    "value": str(value)[:100] if value is not None else "null",
                    "type": type(value).__name__
                })
    elif isinstance(obj, list) and len(obj) > 0:
        # Only show first element of arrays
        paths.extend(_extract_json_paths(obj[0], f"{prefix}[0]"))
        if len(obj) > 1:
            paths.append({
                "path": f"{prefix}[*]",
                "value": f"(array with {len(obj)} items)",
                "type": "array"
            })
    
    return paths


def _dotenv_value(name: str) -> Optional[str]:
    """Read a key from the project .env file (not the current process environment).

    Mirrors the helper at admin_ui/backend/api/system.py:57. Used so that
    HTTP tool test guards pick up Admin UI Environment-page edits without
    requiring an admin_ui container restart — see issue #370.

    Returns:
      - ``str`` value when the key is present in .env with a value.
      - ``""`` (empty string) when .env exists but cannot be read or parsed
        (IO error, malformed file, etc.) **OR** when the key is present in a
        successfully-loaded .env without a value (e.g. ``KEY=`` or a
        bare ``KEY`` line — python-dotenv represents both as a present key
        with ``None`` value). This is a **fail-closed sentinel** for
        security-sensitive flags: callers MUST NOT fall back to
        ``os.environ`` on this signal. Otherwise a broken .env would
        silently re-activate stale permissive values that the Admin UI
        Environment page intended to clear (e.g., a previously-set
        ``AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE=1`` in the process environment).
        See CodeRabbit review of #384 comment 3214117412 (April 2026 audit)
        and Codex review comment 3214190828 (treat valueless .env keys as
        explicit overrides).
      - ``None`` when the .env file does not exist or the key is genuinely
        missing from a successfully-loaded .env. Callers may safely fall
        back to ``os.environ`` in this case.
    """
    try:
        from settings import ENV_PATH
        if not os.path.exists(ENV_PATH):
            return None
        from dotenv import dotenv_values
        raw = dotenv_values(ENV_PATH)
    except Exception as exc:
        # Failed to import deps or read the file — fail closed.
        logger.warning(
            ".env read failed for key %s; failing closed (will not consult os.environ)",
            name,
            exc_info=exc,
        )
        return ""
    if name not in raw:
        return None
    val = raw[name]
    if val is None:
        # Key present in .env but with no value (e.g. ``KEY=`` or bare
        # ``KEY``). Treat as an explicit "cleared by operator" override —
        # do NOT fall back to os.environ. Per Codex review comment
        # 3214190828.
        return ""
    return str(val)


def _env_bool(name: str, default: bool = False) -> bool:
    """Read a boolean env var, preferring the .env file over `os.environ`.

    Precedence:
      - ``.env`` value if the key is present (Admin UI source of truth)
      - ``os.environ`` if the key is genuinely missing from a successfully-
        loaded ``.env``
      - ``default`` otherwise

    **Fail-closed semantics for security flags:** if ``_dotenv_value`` signals
    a read failure (returns ``""``), this function does NOT fall back to
    ``os.environ`` and instead returns ``default``. This prevents a broken
    ``.env`` from silently re-activating stale permissive values for flags
    like ``AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE``. See issue #370 for the
    Admin-UI-overrides-take-effect-immediately rationale and PR #384
    CodeRabbit review for the fail-closed strengthening.
    """
    raw = _dotenv_value(name)
    if raw == "":
        # Either explicit empty in .env (already evaluates to default) or
        # .env read failure (fail-closed). Both end at the safe default.
        return default
    if raw is None:
        raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "y", "on")


def _env_csv_set(name: str) -> set[str]:
    """Read a CSV env var, preferring the .env file over `os.environ`.

    Same precedence as `_env_bool` — including the fail-closed signal: if
    ``.env`` exists but can't be read, this function returns an empty set
    (and does not consult ``os.environ``) so that allowlists like
    ``AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS`` cannot be silently re-populated by
    stale process-environment values when ``.env`` is broken.
    """
    raw = _dotenv_value(name)
    if raw == "":
        # Explicit empty in .env (no hosts allowed) OR .env read failure
        # (fail-closed). Either way: no allowlist entries.
        return set()
    if raw is None:
        raw = os.environ.get(name, "")
    items = []
    for part in (raw or "").split(","):
        s = part.strip()
        if s:
            items.append(s)
    return set(items)


def _is_private_or_sensitive_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _validate_http_tool_test_target(resolved_url: str) -> None:
    """
    Prevent SSRF-style abuse of the HTTP tool test endpoint.

    Defaults:
    - Allow only http/https
    - Block localhost and private network targets (incl. link-local, loopback, RFC1918, etc.)
    - Do not allow basic-auth credentials embedded in URLs

    Overrides:
    - Set `AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE=1` to allow private targets (trusted-network only)
    - Or allow specific hosts via `AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS=host1,host2`
    """
    parsed = urlparse(resolved_url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Only http/https URLs are supported")

    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="URLs with embedded credentials are not allowed; use headers/env vars instead",
        )

    hostname = (parsed.hostname or "").strip()
    if not hostname:
        raise HTTPException(status_code=400, detail="Invalid URL: missing hostname")

    # Fast-path deny common localhost hostnames.
    if hostname.lower() in ("localhost", "localhost.localdomain"):
        hostname = hostname.lower()

    allow_private = _env_bool("AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE", default=False)
    allow_hosts = {h.strip().lower() for h in _env_csv_set("AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS")}
    host_allowed = hostname.lower() in allow_hosts

    # If hostname is a literal IP, validate it directly.
    try:
        ip = ipaddress.ip_address(hostname)
        if _is_private_or_sensitive_ip(ip) and not (allow_private or host_allowed):
            raise HTTPException(
                status_code=403,
                detail=(
                    "Blocked HTTP test request to a private/localhost target. "
                    "Run Admin UI only on a trusted network. "
                    "To override, set AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE=1 "
                    "or allow a specific hostname via AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS."
                ),
            )
        return
    except ValueError:
        pass

    # Resolve hostname and block private targets unless explicitly allowed.
    #
    # LOW-T4 (SECURITY, accepted): this DNS resolution and the later httpx connect
    # (in test_http_tool) are separate lookups, so a residual DNS-rebinding TOCTOU
    # window exists — an attacker-controlled resolver could return a public IP here
    # and a private IP at connect time. This is accepted for an admin-only,
    # authenticated tool-testing endpoint; closing it fully would require pinning the
    # validated IP through httpx (custom transport). Do not treat this guard as a
    # hard SSRF boundary on an untrusted network.
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to resolve hostname: {e}") from e

    ips: set[str] = set()
    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        if ip_str:
            ips.add(ip_str)

    if not ips:
        raise HTTPException(status_code=400, detail="Failed to resolve hostname to an IP address")

    if allow_private or host_allowed:
        return

    for ip_str in ips:
        try:
            ip = ipaddress.ip_address(ip_str)
            if _is_private_or_sensitive_ip(ip):
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Blocked HTTP test request to a private/localhost target. "
                        "Run Admin UI only on a trusted network. "
                        "To override, set AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE=1 "
                        "or allow a specific hostname via AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS."
                    ),
                )
        except ValueError:
            continue


@router.post("/test-http", response_model=TestHTTPResponse)
async def test_http_tool(request: TestHTTPRequest):
    """
    Test an HTTP tool configuration by making the actual request.
    
    This endpoint:
    1. Substitutes template variables with test values
    2. Makes the HTTP request
    3. Returns the response with suggested variable mappings
    """
    if has_markers(request.model_dump()):
        cfg = _load_cfg()
        name = request.tool_name or ""
        block, saved = _find_managed_tool(cfg, name)
        if not saved or request.phase != _phase_for(block, saved):
            raise HTTPException(400, "Save the tool destination before testing with a stored credential.")
        body_field = "payload_template" if request.phase == "post_call" else "body_template"
        submitted = request.model_dump()
        fields = {"url": submitted["url"], "headers": submitted["headers"], "query_params": submitted["query_params"],
                  body_field: request.body_template}
        restored = _restore_tool_settings({block: {name: fields}}, cfg)[block][name]
        # Bind the complete outbound URL and every saved-marker field to this
        # tool. A marker from a clone cannot authorize a different destination.
        if restored["url"] != saved.get("url") or any(
                has_markers(fields[field]) and restored[field] != saved.get(field) for field in fields):
            raise HTTPException(400, "Save the tool destination before testing with a stored credential.")
        # render_url below validates that only operator environment values can
        # supply the authority and encodes every call-data substitution.
        if any(k.lower() == "host" for k in request.headers):
            raise HTTPException(400, "A stored credential requires a fixed tool destination.")
        restored["body_template"] = restored.pop(body_field)
        request = request.model_copy(update=restored)

    stored_values = credential_literals({"tools": {"request": request.model_dump(exclude={"test_values"})}})

    # Merge default test values with provided ones
    test_values = {**DEFAULT_TEST_VALUES,
                   **{item["name"]: item["example"] for item in variable_catalog(request.phase, request.generate_summary)},
                   **request.test_values}
    doc = request.model_dump()
    if request.phase == "post_call":
        doc["payload_template"] = request.body_template
    environments = {match.group(1): get_setting(match.group(1), default="")
                    for template in [request.url, *request.headers.values(), *request.query_params.values(), request.body_template or ""]
                    for match in _PLACEHOLDER.finditer(template) if match.group(1)}
    try:
        prepared = render_request(doc, test_values, request.phase, environ=environments)
    except TemplateError as exc:
        return TestHTTPResponse(success=False, response_time_ms=0, resolved_url="", error=exc.public_message(), **exc.diagnostics())
    
    # Resolve URL with variable substitution
    resolved_url = prepared["url"]
    _validate_http_tool_test_target(resolved_url)
    
    # Build query parameters
    resolved_params = prepared["query_params"]
    
    # Resolve headers
    resolved_headers = prepared["headers"]
    
    method = (request.method or "GET").strip().upper()
    if method not in _SUPPORTED_HTTP_METHODS:
        raise HTTPException(status_code=400, detail=f"Unsupported HTTP method: {method}")

    # Never display or send a stale hidden body for bodyless methods.
    resolved_body = prepared["body"]
    # Never return expanded server credentials in the test response.
    safe_preview = request_preview(prepared)
    safe_preview["url"] = url_origin(resolved_url)
    
    # Prepare the response
    response_data = TestHTTPResponse(
        success=False,
        response_time_ms=0,
        resolved_url=safe_preview.get("url", ""),
        resolved_body=safe_preview.get("body")
    )
    
    # Make the HTTP request
    start_time = time.time()
    timeout_seconds = request.timeout_ms / 1000.0
    
    try:
        follow_redirects = _env_bool("AAVA_HTTP_TOOL_TEST_FOLLOW_REDIRECTS", default=False)
        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False) as client:
            # Prepare request kwargs
            kwargs: Dict[str, Any] = {
                "method": method,
                "url": resolved_url,
                "headers": resolved_headers,
                "params": resolved_params if resolved_params else None,
            }
            
            # GET and HEAD are intentionally bodyless; preserve payloads for
            # body-bearing DELETE/OPTIONS integrations as well as write methods.
            if method in _BODY_CAPABLE_HTTP_METHODS and resolved_body:
                # Check if Content-Type is JSON
                content_type = body_media_type(resolved_headers)
                if content_type == "application/json" or content_type.endswith("+json"):
                    # Parse and send as JSON to ensure proper encoding
                    kwargs["json"] = json.loads(resolved_body)
                else:
                    kwargs["content"] = resolved_body
            
            # Make the request (manual redirects to prevent SSRF bypass via redirect-to-private targets).
            #
            # LOW-T4 (SECURITY, accepted): httpx resolves DNS again here, independently of
            # the getaddrinfo() check in _validate_http_tool_test_target(). That leaves a
            # residual DNS-rebinding TOCTOU window (validate sees a public IP, connect hits a
            # private one). Accepted for this admin-only authenticated endpoint; see the note
            # at the resolve site and docs/Configuration-Reference.md.
            max_hops = 10
            initial_url = httpx.URL(resolved_url)
            initial_origin = (initial_url.scheme, initial_url.raw_host, initial_url.port)
            resp = None
            for _ in range(max_hops + 1):
                resp = await client.request(**kwargs)

                is_redirect = resp.status_code in (301, 302, 303, 307, 308) and bool(resp.headers.get("location"))
                if not (follow_redirects and is_redirect):
                    break

                # Compare HTTPX's actual request origins, including the effective
                # port. Headers, query parameters and bodies can all carry secrets.
                next_url = resp.url.join(resp.headers["location"])
                if (next_url.scheme, next_url.raw_host, next_url.port) != initial_origin:
                    break
                _validate_http_tool_test_target(str(next_url))

                # RFC-ish behavior: 303 always becomes GET.
                if resp.status_code == 303:
                    kwargs["method"] = "GET"
                    kwargs.pop("json", None)
                    kwargs.pop("content", None)
                kwargs["url"] = next_url

            if resp is None:
                raise HTTPException(status_code=400, detail="Request failed: no response received")
            response_data.resolved_url = safe_preview.get("url", "")
            
            response_data.response_time_ms = (time.time() - start_time) * 1000
            response_data.status_code = resp.status_code
            response_data.headers = dict(resp.headers)
            response_data.body_raw = resp.text  # Redact before applying the display limit.
            
            # Try to parse as JSON
            try:
                json_body = resp.json()
                response_data.body = json_body
            except (ValueError, httpx.DecodingError):
                # Not JSON, just use raw text
                response_data.body = resp.text
            
            response_data.success = 200 <= resp.status_code < 300
            
            if not response_data.success:
                response_data.error = f"HTTP {resp.status_code}: {resp.reason_phrase}"
                
    except httpx.TimeoutException:
        response_data.response_time_ms = (time.time() - start_time) * 1000
        response_data.error = f"Request timed out after {request.timeout_ms}ms"
    except httpx.ConnectError:
        response_data.response_time_ms = (time.time() - start_time) * 1000
        response_data.error = "HTTP connection failed"
        response_data.error_code = "http_connection_failed"
    except HTTPException:
        raise
    except Exception:
        response_data.response_time_ms = (time.time() - start_time) * 1000
        response_data.error = "HTTP test request failed"
        response_data.error_code = "http_request_failed"
        logger.warning("HTTP tool test failed")

    # A test receiver may echo credentials in its body or response headers.
    secret_values = set()
    for value in [*environments.values(), *stored_values]:
        if value:
            # Receivers can echo a JSON string or an encoded URL/form value.
            secret_values.update((value, json.dumps(value, ensure_ascii=True)[1:-1],
                                  json.dumps(value, ensure_ascii=False)[1:-1],
                                  quote(value, safe=""), quote_plus(value)))
    numeric_secrets = set()
    for value in secret_values:
        if value[0] in "-0123456789":
            try:
                numeric_secrets.add(json.loads(value))
            except ValueError:
                continue
    secret_values = sorted(secret_values, key=len, reverse=True)
    secret_patterns = []
    for secret in secret_values:
        parts, cursor = [], 0
        for match in re.finditer(r"%[0-9a-fA-F]{2}", secret):
            parts.extend((re.escape(secret[cursor:match.start()]), "(?i:" + match.group(0) + ")"))
            cursor = match.end()
        parts.append(re.escape(secret[cursor:]))
        secret_patterns.append("".join(parts))
    secret_pattern = re.compile("|".join(secret_patterns)) if secret_patterns else None
    def redact(value):
        if isinstance(value, dict):
            return {redact(key): redact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [redact(item) for item in value]
        if type(value) in (int, float) and value in numeric_secrets:
            return "***"
        if isinstance(value, str) and secret_pattern is not None:
            value = secret_pattern.sub("***", value)
        return value
    # The response envelope and mapping schema use fixed protocol keys. Only
    # receiver-controlled keys (in body/headers) can echo a stored value.
    safe_response = response_data.model_dump()
    for field in ("headers", "body", "body_raw", "resolved_body", "resolved_url", "error"):
        safe_response[field] = redact(safe_response[field])
    safe_response["suggested_mappings"] = _extract_json_paths(safe_response["body"])
    if safe_response["body_raw"] is not None:
        safe_response["body_raw"] = safe_response["body_raw"][:10000]
    if isinstance(safe_response["body"], str):
        safe_response["body"] = safe_response["body"][:10000]
    return TestHTTPResponse.model_validate(safe_response)


# ============================================================================
# Managed HTTP tools CRUD (Tools & Capabilities page, programmatic access)
# ----------------------------------------------------------------------------
# Built-in tools live in the Python registry and are not editable. The
# operator-managed tools are the HTTP/webhook integrations stored in the
# ai-agent config under the `tools:` (pre_call / post_call) and
# `in_call_tools:` (in_call) blocks. These endpoints expose them as a proper
# REST resource, persisting through the same validated config pipeline the Raw
# YAML editor uses (see config.persist_config_content).
# ============================================================================

# Tool name: identifier-style, must start with a letter.
_TOOL_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*$")
# Names that are not user-managed HTTP tools.
RESERVED_TOOL_NAMES = {"ai_identity"}

# Built-in tool names reserved against managed HTTP tools. A managed tool is
# stored under `tools:<name>` and registered with the engine under that name,
# so it must never collide with a built-in tool's config-block key or its
# engine-registered (AI-facing) tool name. Mirrors the default tools in
# src/tools/registry.py — keep in sync when built-in tools are added/removed.
# (Augmented at runtime by _reserved_builtin_names() with whatever the live
# tool catalog/registry reports, so newer engine tools are covered too.)
BUILTIN_RESERVED_TOOL_NAMES = frozenset({
    # Built-in tool config-block keys (Tools & Capabilities → Built-in Tools).
    "transfer", "attended_transfer", "cancel_transfer", "hangup_call",
    "leave_voicemail", "check_extension_status",
    "send_email_summary", "request_transcript",
    "update_call_metadata", "record_callback_request",
    "google_calendar", "microsoft_calendar", "calendly_calendar",
    # Engine-registered tool names the AI calls (may differ from config keys).
    "transfer_call", "transfer_to_queue", "live_agent_transfer",
})

_PHASE_TO_KIND = {
    "pre_call": "generic_http_lookup",
    "in_call": "in_call_http_lookup",
    "post_call": "generic_webhook",
}
# Recognized `kind` values per config block.
_TOOLS_BLOCK_KINDS = {"generic_http_lookup", "generic_webhook", "pushover"}
_IN_CALL_BLOCK_KINDS = {"in_call_http_lookup", "pushover", "a2a_agent"}

_SUPPORTED_HTTP_METHODS = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)
_BODY_CAPABLE_HTTP_METHODS = _SUPPORTED_HTTP_METHODS - {"GET", "HEAD"}
_MAX_MANAGED_TOOL_TIMEOUT_MS = 300_000
_MAX_FAREWELL_DELAY_SEC = 300.0

ToolPhase = Literal["pre_call", "in_call", "post_call"]

# Optional fields carried through to the stored tool doc as-is when provided.
_PASSTHROUGH_FIELDS = (
    "query_params",
    "body_template",
    "payload_template",
    "output_variables",
    "call_metadata_fields",
    "hold_audio_file",
    "hold_audio_threshold_ms",
    "generate_summary",
    "summary_provider",
    "summary_max_words",
    "summary_timeout_ms",
    "summary_prompt",
    "summary_failure_policy",
    "description",
    "return_raw_json",
    "error_message",
)


def _validate_managed_tool_url(value: str) -> str:
    """Validate a managed HTTP tool URL while allowing an env-backed base URL."""
    url = str(value or "").strip()
    if not url:
        raise ValueError("url must not be empty")

    # A full base URL may be supplied from the environment, for example
    # ${CRM_BASE_URL}/contacts/{caller_number}. Runtime substitution resolves it
    # before the request is made.
    if re.match(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}(?:/|$)", url):
        return url

    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("url must be an absolute http(s) URL or start with ${ENV_VAR}")
    return url


def _normalize_managed_tool_method(value: Optional[str]) -> Optional[str]:
    """Normalize and validate an explicitly supplied HTTP method."""
    if value is None:
        return None
    method = str(value).strip().upper()
    if method not in _SUPPORTED_HTTP_METHODS:
        allowed = ", ".join(sorted(_SUPPORTED_HTTP_METHODS))
        raise ValueError(f"method must be one of: {allowed}")
    return method


def _validate_managed_tool_timeout(value: Optional[int]) -> Optional[int]:
    """Validate a managed-tool timeout while preserving phase defaults."""
    if value is None:
        return None
    if value <= 0 or value > _MAX_MANAGED_TOOL_TIMEOUT_MS:
        raise ValueError(
            f"timeout_ms must be between 1 and {_MAX_MANAGED_TOOL_TIMEOUT_MS}"
        )
    return value


class ManagedToolParameter(BaseModel):
    name: str
    type: str = "string"
    description: str = ""
    required: bool = False


class ManagedCallMetadataField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    persist: StrictBool = False
    correctable: StrictBool = False
    description: str = ""
    max_length: int = 1024

    @model_validator(mode="after")
    def validate_policy(self):
        if self.correctable and not self.persist:
            raise ValueError("correctable requires persist=true")
        if len(self.description) > 240:
            raise ValueError("description must be 240 characters or fewer")
        if not 1 <= self.max_length <= 1024:
            raise ValueError("max_length must be between 1 and 1024")
        return self


class ManagedToolWrite(BaseModel):
    """Body for create (POST) and full replace (PUT)."""
    name: Optional[str] = None  # required for POST; taken from path on PUT
    phase: ToolPhase
    url: Optional[str | StoredURL] = None
    enabled: bool = True
    is_global: bool = False
    kind: Optional[str] = None
    method: Optional[str] = None
    timeout_ms: Optional[int] = None
    headers: Dict[str, str | StoredSecret] = {}
    query_params: Optional[Dict[str, str | StoredSecret]] = None
    body_template: Optional[str] = None
    payload_template: Optional[str] = None
    output_variables: Optional[Dict[str, str]] = None
    call_metadata_fields: Optional[Dict[str, ManagedCallMetadataField]] = None
    hold_audio_file: Optional[str] = None
    hold_audio_threshold_ms: Optional[int] = None
    generate_summary: Optional[bool] = None
    summary_provider: Optional[str] = None
    summary_max_words: Optional[int] = None
    summary_timeout_ms: Optional[int] = None
    summary_prompt: Optional[str] = None
    summary_failure_policy: Optional[Literal["continue", "abort"]] = None
    description: Optional[str] = None
    parameters: Optional[List[ManagedToolParameter]] = None
    return_raw_json: Optional[bool] = None
    error_message: Optional[str] = None
    agent_url: Optional[str | StoredURL] = None
    bearer_token_file: Optional[str] = None
    bearer_token_env: Optional[str] = None
    poll_interval_ms: Optional[int] = None
    max_input_chars: Optional[int] = None
    max_response_chars: Optional[int] = None

    recipients: Optional[Dict[str, Any]] = None
    token_file: Optional[str] = None
    key_file: Optional[str] = None
    recipient_label: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    priority: Optional[int] = None
    sound: Optional[str] = None
    destination_key: Optional[str] = None
    suppress_after_tool: Optional[str] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return _validate_managed_tool_url(value) if isinstance(value, str) and not has_markers(value) else value

    @field_validator("method")
    @classmethod
    def validate_method(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_managed_tool_method(value)

    @field_validator("timeout_ms")
    @classmethod
    def validate_timeout(cls, value: Optional[int]) -> Optional[int]:
        return _validate_managed_tool_timeout(value)

    @field_validator("summary_max_words")
    @classmethod
    def validate_summary_words(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and not 10 <= value <= 1000:
            raise ValueError("summary_max_words must be between 10 and 1000")
        return value

    @field_validator("summary_timeout_ms")
    @classmethod
    def validate_summary_timeout(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and not 1000 <= value <= 120000:
            raise ValueError("summary_timeout_ms must be between 1000 and 120000")
        return value

    @field_validator("summary_provider")
    @classmethod
    def validate_summary_provider(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        normalized = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}_llm", normalized):
            raise ValueError("summary_provider must reference a configured *_llm component")
        return normalized

    @field_validator("summary_prompt")
    @classmethod
    def validate_summary_prompt(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not value.strip() or len(value) > 8000:
            raise ValueError("summary_prompt must be between 1 and 8000 characters")
        try:
            fields = {name for _, name, _, _ in Formatter().parse(value) if name is not None}
        except ValueError as exc:
            raise ValueError("summary_prompt contains invalid braces") from exc
        if fields - {"max_words"}:
            raise ValueError("summary_prompt only supports the {max_words} placeholder")
        return value


class ManagedToolPatch(BaseModel):
    """Body for partial update (PATCH). All fields optional."""
    phase: Optional[ToolPhase] = None
    url: Optional[str | StoredURL] = None
    enabled: Optional[bool] = None
    is_global: Optional[bool] = None
    kind: Optional[str] = None
    method: Optional[str] = None
    timeout_ms: Optional[int] = None
    headers: Optional[Dict[str, str | StoredSecret]] = None
    query_params: Optional[Dict[str, str | StoredSecret]] = None
    body_template: Optional[str] = None
    payload_template: Optional[str] = None
    output_variables: Optional[Dict[str, str]] = None
    call_metadata_fields: Optional[Dict[str, ManagedCallMetadataField]] = None
    hold_audio_file: Optional[str] = None
    hold_audio_threshold_ms: Optional[int] = None
    generate_summary: Optional[bool] = None
    summary_provider: Optional[str] = None
    summary_max_words: Optional[int] = None
    summary_timeout_ms: Optional[int] = None
    summary_prompt: Optional[str] = None
    summary_failure_policy: Optional[Literal["continue", "abort"]] = None
    description: Optional[str] = None
    parameters: Optional[List[ManagedToolParameter]] = None
    return_raw_json: Optional[bool] = None
    error_message: Optional[str] = None
    agent_url: Optional[str | StoredURL] = None
    bearer_token_file: Optional[str] = None
    bearer_token_env: Optional[str] = None
    poll_interval_ms: Optional[int] = None
    max_input_chars: Optional[int] = None
    max_response_chars: Optional[int] = None

    recipients: Optional[Dict[str, Any]] = None
    token_file: Optional[str] = None
    key_file: Optional[str] = None
    recipient_label: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    priority: Optional[int] = None
    sound: Optional[str] = None
    destination_key: Optional[str] = None
    suppress_after_tool: Optional[str] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_managed_tool_url(value) if isinstance(value, str) and not has_markers(value) else value

    @field_validator("method")
    @classmethod
    def validate_method(cls, value: Optional[str]) -> Optional[str]:
        return _normalize_managed_tool_method(value)

    @field_validator("timeout_ms")
    @classmethod
    def validate_timeout(cls, value: Optional[int]) -> Optional[int]:
        return _validate_managed_tool_timeout(value)

    @field_validator("summary_max_words")
    @classmethod
    def validate_summary_words(cls, value: Optional[int]) -> Optional[int]:
        return ManagedToolWrite.validate_summary_words(value)

    @field_validator("summary_timeout_ms")
    @classmethod
    def validate_summary_timeout(cls, value: Optional[int]) -> Optional[int]:
        return ManagedToolWrite.validate_summary_timeout(value)

    @field_validator("summary_provider")
    @classmethod
    def validate_summary_provider(cls, value: Optional[str]) -> Optional[str]:
        return ManagedToolWrite.validate_summary_provider(value)

    @field_validator("summary_prompt")
    @classmethod
    def validate_summary_prompt(cls, value: Optional[str]) -> Optional[str]:
        return ManagedToolWrite.validate_summary_prompt(value)

    @model_validator(mode="after")
    def reject_null_required_fields(self):
        # Omitted fields mean "leave unchanged". Explicit null is not valid for
        # fields required by a runnable managed-tool definition.
        for field in ("phase", "url", "enabled", "is_global"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} must not be null")
        return self


class ManagedToolOut(BaseModel):
    name: str
    phase: str
    kind: str
    block: str  # "tools" | "in_call_tools"
    enabled: bool
    is_global: bool
    config: Dict[str, Any]
    apply_required: Optional[bool] = None
    restart_required: Optional[bool] = None
    recommended_apply_method: Optional[str] = None
    apply_plan: Optional[List[Dict[str, str]]] = None


class ManagedToolDeleteOut(BaseModel):
    name: str
    deleted: bool = True
    apply_required: bool
    restart_required: bool
    recommended_apply_method: str
    apply_plan: List[Dict[str, str]] = Field(default_factory=list)


def _kind_for_phase(phase: str) -> str:
    return _PHASE_TO_KIND.get(phase, "generic_http_lookup")


def _block_for_phase(phase: str) -> str:
    return "in_call_tools" if phase == "in_call" else "tools"


def _phase_for(block: str, doc: Dict[str, Any]) -> str:
    if block == "in_call_tools":
        return "in_call"
    phase = str(doc.get("phase") or "").strip()
    if phase:
        return phase
    if str(doc.get("kind") or "").strip() == "generic_webhook":
        return "post_call"
    return "pre_call"


def _is_managed_tool(block: str, name: str, doc: Any) -> bool:
    """True if a config entry is an operator-managed HTTP tool (not a builtin/identity)."""
    if not isinstance(doc, dict) or name in RESERVED_TOOL_NAMES:
        return False
    if block == "in_call_tools":
        kind = str(doc.get("kind") or "in_call_http_lookup").strip()
        return kind in _IN_CALL_BLOCK_KINDS or str(doc.get("phase") or "").strip() == "in_call"
    return str(doc.get("kind") or "").strip() in _TOOLS_BLOCK_KINDS


def _iter_managed_tools(cfg: Dict[str, Any]):
    for block in ("tools", "in_call_tools"):
        section = cfg.get(block)
        if not isinstance(section, dict):
            continue
        for name, doc in section.items():
            if isinstance(name, str) and _is_managed_tool(block, name, doc):
                yield block, name, doc


def _find_managed_tool(cfg: Dict[str, Any], name: str):
    for block, n, doc in _iter_managed_tools(cfg):
        if n == name:
            return block, doc
    return None, None


def _raw_name_exists(cfg: Dict[str, Any], name: str) -> bool:
    """True if the name is present in either tools block (managed or not)."""
    for block in ("tools", "in_call_tools"):
        section = cfg.get(block)
        if isinstance(section, dict) and name in section:
            return True
    return False


def _remove_tool_everywhere(cfg: Dict[str, Any], name: str) -> None:
    for block in ("tools", "in_call_tools"):
        section = cfg.get(block)
        if isinstance(section, dict) and name in section:
            del section[name]


_reserved_builtin_cache: Optional[frozenset] = None


def _reserved_builtin_names() -> frozenset:
    """Built-in tool names reserved against managed HTTP tools.

    Returns the static ``BUILTIN_RESERVED_TOOL_NAMES`` set augmented, best-effort,
    with whatever the local tool registry reports (so engine tools added after
    this module was written are also covered). The registry probe runs at most
    once per process and silently falls back to the static set on any failure.
    """
    global _reserved_builtin_cache
    if _reserved_builtin_cache is not None:
        return _reserved_builtin_cache

    names = set(BUILTIN_RESERVED_TOOL_NAMES)
    try:
        project_root = os.environ.get("PROJECT_ROOT")
        if not project_root:
            here = os.path.abspath(os.path.dirname(__file__))
            project_root = os.path.abspath(os.path.join(here, "..", "..", "..", ".."))
        import sys
        if project_root and project_root not in sys.path:
            sys.path.insert(0, project_root)
        from src.tools.registry import ToolRegistry  # type: ignore
        probe = ToolRegistry.isolated()
        probe.initialize_default_tools()
        for d in probe.get_definitions():
            n = str(getattr(d, "name", "") or "").strip()
            if n and not n.startswith("mcp_"):
                names.add(n)
    except Exception:
        logger.debug("Built-in tool name probe failed; using static reserved set")

    _reserved_builtin_cache = frozenset(names)
    return _reserved_builtin_cache


def _validate_tool_name(name: str, *, max_length: Optional[int] = None) -> None:
    if not name or not _TOOL_NAME_RE.match(name):
        raise HTTPException(
            status_code=422,
            detail="Invalid tool name: use letters, digits and underscores, and start with a letter",
        )
    if max_length is not None and len(name) > max_length:
        raise HTTPException(status_code=422, detail=f"Pushover tool names must be at most {max_length} characters")
    if name in RESERVED_TOOL_NAMES:
        raise HTTPException(status_code=422, detail=f"'{name}' is a reserved tool name")
    if name.startswith("mcp_"):
        raise HTTPException(status_code=422, detail="Tool names starting with 'mcp_' are reserved for MCP tools")
    if name in _reserved_builtin_names():
        raise HTTPException(
            status_code=422,
            detail=f"'{name}' is a built-in tool name and cannot be used for a managed HTTP tool",
        )


def _resolve_kind(phase: str, kind: Optional[str]) -> str:
    """Return the canonical ``kind`` for ``phase``.

    If the client supplied a ``kind``, it must match the phase's canonical kind;
    a mismatched or unknown value is rejected with 422. An empty/missing value
    is derived from the phase.
    """
    if kind == "a2a_agent":
        if phase != "in_call":
            raise HTTPException(422, "A2A tools only support the in-call phase")
        return kind
    if kind == "pushover":
        return "pushover"
    expected = _kind_for_phase(phase)
    if kind is not None:
        supplied = str(kind).strip()
        if supplied and supplied != expected:
            raise HTTPException(
                status_code=422,
                detail=f"kind '{kind}' is invalid for phase '{phase}'; expected '{expected}'",
            )
    return expected


def _build_tool_doc(data: Dict[str, Any], phase: str) -> Dict[str, Any]:
    """Build the stored tool config dict from validated input (None values dropped)."""
    if data.get("kind") == "a2a_agent":
        from services.a2a_tools import validate_document
        doc = {key: value for key, value in data.items() if value is not None and key not in {"name", "method", "headers"}}
        previous = ((_load_cfg().get("in_call_tools") or {}).get(data.get("name")) or {})
        return validate_document(data.get("name") or "a2a_tool", {**doc, "phase": phase}, previous)
    if data.get("kind") == "pushover":
        from src.integrations.pushover import PushoverToolConfig
        from src.integrations.pushover_templates import review_templates
        review = review_templates(data, phase)
        error = next((issue for issue in review["issues"] if issue["severity"] == "error"), None)
        if error:
            raise HTTPException(status_code=422, detail=error)
        allowed = set(PushoverToolConfig.model_fields)
        try:
            http_only = (
                "url", "headers", "parameters", "query_params", "body_template",
                "payload_template", "output_variables", "call_metadata_fields",
                "hold_audio_file", "hold_audio_threshold_ms", "return_raw_json", "error_message",
            )
            if any(data.get(key) for key in http_only) or data.get("method") not in (None, "", "POST"):
                raise ValueError()
            return PushoverToolConfig.model_validate({key: value for key, value in {**data, "phase": phase}.items() if key in allowed and value is not None}).model_dump()
        except Exception:
            raise HTTPException(status_code=422, detail="Invalid Pushover tool settings, templates or summary provider") from None
    if not data.get("url"):
        raise HTTPException(status_code=422, detail="HTTP tools require a URL")
    method = (data.get("method") or ("GET" if phase == "pre_call" else "POST"))
    timeout = data.get("timeout_ms")
    if timeout is None:
        timeout = 2000 if phase == "pre_call" else 5000

    doc: Dict[str, Any] = {
        "kind": _resolve_kind(phase, data.get("kind")),
        "phase": phase,
        "enabled": bool(data.get("enabled", True)),
        "is_global": bool(data.get("is_global", False)),
        "timeout_ms": int(timeout),
        "url": data["url"],
        "method": str(method).upper(),
        "headers": data.get("headers") or {},
    }
    for field in _PASSTHROUGH_FIELDS:
        if data.get(field) is not None:
            doc[field] = data[field]
    if doc["method"] not in _BODY_CAPABLE_HTTP_METHODS:
        doc.pop("body_template", None)
        doc.pop("payload_template", None)
    params = data.get("parameters")
    if params is not None:
        doc["parameters"] = [
            p if isinstance(p, dict) else p.model_dump() for p in params
        ]
    raw_metadata_fields = doc.get("call_metadata_fields")
    if raw_metadata_fields is not None:
        if phase != "pre_call":
            raise HTTPException(status_code=422, detail="call_metadata_fields is only valid for pre-call tools")
        from src.core.call_metadata import CallMetadataValidationError, normalize_call_metadata_policy

        try:
            doc["call_metadata_fields"] = normalize_call_metadata_policy(
                raw_metadata_fields,
                output_variables=doc.get("output_variables") or {},
            )
        except CallMetadataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    _validate_http_tool_template(doc, phase)
    return doc


def _restore_tool_settings(data, current):
    try:
        return restore_config(data, current)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _load_cfg() -> Dict[str, Any]:
    cfg = config_api._read_merged_config_dict() or {}
    if not isinstance(cfg, dict):
        cfg = {}
    return cfg


def _begin_config_edit():
    current = _load_cfg()
    return current, deepcopy(current)


async def _persist_cfg(cfg: Dict[str, Any], previous: Optional[dict] = None) -> dict:
    def save():
        with config_api._CONFIG_UPDATE_LOCK:
            if previous is not None and not config_api._same(previous, _load_cfg()):
                raise HTTPException(409, "Configuration changed during this edit. Reload and retry.")
            content = yaml.safe_dump(cfg, default_flow_style=False, sort_keys=False)
            return config_api.persist_config_content(content)
    result = await asyncio.to_thread(save)
    return await config_api.reconcile_apply_result_with_engine_state(result)


def _apply_metadata(result: Optional[dict]) -> Dict[str, Any]:
    result = result or {}
    apply_required = bool(result.get("apply_required", True))
    restart_required = bool(result.get("restart_required", False))
    method = str(
        result.get("recommended_apply_method")
        or ("restart" if restart_required else "hot_reload" if apply_required else "none")
    )
    raw_plan = result.get("apply_plan")
    if raw_plan is None:
        if method == "none":
            raw_plan = []
        else:
            raw_plan = [{
                "service": "ai_engine",
                "method": "restart" if method == "restart" else "hot_reload",
                "endpoint": (
                    "/api/system/containers/ai_engine/restart"
                    if method == "restart"
                    else "/api/system/containers/ai_engine/reload"
                ),
            }]
    return {
        "apply_required": apply_required,
        "restart_required": restart_required,
        "recommended_apply_method": method,
        "apply_plan": list(raw_plan),
    }


def _to_out(
    block: str,
    name: str,
    doc: Dict[str, Any],
    apply_result: Optional[dict] = None,
) -> ManagedToolOut:
    phase = _phase_for(block, doc)
    safe_doc = config_api.public_config({block: {name: doc}})[block][name]
    return ManagedToolOut(
        name=name,
        phase=phase,
        kind=str(doc.get("kind") or _kind_for_phase(phase)),
        block=block,
        enabled=bool(doc.get("enabled", True)),
        is_global=bool(doc.get("is_global", False)),
        config=safe_doc,
        **(_apply_metadata(apply_result) if apply_result is not None else {}),
    )


async def _validate_summary_provider_selection(doc: Dict[str, Any]) -> None:
    """Reject an explicit summary provider that cannot run before persistence."""
    if doc.get("phase") == "in_call":
        from src.tools.summary import summary_prompt
        try:
            summary_prompt(doc.get("summary_prompt"), doc.get("summary_max_words") or 100)
        except (ValueError, TypeError):
            raise HTTPException(status_code=422, detail="In-call summary_prompt only supports the plain {max_words} placeholder") from None
    if not doc.get("generate_summary"):
        return
    provider_key = str(doc.get("summary_provider") or "").strip()
    if not provider_key:
        # Only post-call configurations retain the legacy behavior.
        if doc.get("phase") == "in_call" or doc.get("kind") in {"in_call_http_lookup", "pushover"}:
            raise HTTPException(status_code=422, detail="Select an explicit summary provider")
        return

    catalog = await config_api.get_llm_provider_options()
    options = catalog.get("providers", []) if isinstance(catalog, dict) else []
    selected = next(
        (item for item in options if isinstance(item, dict) and item.get("key") == provider_key),
        None,
    )
    if selected is None:
        raise HTTPException(
            status_code=422,
            detail=f"Summary provider '{provider_key}' is not configured or enabled",
        )
    if not selected.get("enabled", True):
        raise HTTPException(
            status_code=422,
            detail=f"Summary provider '{provider_key}' is disabled",
        )
    if not selected.get("ready"):
        raise HTTPException(
            status_code=422,
            detail=f"Summary provider '{provider_key}' has no usable credentials",
        )


@router.get("/managed", response_model=List[ManagedToolOut])
async def list_managed_tools():
    """List operator-managed HTTP tools (pre_call lookups, in_call tools, post_call webhooks)."""
    cfg = _load_cfg()
    return [_to_out(block, name, doc) for block, name, doc in _iter_managed_tools(cfg)]


@router.post("/managed", status_code=201, response_model=ManagedToolOut)
async def create_managed_tool(body: ManagedToolWrite):
    """Create a new managed HTTP tool and persist it to the config."""
    name = (body.name or "").strip()
    _validate_tool_name(name, max_length=64 if body.kind in {"pushover", "a2a_agent"} else None)

    previous, cfg = _begin_config_edit()
    if _raw_name_exists(cfg, name):
        raise HTTPException(status_code=409, detail=f"A tool named '{name}' already exists")

    block = _block_for_phase(body.phase)
    data = _restore_tool_settings({block: {name: body.model_dump(exclude_none=True)}}, cfg)[block][name]
    doc = _build_tool_doc({**data, "name": name}, body.phase)
    await _validate_summary_provider_selection(doc)

    section = cfg.setdefault(block, {})
    if not isinstance(section, dict):
        raise HTTPException(status_code=500, detail=f"Config '{block}' block is not a mapping")
    section[name] = doc

    apply_result = await _persist_cfg(cfg, previous)
    return _to_out(block, name, doc, apply_result)


@router.get("/managed/{name}", response_model=ManagedToolOut)
async def get_managed_tool(name: str):
    """Fetch a single managed HTTP tool by name."""
    cfg = _load_cfg()
    block, doc = _find_managed_tool(cfg, name)
    if block is None:
        raise HTTPException(status_code=404, detail=f"Tool '{name}' not found")
    return _to_out(block, name, doc)


@router.put("/managed/{name}", response_model=ManagedToolOut)
async def replace_managed_tool(name: str, body: ManagedToolWrite):
    """Replace a managed HTTP tool's full configuration (changing phase moves it between blocks)."""
    _validate_tool_name(name, max_length=64 if body.kind in {"pushover", "a2a_agent"} else None)
    previous, cfg = _begin_config_edit()
    cur_block, current = _find_managed_tool(cfg, name)
    if cur_block is None:
        raise HTTPException(status_code=404, detail=f"Tool '{name}' not found")

    target_block = _block_for_phase(body.phase)
    data = _restore_tool_settings({cur_block: {name: body.model_dump(exclude_none=True)}}, cfg)[cur_block][name]
    doc = _build_tool_doc({**data, "name": name}, body.phase)
    await _validate_summary_provider_selection(doc)

    _remove_tool_everywhere(cfg, name)
    section = cfg.setdefault(target_block, {})
    if not isinstance(section, dict):
        raise HTTPException(status_code=500, detail=f"Config '{target_block}' block is not a mapping")
    section[name] = doc

    apply_result = await _persist_cfg(cfg, previous)
    return _to_out(target_block, name, doc, apply_result)


@router.patch("/managed/{name}", response_model=ManagedToolOut)
async def patch_managed_tool(name: str, body: ManagedToolPatch):
    """Partially update a managed HTTP tool. Only provided fields change."""
    previous, cfg = _begin_config_edit()
    cur_block, cur_doc = _find_managed_tool(cfg, name)
    if cur_block is None:
        raise HTTPException(status_code=404, detail=f"Tool '{name}' not found")

    patch = body.model_dump(exclude_unset=True)
    # Omitted PATCH fields keep their stored credentials just as echoed
    # placeholders do. Resolve the effective document before accepting a move.
    baseline = mask_config({cur_block: {name: cur_doc}}, raw=True)[cur_block][name]
    effective = {cur_block: {name: {**baseline, **patch}}}
    resolved = _restore_tool_settings(effective, cfg)[cur_block][name]
    patch = {key: resolved[key] for key in patch}

    if "parameters" in patch and patch["parameters"] is not None:
        patch["parameters"] = [
            p if isinstance(p, dict) else p.model_dump() for p in patch["parameters"]
        ]

    old_phase = _phase_for(cur_block, cur_doc)
    new_phase = patch.get("phase") or old_phase

    merged = dict(cur_doc)
    # JSON null clears optional configuration rather than persisting values that
    # runtime factories expect to be mappings/lists/strings. Required fields are
    # rejected by ManagedToolPatch above.
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    merged["phase"] = new_phase
    # Always normalize kind to the canonical value for the (possibly new) phase,
    # rejecting any mismatched client-supplied kind.
    current_kind = cur_doc.get("kind")
    requested_kind = patch.get("kind")
    if current_kind == "a2a_agent":
        from services.a2a_tools import validate_document
        if requested_kind not in (None, "a2a_agent") or new_phase != "in_call":
            raise HTTPException(422, "A2A tool type and phase cannot change")
        validate_document(name, merged, cur_doc)
        cfg[cur_block][name] = merged
        apply_result = await _persist_cfg(cfg, previous)
        return _to_out(cur_block, name, merged, apply_result)
    if current_kind == "pushover" and requested_kind not in (None, "", "pushover"):
        raise HTTPException(status_code=422, detail="kind cannot be changed for a Pushover tool")
    merged["kind"] = _resolve_kind(
        new_phase, requested_kind or ("pushover" if current_kind == "pushover" else None)
    )
    if merged["kind"] != "pushover":
        merged["method"] = str(
            merged.get("method") or ("GET" if new_phase == "pre_call" else "POST")
        ).upper()
        if merged["method"] not in _BODY_CAPABLE_HTTP_METHODS:
            merged.pop("body_template", None)
            merged.pop("payload_template", None)

    raw_metadata_fields = merged.get("call_metadata_fields")
    if merged["kind"] != "pushover" and raw_metadata_fields is not None:
        if new_phase != "pre_call":
            raise HTTPException(status_code=422, detail="call_metadata_fields is only valid for pre-call tools")
        from src.core.call_metadata import CallMetadataValidationError, normalize_call_metadata_policy

        try:
            merged["call_metadata_fields"] = normalize_call_metadata_policy(
                raw_metadata_fields,
                output_variables=merged.get("output_variables") or {},
            )
        except CallMetadataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    if merged["kind"] == "pushover":
        _validate_tool_name(name, max_length=64)
        if "recipients" in patch and patch["recipients"] is None:
            merged["recipients"] = {}
        merged = _build_tool_doc(merged, new_phase)
    _validate_http_tool_template(merged, new_phase)
    await _validate_summary_provider_selection(merged)

    target_block = _block_for_phase(new_phase)
    _remove_tool_everywhere(cfg, name)
    section = cfg.setdefault(target_block, {})
    if not isinstance(section, dict):
        raise HTTPException(status_code=500, detail=f"Config '{target_block}' block is not a mapping")
    section[name] = merged

    apply_result = await _persist_cfg(cfg, previous)
    return _to_out(target_block, name, merged, apply_result)


@router.delete("/managed/{name}", response_model=ManagedToolDeleteOut)
async def delete_managed_tool(name: str):
    """Delete a managed HTTP tool from the config."""
    previous, cfg = _begin_config_edit()
    block, _ = _find_managed_tool(cfg, name)
    if block is None:
        raise HTTPException(status_code=404, detail=f"Tool '{name}' not found")
    _remove_tool_everywhere(cfg, name)
    apply_result = await _persist_cfg(cfg, previous)
    return ManagedToolDeleteOut(name=name, **_apply_metadata(apply_result))


# ============================================================================
# Built-in tools (Tools & Capabilities → "Built-in Tools" section)
# ----------------------------------------------------------------------------
# Built-in tools are the engine-registered telephony/business tools (transfer,
# hangup, voicemail, email, calendars, ...). They live under the config
# `tools:` block alongside `ai_identity` and the managed HTTP tools, but each
# has its own heterogeneous schema owned by the engine. Rather than re-declare
# those schemas here (which would drift), these endpoints expose each built-in
# tool's config as a free-form document. Validation happens at persist time
# against the engine's AppConfig schema (see config.persist_config_content).
#
# The canonical name list mirrors the engine registry (src/tools/registry.py)
# and the Admin UI's built-in tool set.
# ============================================================================

# Built-in tool config keys, in display order. Keep in sync with the engine
# registry's default tools and the Admin UI built-in section.
BUILTIN_TOOL_NAMES = (
    "transfer",
    "attended_transfer",
    "cancel_transfer",
    "hangup_call",
    "leave_voicemail",
    # Engine-registered built-in (src/tools/telephony/check_extension_status.py);
    # reads its config from tools.check_extension_status, so it is a first-class
    # built-in managed via /api/tools/builtin/{name}, not a generic tools setting.
    "check_extension_status",
    "send_email_summary",
    "request_transcript",
    "google_calendar",
    "microsoft_calendar",
    "calendly_calendar",
)
_BUILTIN_TOOL_SET = frozenset(BUILTIN_TOOL_NAMES)

# Deprecated root-level key retained for existing API clients and saved YAML.
_FAREWELL_DELAY_KEY = "farewell_hangup_delay_sec"


class BuiltinToolOut(BaseModel):
    name: str
    enabled: bool
    configured: bool  # whether the tool currently has a config entry
    config: Dict[str, Any]


class ToolsSettingsOut(BaseModel):
    """Tools-block scalar/structural settings that are not individual tools."""
    farewell_hangup_delay_sec: Optional[float] = Field(
        default=None,
        description="Deprecated and ignored by the engine; retained for compatibility.",
        deprecated=True,
    )
    settings: Dict[str, Any]  # remaining tools-block keys (extensions, default_action_timeout, ...)


def _deep_merge(base: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``patch`` into ``base`` (returns a new dict).

    Nested mappings are merged key-by-key; any non-mapping value (including
    lists) replaces wholesale. A value of ``None`` deletes the key.
    """
    out = dict(base)
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _validate_builtin_name(name: str) -> None:
    if name not in _BUILTIN_TOOL_SET:
        raise HTTPException(
            status_code=404,
            detail=f"'{name}' is not a built-in tool. Known: {', '.join(BUILTIN_TOOL_NAMES)}",
        )


def _builtin_to_out(name: str, cfg: Dict[str, Any]) -> BuiltinToolOut:
    tools = cfg.get("tools")
    doc = tools.get(name) if isinstance(tools, dict) else None
    configured = isinstance(doc, dict)
    doc = doc if configured else {}
    if name == "calendly_calendar":
        from src.tools.business.calendly_client import public_config
        doc = public_config(doc)
    return BuiltinToolOut(
        name=name,
        enabled=bool(doc.get("enabled", False)),
        configured=configured,
        config=mask_config({"tools": {name: doc}})["tools"][name],
    )


def _non_tool_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Keys in the tools block that are neither built-in tools, managed HTTP
    tools, nor the ai_identity entry (e.g. extensions, default_action_timeout)."""
    tools = cfg.get("tools")
    if not isinstance(tools, dict):
        return {}
    managed = {n for _, n, _ in _iter_managed_tools(cfg)}
    out: Dict[str, Any] = {}
    for k, v in tools.items():
        if k in _BUILTIN_TOOL_SET or k in managed or k in RESERVED_TOOL_NAMES:
            continue
        out[k] = v
    return out


@router.get("/builtin", response_model=List[BuiltinToolOut])
async def list_builtin_tools():
    """List built-in tools with their current enabled state and config."""
    cfg = _load_cfg()
    return [_builtin_to_out(name, cfg) for name in BUILTIN_TOOL_NAMES]


@router.get("/builtin/{name}", response_model=BuiltinToolOut)
async def get_builtin_tool(name: str):
    """Fetch a single built-in tool's config."""
    _validate_builtin_name(name)
    return _builtin_to_out(name, _load_cfg())


@router.patch("/builtin/{name}", response_model=BuiltinToolOut)
async def patch_builtin_tool(name: str, body: Dict[str, Any]):
    """Partially update a built-in tool's config (deep merge).

    The request body is the tool config fragment, e.g. ``{"enabled": true}`` or
    ``{"farewell_message": "Goodbye"}``. Nested mappings merge recursively; a
    field set to ``null`` removes it.
    """
    _validate_builtin_name(name)
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Request body must be a JSON object")
    previous, cfg = _begin_config_edit()
    tools = cfg.setdefault("tools", {})
    if not isinstance(tools, dict):
        raise HTTPException(status_code=500, detail="Config 'tools' block is not a mapping")
    current = tools.get(name)
    baseline = mask_config({"tools": {name: current or {}}}, raw=True)["tools"][name]
    merged = _deep_merge(baseline, body)
    tools[name] = _restore_tool_settings({"tools": {name: merged}}, previous)["tools"][name]
    await _persist_cfg(cfg, previous)
    return _builtin_to_out(name, cfg)


@router.put("/builtin/{name}", response_model=BuiltinToolOut)
async def replace_builtin_tool(name: str, body: Dict[str, Any]):
    """Replace a built-in tool's config entirely with the request body."""
    _validate_builtin_name(name)
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Request body must be a JSON object")
    previous, cfg = _begin_config_edit()
    tools = cfg.setdefault("tools", {})
    if not isinstance(tools, dict):
        raise HTTPException(status_code=500, detail="Config 'tools' block is not a mapping")
    tools[name] = _restore_tool_settings({"tools": {name: body}}, previous)["tools"][name]
    await _persist_cfg(cfg, previous)
    return _builtin_to_out(name, cfg)


@router.get("/settings", response_model=ToolsSettingsOut)
async def get_tools_settings():
    """Read tools-block settings that are not individual tools.

    Includes the deprecated, runtime-ignored root-level ``farewell_hangup_delay_sec`` and any tools-block
    keys that are neither built-in nor managed HTTP tools (e.g. ``extensions``,
    ``default_action_timeout``).
    """
    cfg = _load_cfg()
    delay = cfg.get(_FAREWELL_DELAY_KEY)
    return ToolsSettingsOut(
        farewell_hangup_delay_sec=delay if isinstance(delay, (int, float)) else None,
        settings=mask_config({"tools": _non_tool_settings(cfg)})["tools"],
    )


@router.patch("/settings", response_model=ToolsSettingsOut)
async def patch_tools_settings(body: Dict[str, Any]):
    """Update tools-block settings.

    ``farewell_hangup_delay_sec`` is deprecated and ignored by the engine.
    For compatibility, it is still written at config root when present; all
    other keys are deep-merged into the tools block. Set a key to ``null`` to
    remove it.
    """
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Request body must be a JSON object")
    previous, cfg = _begin_config_edit()

    patch = dict(body)
    if _FAREWELL_DELAY_KEY in patch:
        delay = patch.pop(_FAREWELL_DELAY_KEY)
        if delay is None:
            cfg.pop(_FAREWELL_DELAY_KEY, None)
        else:
            try:
                parsed_delay = float(delay)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{_FAREWELL_DELAY_KEY} must be a number") from None
            if not math.isfinite(parsed_delay) or not 0 <= parsed_delay <= _MAX_FAREWELL_DELAY_SEC:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"{_FAREWELL_DELAY_KEY} must be a finite number between "
                        f"0 and {_MAX_FAREWELL_DELAY_SEC:g} seconds"
                    ),
                )
            cfg[_FAREWELL_DELAY_KEY] = parsed_delay

    if patch:
        tools = cfg.setdefault("tools", {})
        if not isinstance(tools, dict):
            raise HTTPException(status_code=500, detail="Config 'tools' block is not a mapping")
        # Guard: this resource edits tools-block *settings* (e.g. extensions,
        # default_action_timeout) only. It must never create or modify a tool —
        # tools go through the dedicated /builtin and /managed endpoints, which
        # validate names (_validate_tool_name) and shapes (_resolve_kind). Reject
        # any key that is, or masquerades as, a tool so the settings surface can't
        # be used as a back door around those validations.
        managed = {n for _, n, _ in _iter_managed_tools(cfg)}
        reserved_builtin = _reserved_builtin_names()
        for k, v in patch.items():
            if k in _BUILTIN_TOOL_SET:
                raise HTTPException(status_code=422, detail=f"'{k}' is a built-in tool; use PATCH /builtin/{k}")
            if k in managed:
                raise HTTPException(status_code=422, detail=f"'{k}' is a managed HTTP tool; use PATCH /managed/{k}")
            if k in RESERVED_TOOL_NAMES:
                raise HTTPException(status_code=422, detail=f"'{k}' is a reserved name and cannot be set via /settings")
            if isinstance(k, str) and k.startswith("mcp_"):
                raise HTTPException(status_code=422, detail="Keys starting with 'mcp_' are reserved for MCP tools")
            if k in reserved_builtin:
                raise HTTPException(status_code=422, detail=f"'{k}' is a reserved built-in/engine tool name; use the Tools API, not /settings")
            if isinstance(v, dict) and "kind" in v:
                raise HTTPException(status_code=422, detail=f"'{k}' looks like a managed tool (has 'kind'); use POST/PUT /api/tools/managed/{k}")
        editable = _non_tool_settings(cfg)
        baseline = mask_config({"tools": editable}, raw=True)["tools"]
        merged = _deep_merge(baseline, patch)
        restored = _restore_tool_settings({"tools": merged}, cfg)["tools"]
        cfg["tools"] = {**{k: v for k, v in tools.items() if k not in editable}, **restored}

    await _persist_cfg(cfg, previous)
    delay = cfg.get(_FAREWELL_DELAY_KEY)
    return ToolsSettingsOut(
        farewell_hangup_delay_sec=delay if isinstance(delay, (int, float)) else None,
        settings=mask_config({"tools": _non_tool_settings(cfg)})["tools"],
    )
