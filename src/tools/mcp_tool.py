from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from typing import Any, Dict, Optional

import structlog

from src.tools.base import Tool, ToolCategory, ToolDefinition
from src.tools.context import StaleToolContextError, ToolExecutionContext

logger = structlog.get_logger(__name__)


def _pick_field(data: Any, dotted: str) -> Optional[Any]:
    if data is None:
        return None
    if not dotted:
        return None
    cur: Any = data
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _render_template(template: str, data: Dict[str, Any]) -> str:
    # Simple and safe-ish: only allow `{key}` placeholders where key is a top-level field.
    # Missing keys become empty strings.
    if not template:
        return ""
    out = template
    for key, value in (data or {}).items():
        out = out.replace("{" + str(key) + "}", str(value))
    # Clear any unreplaced placeholders
    import re

    out = re.sub(r"\{[a-zA-Z0-9_.-]+\}", "", out)
    return " ".join(out.split()).strip()


@dataclass(frozen=True)
class MCPToolBehavior:
    speech_field: Optional[str] = None
    speech_template: Optional[str] = None
    timeout_ms: Optional[int] = None
    slow_response_threshold_ms: Optional[int] = None
    slow_response_message: Optional[str] = None
    share_error_text: bool = False
    send_call_context: bool = False
    speak_field: Optional[str] = None


GENERIC_ERROR_MESSAGE = "The tool reported an error."
_ERROR_TEXT_LIMIT = 300
_SPEAK_TEXT_LIMIT = 300


def _content_text(result: Dict[str, Any]) -> str:
    """The text blocks of an MCP tool result, joined."""
    try:
        content = result.get("content", [])
        if isinstance(content, list):
            parts = [str(item["text"]) for item in content
                     if isinstance(item, dict) and item.get("type") == "text" and item.get("text")]
            return " ".join(parts).strip()
    except Exception:
        pass
    return ""


CALL_CONTEXT_META_KEY = "ava/call"
_HEARD_LIMIT = 30  # caller utterances sent with each call, newest last


async def call_context_meta(context: ToolExecutionContext) -> Dict[str, Any]:
    """The engine's own view of the call, for MCP servers that make decisions per call (``_meta``).

    Everything here comes from the engine (Asterisk channel data and the STT transcript), never from the
    LLM's tool arguments, so a server can key per-call state on ``call_id`` and check what the caller said.
    """
    heard = []
    try:
        session = await context.get_session() if context.session_store else None
        if session is None and context.expected_session is not None:
            return {}
        for message in getattr(session, "conversation_history", None) or []:
            if isinstance(message, dict) and message.get("role") == "user" and str(message.get("content") or "").strip():
                heard.append(str(message["content"]).strip())
    except StaleToolContextError:
        # A retired invocation must not attach either conversation's private context.
        return {}
    except Exception:
        if context.expected_session is not None:
            return {}
        logger.debug("MCP call context: transcript unavailable", call_id=context.call_id, exc_info=True)
    current = str(context.user_input or "").strip()
    if current and (not heard or heard[-1] != current):
        heard.append(current)
    return {
        CALL_CONTEXT_META_KEY: {
            "call_id": context.call_id,
            "caller_number": context.caller_number or "",
            "caller_name": context.caller_name or "",
            "called_number": context.called_number or "",
            "agent": context.context_name or "",
            "heard": heard[-_HEARD_LIMIT:],
        }
    }


class MCPTool(Tool):
    """Tool wrapper that routes execution to an MCP server."""

    def __init__(
        self,
        *,
        exposed_name: str,
        server_id: str,
        mcp_tool_name: str,
        description: str,
        input_schema: Optional[Dict[str, Any]],
        manager: Any,
        behavior: MCPToolBehavior,
    ):
        super().__init__()
        self._exposed_name = exposed_name
        self._server_id = server_id
        self._mcp_tool_name = mcp_tool_name
        self._description = description
        self._input_schema = input_schema
        self._manager = manager
        self._behavior = behavior

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._exposed_name,
            description=self._description or f"MCP tool '{self._mcp_tool_name}' from server '{self._server_id}'.",
            category=ToolCategory.BUSINESS,
            requires_channel=False,
            max_execution_time=max(1, int((self._behavior.timeout_ms or 10000) / 1000)),
            parameters=[],
            input_schema=self._input_schema,
        )

    @property
    def slow_response_threshold_ms(self) -> int:
        return int(self._behavior.slow_response_threshold_ms or 0)

    @property
    def slow_response_message(self) -> str:
        return self._behavior.slow_response_message or ""

    supports_caller_verification = True

    async def execute(self, parameters: Dict[str, Any], context: ToolExecutionContext) -> Dict[str, Any]:
        call_id = getattr(context, "call_id", None)
        logger.info(
            "Executing MCP tool",
            call_id=call_id,
            server=self._server_id,
            tool=self._mcp_tool_name,
            exposed=self._exposed_name,
        )

        timeout_ms = self._behavior.timeout_ms
        call_kwargs: Dict[str, Any] = {}
        if self._behavior.send_call_context:
            call_kwargs["meta"] = await call_context_meta(context)
        if isinstance(context, ToolExecutionContext) and context.refresh_access is not None:
            await context.refresh_access()
            call_kwargs["check_access"] = context.refresh_access
        result = await self._manager.call_tool(
            server_id=self._server_id,
            tool_name=self._mcp_tool_name,
            arguments=parameters or {},
            timeout_ms=timeout_ms,
            **call_kwargs,
        )

        failed = bool(result.get("isError") or result.get("is_error"))
        if failed:
            message = GENERIC_ERROR_MESSAGE
            if self._behavior.share_error_text:
                detail = " ".join(_content_text(result).split())[:_ERROR_TEXT_LIMIT]
                if detail:
                    message = f"{GENERIC_ERROR_MESSAGE} {detail}"
        else:
            message = self._build_speech_message(result)
        out = {
            "status": "error" if failed else "success",
            "message": message,
            # Keep structured data for follow-up reasoning/tool chaining, but avoid adding
            # extra metadata fields into provider tool responses (log routing metadata instead).
            "result": result,
        }
        speak = "" if failed else self._speak_text(result)
        if speak:
            out["speak"] = speak
        return out

    def _speak_text(self, result: Dict[str, Any]) -> str:
        """The server's own words for the caller, from the configured ``speak_field``, or ''."""
        if not self._behavior.speak_field or not isinstance(result, dict):
            return ""
        sources = [result.get("structuredContent")]
        # Servers that return JSON as a text block (common for dict-returning tools) carry the field there.
        # The joined blocks are one document when they parse: its top-level field counts, not one from a fragment
        # that happens to parse alone.
        try:
            sources.append(json.loads(_content_text(result)))
        except (ValueError, RecursionError):
            # Otherwise each block is parsed on its own, so a plain-text block beside a JSON one doesn't hide it.
            # A block with a JSON opener that doesn't parse as a document of its own may hold a fragment of a
            # larger one, so a field from another block could be nested data: then no block is spoken.
            blocks = []
            content = result.get("content")
            for item in content if isinstance(content, list) else []:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    try:
                        blocks.append(json.loads(item["text"]))
                    except (ValueError, RecursionError):
                        if "{" in item["text"] or "[" in item["text"]:
                            blocks = None
                            break
            # Several JSON blocks are several items: speaking one would hide the rest from the LLM and the caller.
            if blocks and len(blocks) == 1:
                sources.extend(blocks)
        for source in sources:
            picked = _pick_field(source, self._behavior.speak_field) if isinstance(source, dict) else None
            if isinstance(picked, str):
                # Whitespace collapses to single spaces; other control and format characters never reach TTS.
                text = "".join(c for c in " ".join(picked.split()) if unicodedata.category(c)[0] != "C")
                text = text[:_SPEAK_TEXT_LIMIT].strip()
                if text:
                    return text
        return ""

    def _build_speech_message(self, result: Dict[str, Any]) -> str:
        # If MCP server returns content blocks with text, prefer that as a fallback.
        content_text = _content_text(result)

        # Allow server-side structured payloads. Many servers include a "data" field or similar.
        data_obj: Dict[str, Any] = {}
        if isinstance(result, dict):
            # Some servers return {"content":[...], "structured":{...}}
            for key in ("structured", "data", "result", "output"):
                if isinstance(result.get(key), dict):
                    data_obj = result[key]
                    break
            if not data_obj:
                # Use top-level fields as a last resort
                data_obj = {k: v for k, v in result.items() if k not in ("content",)}

        if self._behavior.speech_template:
            rendered = _render_template(self._behavior.speech_template, data_obj)
            if rendered:
                return rendered

        if self._behavior.speech_field:
            picked = _pick_field(data_obj, self._behavior.speech_field)
            if picked is not None:
                return str(picked).strip()

        if content_text:
            return content_text

        return "I have the result."
