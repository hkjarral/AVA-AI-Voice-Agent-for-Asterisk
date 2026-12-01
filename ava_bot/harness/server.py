# SPDX-License-Identifier: Elastic-2.0
"""HTTP server for Core-signed requests (contract §D). Every request is verified first."""

import asyncio
import json
import logging
from typing import Annotated, Any, Literal

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .signing import MAX_BODY, Rejected

log = logging.getLogger("ava_bot.harness.server")
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class TurnBody(_Body):
    turn_id: Id
    investigation: Id
    conversation: str = Field(min_length=1, max_length=256)
    conversation_epoch: int = Field(ge=0)
    text: str = Field(max_length=32000)
    attachments: list[Any] = Field(default_factory=list, max_length=16)
    reply_language: str | None = Field(default=None, max_length=64)


class ResumeBody(_Body):
    resume_id: Id
    turn_id: Id
    investigation: Id
    kind: Literal["action", "proposal"]
    ref_id: str = Field(min_length=1, max_length=128)
    outcome: Literal["executed", "denied", "expired", "deferred", "failed"]
    outcome_seq: int = Field(ge=0)
    observe: Any = None
    postcondition: Any = None


class CancelBody(_Body):
    turn_id: Id
    reason: str = Field(default="", max_length=200)


class RevokeBody(_Body):
    investigations: list[Id] = Field(default_factory=list, max_length=1000)
    purge: list[Id] = Field(default_factory=list, max_length=1000)


class HealthBody(_Body):
    pass


def _json(status, body):
    return web.json_response(body, status=status)


def make_app(agent, verifier):
    async def dispatch(request):
        task = asyncio.current_task()
        agent.request_tasks.add(task)
        try:
            return await admitted(request)
        finally:
            agent.request_tasks.discard(task)

    async def admitted(request):
        if agent.stopping:
            return _json(503, {"error": "not_ready"})
        raw = await request.content.read(MAX_BODY + 1)
        try:
            await asyncio.to_thread(
                verifier.verify, request.method, request.path, request.query_string, request.headers, raw
            )
        except Rejected as exc:
            log.info("rejected request: %s", exc.reason)
            return _json(exc.status, {"error": "unauthorized" if exc.status == 401 else exc.reason})
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            return _json(400, {"error": "bad_json"})
        if not isinstance(data, dict):
            return _json(400, {"error": "bad_json"})
        handler, model = ROUTES[request.path]
        try:
            body = model.model_validate(data)
        except ValidationError:
            return _json(400, {"error": "bad_request"})
        if agent.stopping:
            return _json(503, {"error": "not_ready"})
        return await handler(agent, body)

    app = web.Application(client_max_size=MAX_BODY + 1)
    app.router.add_route("*", "/{tail:.*}", dispatch)
    return app


async def _turn(agent, body):
    if not agent.ready:
        return _json(503, {"error": "not_ready"})
    if not await agent.accept_turn(body):
        return _json(409, {"error": "turn_conflict"})
    return _json(202, {"accepted": True})


async def _resume(agent, body):
    if not agent.ready:
        return _json(503, {"error": "not_ready"})
    outcome = await agent.accept_resume(body)
    if outcome == "unknown_turn":
        return _json(404, {"error": "unknown_turn"})
    return _json(202, {"accepted": outcome == "accepted", "duplicate": outcome == "duplicate"})


async def _cancel(agent, body):
    known = await agent.cancel(body.turn_id, body.reason)
    return _json(200, {"ok": True, "known": known})


async def _revoke(agent, body):
    return _json(200, {"deleted": await agent.revoke(body.investigations, body.purge)})


async def _health(agent, body):
    return _json(200, await agent.health())


ROUTES = {
    "/turn": (_turn, TurnBody),
    "/resume": (_resume, ResumeBody),
    "/cancel": (_cancel, CancelBody),
    "/revoke": (_revoke, RevokeBody),
    "/health": (_health, HealthBody),
}
