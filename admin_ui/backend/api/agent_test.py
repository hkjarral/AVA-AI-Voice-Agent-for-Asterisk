"""Signed-in Admin proxy for stateless Agent text tests."""

import asyncio
import json

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from assistant.limits import AskLimits, Limited
from services.principal import get_principal
from services.route_policy import cap, policy
from src.core.agent_test_schema import (
    Conversation,
    DraftConversation,
    ERRORS,
    MAX_BODY,
    Saved,
    TurnError,
)

router = APIRouter()


async def _json(stream):
    data = bytearray()
    async for chunk in stream:
        if len(data) + len(chunk) > MAX_BODY:
            raise TurnError("request_too_large")
        data.extend(chunk)
    try:
        return json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise TurnError("invalid_request") from None


async def forward_turn(body):
    from api.system import _ai_engine_health_urls
    from services.engine_pairing import PairingUnavailable, loopback_url, signed_json_request

    path = "/agents/test/turn"
    try:
        async with asyncio.timeout(32), httpx.AsyncClient(
            timeout=httpx.Timeout(31, connect=1), trust_env=False, follow_redirects=False
        ) as client:
            for url in await asyncio.to_thread(_ai_engine_health_urls, path):
                try:
                    target = loopback_url(url, path)
                except PairingUnavailable:
                    continue
                try:
                    raw, headers = await asyncio.to_thread(signed_json_request, "POST", target, body)
                except PairingUnavailable:
                    raise TurnError("unavailable") from None
                try:
                    async with client.stream("POST", target, content=raw, headers=headers) as response:
                        if response.is_redirect:
                            raise TurnError("unavailable")
                        try:
                            result = await _json(response.aiter_bytes())
                        except TurnError:
                            raise TurnError("unavailable") from None
                        if not isinstance(result, dict):
                            raise TurnError("unavailable")
                        if response.status_code == 200:
                            from src.core.agent_test_schema import TurnResponse

                            try:
                                return TurnResponse.model_validate(result).model_dump(exclude_unset=True)
                            except ValidationError:
                                raise TurnError("unavailable") from None
                        code = result.get("error")
                        if (
                            isinstance(code, str)
                            and code in ERRORS
                            and ERRORS[code][0] == response.status_code
                        ):
                            raise TurnError(code)
                        raise TurnError("unavailable")
                except httpx.ConnectError:
                    continue
    except (TimeoutError, httpx.TimeoutException):
        raise TurnError("timeout") from None
    except httpx.HTTPError:
        raise TurnError("unavailable") from None
    raise TurnError("unavailable")


async def _proxy(request, principal, slug=None):
    limits = None
    slot = None
    try:
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/json":
            raise TurnError("invalid_request")
        async with asyncio.timeout(10):
            raw = await _json(request.stream())
        if slug is None:
            body = DraftConversation.model_validate(raw).model_dump(exclude_unset=True)
        else:
            body = Conversation.model_validate(raw).model_dump(exclude_unset=True)
            body["agent"] = Saved(slug=slug).model_dump()
        if body["messages"]:
            limits = AskLimits()
            reservation = asyncio.create_task(asyncio.to_thread(limits.acquire, principal.id))
            try:
                slot = await asyncio.shield(reservation)
            except asyncio.CancelledError:
                slot = await reservation
                raise
        return await forward_turn(body)
    except (ValueError, ValidationError):
        error = TurnError("invalid_request")
    except Limited:
        error = TurnError("rate_limit")
    except TimeoutError:
        error = TurnError("timeout")
    except TurnError as exc:
        error = exc
    except Exception:
        error = TurnError("unavailable")
    finally:
        if slot is not None:
            from assistant.runtime import _release

            await _release(limits, slot)
    return JSONResponse({"error": error.code, "reason": error.reason}, status_code=error.status)


@router.post("/agents/test/turn")
@policy(cap("config.approve"))
async def draft_turn(request: Request, principal=Depends(get_principal)):
    return await _proxy(request, principal)


@router.post("/agents/{slug}/test/turn")
@policy(cap("config.approve"))
async def saved_turn(slug: str, request: Request, principal=Depends(get_principal)):
    return await _proxy(request, principal, slug)
