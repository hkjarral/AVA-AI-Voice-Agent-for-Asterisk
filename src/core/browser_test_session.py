"""Short-lived audio tests, isolated from the PBX channel index and call history."""

import json
import secrets
import time

from aiohttp import web
from pydantic import ValidationError

from src.core.agent_test_schema import Closed, Route, Saved, Unsaved


class AudioSubject(Closed):
    agent: Saved | Unsaved
    route: Route | None = None


class BrowserTestSessions:
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.grants = {}
        self.active = {}
        self.closed = False

    def issue(self, subject):
        now = self.clock()
        self.grants = {k: v for k, v in self.grants.items() if v[0] > now}
        if self.closed or len(self.grants) + len(self.active) >= 2:
            raise web.HTTPTooManyRequests()
        token = secrets.token_urlsafe(32)
        self.grants[token] = (now + 30, subject)
        return token

    def take(self, token):
        grant = self.grants.pop(token, None)
        if self.closed or grant is None or grant[0] <= self.clock():
            raise web.HTTPForbidden()
        return grant[1]

    async def handle(self, engine, request, raw_body):
        try:
            if request.content_type != "application/json":
                raise ValueError
            subject = AudioSubject.model_validate(json.loads(raw_body))
            token = self.issue(subject)
        except (ValueError, RecursionError, ValidationError):
            return web.json_response({"error": "invalid_request"}, status=422)
        except web.HTTPTooManyRequests:
            return web.json_response({"error": "busy"}, status=429)
        return web.json_response({"grant": token}, headers={"Cache-Control": "no-store"})
