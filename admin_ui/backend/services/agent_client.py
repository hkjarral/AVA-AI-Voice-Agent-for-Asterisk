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

MAX_RESPONSE = 128 * 1024
TIMEOUT = httpx.Timeout(10, connect=2)


class AgentUnavailable(Exception):
    pass


def base_url():
    """The container address comes from the deployment (Compose sets it with the profile)."""
    host = os.getenv("AVA_AGENT_PEER_IP", "").strip()
    port = os.getenv("AVA_AGENT_PORT", "3010").strip()
    if not host or not port.isdigit():
        return None
    return f"http://{host}:{port}"


def configured():
    return base_url() is not None


async def post(path, payload):
    """POST one signed JSON body; returns (status, decoded object or None)."""
    base = base_url()
    if base is None:
        raise AgentUnavailable()
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    try:
        headers = agent_command_key.sign("POST", path, raw)
    except (agent_command_key.KeyUnavailable, OSError) as exc:
        raise AgentUnavailable() from exc
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False) as client:
            async with client.stream("POST", base + path, content=raw, headers=headers) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_RESPONSE:
                        raise AgentUnavailable()
                    body.extend(chunk)
                status = response.status_code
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
