"""Core's signed client for the optional assistant container.

Every call is a Core-signed POST (``agent_command_key``) to the container on the private
bridge. When the container is not configured or not reachable, calls raise
``AgentUnavailable`` (the agent gateway answers 503) and Core keeps answering with its
own runtime. Responses are bounded to 128 KiB.
"""
import json
import os

import httpx

from services import agent_command_key
from services.agent_peers import accepted_peer, peers

MAX_RESPONSE = 128 * 1024
TIMEOUT = httpx.Timeout(10, connect=2)


class AgentUnavailable(Exception):
    pass


# Process-local routing hint. A Core restart safely returns to ordered candidates;
# only a verified incoming bootstrap/heartbeat may establish a new pin.
_pinned = None


def pin_peer(actual):
    global _pinned
    address = accepted_peer(actual, peers())
    if address is not None:
        _pinned = address


def base_urls():
    candidates = peers()
    port = os.getenv("AVA_AGENT_PORT", "3010").strip()
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        return []
    hosts = [_pinned] if _pinned in candidates else candidates
    return [f"http://{host}:{port}" for host in hosts]


def base_url():
    urls = base_urls()
    return urls[0] if urls else None


def configured():
    return base_url() is not None


async def post(path, payload):
    """POST one signed JSON body; returns (status, decoded object or None)."""
    bases = base_urls()
    if not bases:
        raise AgentUnavailable()
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    try:
        headers = agent_command_key.sign("POST", path, raw)
    except (agent_command_key.KeyUnavailable, OSError) as exc:
        raise AgentUnavailable() from exc
    for index, base in enumerate(bases):
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
                # Bootstrap/heartbeat can change ownership while a preceding
                # connection attempt is suspended. Never use its stale fallback.
                if base not in base_urls():
                    raise AgentUnavailable()
                async with client.stream("POST", base + path, content=raw, headers=headers) as response:
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_RESPONSE:
                            raise AgentUnavailable()
                        body.extend(chunk)
                    status = response.status_code
            break
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # No request was delivered. Never replay an ambiguous write or an
            # HTTP response against the other installation.
            if index == len(bases) - 1:
                raise AgentUnavailable() from exc
        except httpx.HTTPError as exc:
            raise AgentUnavailable() from exc
    try:
        data = json.loads(body) if body else None
    except ValueError:
        data = None
    return status, data if isinstance(data, dict) else None


async def turn(payload):
    return await post("/turn", payload)


async def resume(payload):
    return await post("/resume", payload)


async def cancel(turn_id, reason):
    return await post("/cancel", {"turn_id": turn_id, "reason": reason})


async def revoke(investigations, purge):
    return await post("/revoke", {"investigations": list(investigations), "purge": list(purge)})


async def health():
    return await post("/health", {})
