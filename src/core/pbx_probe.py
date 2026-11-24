"""Check one ARI login at the engine's configured origin without changing its live client."""

import asyncio
import ipaddress
import json
import re

import aiohttp
from aiohttp import web
from yarl import URL

_FIELDS = {"scheme", "host", "port", "username", "password"}
_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\Z", re.ASCII)
_LIMIT = 16 * 1024


def _origin(scheme, host, port):
    if (
        scheme not in ("http", "https")
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise ValueError
    if (
        not isinstance(host, str)
        or not host.isascii()
        or len(host) > 253
        or "%" in host
    ):
        raise ValueError
    if host.startswith("[") and host.endswith("]"):
        host = str(ipaddress.IPv6Address(host[1:-1]))
    else:
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            host = host.lower().removesuffix(".")
            if not all(_LABEL.fullmatch(label) for label in host.split(".")):
                raise ValueError from None
    return (scheme, host, port)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _credential(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value.encode("utf-8")) <= limit
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def _result(reachable, login, detail):
    return web.json_response({"reachable": reachable, "login": login, "detail": detail})


async def _authenticated_info(response):
    if response.content_type != "application/json":
        return False
    body = bytearray()
    async for chunk in response.content.iter_chunked(4096):
        if len(body) + len(chunk) > _LIMIT:
            return False
        body.extend(chunk)
    try:
        info = json.loads(body)
    except (ValueError, RecursionError):
        return False
    # The fixed request selects Asterisk's StatusInfo, which requires startup_time.
    status = info.get("status") if isinstance(info, dict) else None
    return (
        isinstance(status, dict)
        and isinstance(status.get("startup_time"), str)
        and bool(status["startup_time"])
    )


class ARIProbe:
    async def handle(self, engine, request, raw):
        if len(raw) > _LIMIT:
            return web.json_response({"error": "invalid_request"}, status=413)
        try:
            data = json.loads(raw, object_pairs_hook=_unique_fields)
            if not isinstance(data, dict) or data.keys() != _FIELDS:
                raise ValueError
            candidate = _origin(data["scheme"], data["host"], data["port"])
            if (
                not _credential(data["username"], 256)
                or ":" in data["username"]
                or not _credential(data["password"], 4096)
            ):
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            return web.json_response({"error": "invalid_request"}, status=400)
        configured = engine.config.asterisk
        try:
            allowed = _origin(configured.scheme, configured.host, configured.port)
        except (ValueError, TypeError):
            return _result(False, False, "unavailable")
        if candidate != allowed:
            return web.json_response({"error": "origin_mismatch"}, status=403)
        scheme, host, port = allowed
        url = URL.build(
            scheme=scheme, host=host, port=port, path="/ari/asterisk/info"
        ).with_query(only="status")
        auth = aiohttp.BasicAuth(data["username"], data["password"], encoding="utf-8")
        reached = False
        try:
            async with asyncio.timeout(5), aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=5),
                trust_env=False,
                auto_decompress=False,
                cookie_jar=aiohttp.DummyCookieJar(),
            ) as session:
                async with session.get(
                    url, auth=auth, allow_redirects=False, ssl=configured.ssl_verify
                ) as response:
                    reached = True
                    if response.status == 401:
                        return _result(True, False, "rejected")
                    if response.status == 403:
                        return _result(True, False, "forbidden")
                    if response.status == 200 and await _authenticated_info(response):
                        return _result(True, True, "authenticated")
                    return _result(True, False, "unexpected_response")
        except (aiohttp.ClientError, OSError, TimeoutError):
            return _result(reached, False, "unavailable")
