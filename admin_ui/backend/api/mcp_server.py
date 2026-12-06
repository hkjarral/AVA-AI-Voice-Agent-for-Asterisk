"""Stateless, JSON-only Streamable HTTP for AVA's explicitly released read tools."""
import asyncio
import json
import math

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import Headers

from assistant.dispatcher import ToolError, call_tool
from assistant.registry import tool_schemas
from services import mcp_settings, token_reads
from services.principal import Principal, get_principal
from services.route_policy import MCP_PATH, MCP_TOKEN, policy

router = APIRouter()
VERSION = "2025-11-25"
MAX_BODY = 256 * 1024
# Positive exposure list. Future registry additions require a transport review.
READ_TOOLS = frozenset({
    "list_calls", "get_call", "call_stats", "list_active_calls", "get_call_stages",
    "compare_calls", "get_call_logs", "latency_by_stack", "system_health", "provider_health",
    "effective_settings", "list_agents", "get_agent", "list_changes", "get_change",
    # Aggregates only; caller filters and fields need calls.content. The catalog tools stay
    # off MCP: their routes refuse tokens outside /api/v1, and log search is session-only.
    "query_calls",
})


class MCPBoundary:
    """Handle the opt-in boundary before ordinary Admin CORS and authentication."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].rstrip("/") != MCP_PATH:
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        if scope["path"] != MCP_PATH or not await asyncio.to_thread(mcp_settings.is_enabled):
            response = Response(status_code=404)
        elif "origin" in headers:
            response = Response(status_code=403)
        elif scope["method"] != "POST":
            response = Response(status_code=405, headers={"Allow":"POST"})
        else:
            return await self.app(scope, receive, send)
        await response(scope, receive, send)


def visible_tools(principal):
    result = []
    for schema in tool_schemas(principal, agent_tools=True):
        function = schema["function"]
        name = function["name"]
        if name in READ_TOOLS:
            args = function["parameters"]
            if name == "list_calls" and not principal.has("calls.content"):
                args["properties"].pop("caller_contains", None)
            result.append({"name":name, "description":function["description"], "inputSchema":args})
    return result


def _error(code, message, ident=None, status=200):
    return JSONResponse({"jsonrpc":"2.0", "error":{"code":code, "message":message}, "id":ident},
                        status_code=status)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field")
        result[key] = value
    return result


def _float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Invalid number")
    return value


def _accepts(header):
    media = set()
    for item in header.lower().split(","):
        mime, *params = item.strip().split(";")
        try:
            quality = next((float(p.strip()[2:]) for p in params if p.strip().startswith("q=")), 1.0)
        except ValueError:
            continue
        if quality > 0:
            media.add(mime.rstrip())
    return {"application/json","text/event-stream"} <= media


async def _discovery(principal, operation, params):
    if operation == "mcp_list":
        if set(params) - {"_meta"}:
            raise ToolError("bad_args")
        return {"tools": visible_tools(principal)}
    client = params.get("clientInfo")
    if (params.get("protocolVersion") != VERSION or not isinstance(params.get("capabilities"), dict)
            or not isinstance(client, dict) or not all(isinstance(client.get(k), str) for k in ("name", "version"))):
        raise ToolError("bad_args")
    return {"protocolVersion": VERSION, "capabilities": {"tools": {}}, "serverInfo": {"name": "AVA", "version": "1"}}


@router.post(MCP_PATH, include_in_schema=False)
@policy(MCP_TOKEN)
async def rpc(request: Request, principal: Principal = Depends(get_principal)):
    if not _accepts(request.headers.get("accept","")):
        return Response(status_code=406)
    if request.headers.get("content-type","").partition(";")[0].strip().lower() != "application/json":
        return Response(status_code=415)
    if "content-length" in request.headers:
        try:
            length = int(request.headers["content-length"])
        except ValueError:
            return Response(status_code=400)
        if length > MAX_BODY:
            return Response(status_code=413)
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > MAX_BODY:
            return Response(status_code=413)
        raw.extend(part)
    try:
        msg = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_float=_float, parse_constant=_float)
    except (ValueError, RecursionError):
        return _error(-32700, "Parse error", status=400)
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(-32600, "Invalid request", status=400)
    ident = msg.get("id")
    if "id" in msg and type(ident) not in (str, int):
        return _error(-32600, "Invalid request", status=400)
    method = msg["method"]
    params = msg.get("params", {})
    version = request.headers.get("mcp-protocol-version")
    if version != VERSION and (version is not None or method != "initialize"):
        return _error(-32600, "Unsupported protocol version", ident, status=400)
    if not isinstance(params, dict) and method not in {"tools/call", "initialize", "tools/list"}:
        return _error(-32602, "Invalid parameters", ident)
    if "id" not in msg:
        if method == "notifications/initialized":
            return Response(status_code=202)
        return Response(status_code=400)
    if method in {"initialize", "tools/list"}:
        operation = "mcp_initialize" if method == "initialize" else "mcp_list"
        try:
            result = await token_reads.invoke(principal, operation, params, _discovery, invalid=not isinstance(params, dict))
        except ToolError:
            return _error(-32602, "Invalid initialization parameters or unsupported protocol version"
                          if method == "initialize" else "Invalid parameters", ident)
    elif method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        args = params.get("arguments", {}) if isinstance(params, dict) else None
        listed = isinstance(name, str) and name in READ_TOOLS
        invalid = (not isinstance(name, str) or not isinstance(args, dict)
                   or bool(set(params) - {"name","arguments","_meta"}))
        try:
            data = await token_reads.invoke(principal, name, args, call_tool, allowed=listed, invalid=invalid)
        except ToolError as exc:
            if exc.code in {"unknown_tool","forbidden"}:
                return _error(-32602, "Tool unavailable", ident)
            if exc.code == "bad_args":
                return _error(-32602, "Invalid tool arguments", ident)
            result = {"content":[{"type":"text","text":"Tool unavailable"}],"isError":True}
        else:
            result = {"content":[{"type":"text","text":json.dumps(data, ensure_ascii=False, separators=(",",":"))}]}
    else:
        return _error(-32601, "Method not found", ident)
    return JSONResponse({"jsonrpc":"2.0", "id":ident, "result":result}, headers={"Cache-Control":"no-store"})
