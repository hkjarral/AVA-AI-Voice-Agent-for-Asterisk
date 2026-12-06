"""Signed engine-side ARI checks for saved or proposed credentials."""

import asyncio
import json
from typing import Literal

import httpx

from services.pairing_checks import model_loopback_targets

ConnectionStatus = Literal["connected", "rejected", "absent", "unavailable"]
_PATH = "/pbx/ari-probe"
_OUTCOMES = {
    (True, True, "authenticated"),
    (True, False, "rejected"),
    (True, False, "forbidden"),
    (True, False, "unexpected_response"),
    (True, False, "unavailable"),
    (False, False, "unavailable"),
}


def _unavailable():
    return {"reachable": False, "login": False, "detail": "unavailable"}


async def _result(response):
    if response.status_code != 200:
        return _unavailable()
    body = bytearray()
    async for chunk in response.aiter_raw():
        if len(body) + len(chunk) > 1024:
            return _unavailable()
        body.extend(chunk)
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return _unavailable()
    if not isinstance(value, dict):
        return _unavailable()
    reachable, login, detail = (
        value.get(key) for key in ("reachable", "login", "detail")
    )
    if (
        type(reachable) is not bool
        or type(login) is not bool
        or not isinstance(detail, str)
    ):
        return _unavailable()
    if (reachable, login, detail) not in _OUTCOMES:
        return _unavailable()
    return {"reachable": reachable, "login": login, "detail": detail}


async def probe_candidate_ari(*, host, port, scheme, username, password):
    from services.engine_pairing import PairingUnavailable, signed_json_request

    data = {
        "host": host,
        "port": port,
        "scheme": scheme,
        "username": username,
        "password": password,
    }
    try:
        async with asyncio.timeout(5.75), httpx.AsyncClient(
            timeout=httpx.Timeout(5.5, connect=0.5),
            trust_env=False,
            follow_redirects=False,
        ) as client:
            for target in await asyncio.to_thread(model_loopback_targets, _PATH):
                raw, headers = await asyncio.to_thread(
                    signed_json_request, "POST", target, data
                )
                try:
                    async with client.stream(
                        "POST", target, content=raw, headers=headers
                    ) as response:
                        return await _result(response)
                except httpx.ConnectError:
                    continue
    except (TimeoutError, httpx.HTTPError, PairingUnavailable, ValueError):
        pass
    return _unavailable()


async def probe_saved_ari() -> ConnectionStatus:
    from api.system import _ari_env_settings

    saved = await asyncio.to_thread(_ari_env_settings)
    user, password = saved.get("username"), saved.get("password")
    if not user and not password:
        return "absent"
    if (
        not user
        or not password
        or not all(saved.get(key) for key in ("scheme", "host", "port"))
    ):
        return "unavailable"
    result = await probe_candidate_ari(
        host=saved["host"],
        port=saved["port"],
        scheme=saved["scheme"],
        username=user,
        password=password,
    )
    if result["login"]:
        return "connected"
    return "rejected" if result["detail"] == "rejected" else "unavailable"
