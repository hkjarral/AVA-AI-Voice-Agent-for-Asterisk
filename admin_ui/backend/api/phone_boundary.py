"""Dedicated engine-phone HTTP admission. No general Admin principal is issued."""

import asyncio
from dataclasses import dataclass
import json
import math
import re
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from assistant.dispatcher import ToolError
from services.route_policy import credential, policy
from src.core.admin_request_auth import Refused
from src.core.phone_pairing import phone_destination, PairingUnavailable

router = APIRouter()
PREFIX = "/internal/call-ava/"
_VERIFY = PREFIX + "verify"
_REVOKE = PREFIX + "revoke"
_CLAIM = object()


@dataclass
class Admitted:
    identity: object
    path: str
    payload: dict
    boundary: object


def has_phone_identity(scope):
    value = scope.get("ava.phone")
    return (
        isinstance(value, Admitted)
        and value.identity is _CLAIM
        and value.path == scope["path"]
        and scope["method"] == "POST"
    )


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid(_):
    raise ValueError


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError
    return value


def decode(path, raw):
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_invalid,
            parse_float=_finite_float,
        )
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("call_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", data["call_id"])
        ):
            raise ValueError
        if path == _VERIFY:
            if (
                set(data) != {"call_id", "caller_extension", "digits"}
                or not isinstance(data["caller_extension"], str)
                or not re.fullmatch(r"[!-~]{0,64}", data["caller_extension"])
                or not isinstance(data["digits"], str)
                or not re.fullmatch(r"[0-9]{0,6}", data["digits"])
            ):
                raise ValueError
        elif path == _REVOKE:
            if (set(data) != {"call_id", "grant"} or not isinstance(data["grant"], str)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", data["grant"])):
                raise ValueError
        elif (
            set(data) != {"call_id", "grant", "arguments"}
            or not isinstance(data["grant"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", data["grant"])
            or not isinstance(data["arguments"], dict)
        ):
            raise ValueError
        return data
    except (ValueError, TypeError, RecursionError):
        raise Refused(422, "invalid_request") from None


class Input:
    def __init__(self, receive):
        self.receive = receive

    async def iter_chunked(self, size):
        while True:
            event = await self.receive()
            if event["type"] != "http.request":
                raise Refused(400, "invalid_request")
            yield event.get("body", b"")
            if not event.get("more_body"):
                return


def verify_call(**body):
    from services.call_ava_gate import verify

    return verify(**body)


def revoke_call(**body):
    from services.call_ava_gate import revoke

    return revoke(**body)


async def run_tool(name, **body):
    from services.call_ava_tools import execute

    return await execute(name, **body)


class PhoneBoundary:
    def __init__(self, app, *, verifier=None, verify=verify_call, execute=run_tool, revoke=revoke_call):
        self.app = app
        self.verifier = verifier
        self.verify = verify
        self.execute = execute
        self.revoke = revoke
        self.work = set()

    async def dispatch(self, path, data):
        if len(self.work) >= 8:
            raise Refused(429, "busy")
        worker = asyncio.create_task(
            asyncio.to_thread(self.verify if path == _VERIFY else self.revoke, **data)
            if path in {_VERIFY, _REVOKE}
            else self.execute(path.rsplit("/", 1)[-1], **data)
        )
        self.work.add(worker)

        def completed(task):
            self.work.discard(task)
            if not task.cancelled():
                task.exception()

        worker.add_done_callback(completed)
        try:
            async with asyncio.timeout(10):
                return await asyncio.shield(worker)
        except TimeoutError:
            raise Refused(408, "timeout") from None

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(PREFIX):
            if scope["type"] in {"http", "websocket"} and "x-ava-signature" in Headers(scope=scope):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                return await JSONResponse({"error": "forbidden"}, 403)(scope, receive, send)
            return await self.app(scope, receive, send)
        try:
            headers = Headers(scope=scope)
            if "authorization" in headers:
                raise Refused(403, "forbidden")
            if (
                scope["method"] != "POST"
                or scope.get("query_string")
                or scope.get("raw_path") != path.encode("ascii")
                or len(headers.getlist("host")) != 1
            ):
                raise Refused()
            authority = headers["host"]
            if "/" in authority:
                raise Refused()
            phone_destination("POST", scope["scheme"] + "://" + authority + path)
            for key in (
                "x-ava-nonce",
                "x-ava-timestamp",
                "x-ava-content-sha256",
                "x-ava-signature",
                "content-type",
            ):
                if len(headers.getlist(key)) != 1:
                    raise Refused()
            if headers["content-type"].split(";", 1)[0].strip().lower() != "application/json":
                raise Refused(415, "invalid_request")
            lengths = headers.getlist("content-length")
            if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
                raise Refused(400, "invalid_request")
            # The packaged Uvicorn protocol records this before proxy rewriting.
            peer = scope.get("ava.socket_peer")
            req = SimpleNamespace(
                method="POST",
                raw_path=path,
                headers=headers,
                content_length=int(lengths[0]) if lengths else None,
                transport=SimpleNamespace(get_extra_info=lambda _: peer),
                content=Input(receive),
            )
            verifier = self.verifier or getattr(
                getattr(scope.get("app"), "state", None), "phone_verifier", None
            )
            if verifier is None:
                raise Refused(503, "not_paired")
            raw = await verifier.read(req)
            value = decode(path, raw)
        except (PairingUnavailable, UnicodeError):
            return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
        except Refused as exc:
            return await JSONResponse({"error": exc.code}, exc.status)(scope, receive, send)
        admitted = {**scope, "ava.phone": Admitted(_CLAIM, path, value, self)}
        return await self.app(admitted, receive, send)


async def _dispatch(request):
    if not has_phone_identity(request.scope):
        raise HTTPException(401, "unauthorized")
    admitted = request.scope["ava.phone"]
    try:
        return await admitted.boundary.dispatch(admitted.path, admitted.payload)
    except Refused as exc:
        return JSONResponse({"error": exc.code}, exc.status)
    except ToolError as exc:
        code = exc.code if exc.code in {"forbidden", "bad_args"} else "unavailable"
        return JSONResponse(
            {"error": code}, {"forbidden": 403, "bad_args": 422, "unavailable": 503}[code]
        )
    except Exception:
        return JSONResponse({"error": "unavailable"}, 503)


@router.post(_VERIFY)
@policy(credential("engine-phone"))
async def verify_route(request: Request):
    return await _dispatch(request)


@router.post(_REVOKE)
@policy(credential("engine-phone"))
async def revoke_route(request: Request):
    return await _dispatch(request)


@router.post(PREFIX + "tools/{name}")
@policy(credential("engine-phone"))
async def tool_route(name: str, request: Request):
    return await _dispatch(request)
