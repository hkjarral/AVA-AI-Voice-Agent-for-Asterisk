"""Bounded signed-request input for the Admin ASGI application."""
import json
import math

from src.core.admin_request_auth import Refused


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError
    return value


def json_object(raw):
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    if not isinstance(data, dict):
        raise ValueError
    return data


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
