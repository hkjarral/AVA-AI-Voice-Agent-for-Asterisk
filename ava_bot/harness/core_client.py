# SPDX-License-Identifier: Elastic-2.0
"""Signed client for Core's `/internal/agent/*` endpoints (contract §C)."""

import asyncio
import ipaddress
import json
import os

import aiohttp

from . import AGENT_API_VERSION, BUILD

PREFIX = "/internal/agent/"
MAX_RESPONSE = 512 * 1024
_BRIDGE_RANGES = tuple(
    ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


class CoreUnavailable(ConnectionError):
    def __init__(self, reason="core_unavailable"):
        super().__init__(reason)


class CoreRejected(CoreUnavailable):
    """Core answered 4xx without an error body: resending the same request cannot succeed."""


class StaleTurn(Exception):
    """Core answered 409: the turn, epoch or authority changed. The turn aborts locally."""

    def __init__(self):
        super().__init__("stale_turn")


class Envelope:
    """Identity of one admitted turn. `seq` grows with every call and is persisted by `on_seq`."""

    def __init__(self, turn_id, investigation, conversation_epoch, seq=0, on_seq=None):
        self.turn_id = turn_id
        self.investigation = investigation
        self.conversation_epoch = conversation_epoch
        self.seq = seq
        self._on_seq = on_seq

    async def next(self):
        self.seq += 1
        if self._on_seq is not None:
            await self._on_seq(self.seq)
        return {
            "turn_id": self.turn_id,
            "investigation": self.investigation,
            "conversation_epoch": self.conversation_epoch,
            "seq": self.seq,
        }


class CoreClient:
    def __init__(self, key, *, host=None, port=None, origin=None, completions=4):
        if origin is None:
            host = ipaddress.IPv4Address(host or os.getenv("AVA_CHAT_CORE_HOST", "172.31.248.1"))
            if not any(host in net for net in _BRIDGE_RANGES):
                raise ValueError("invalid_core_bridge")
            port = int(port or os.getenv("AVA_CHAT_CORE_PORT", "3003"))
            if not 1 <= port <= 65535:
                raise ValueError("invalid_core_port")
            origin = f"http://{host}:{port}"
        self._origin = origin
        self._key = key
        self._session = None
        self._requests = asyncio.Semaphore(8)
        self._completions = asyncio.Semaphore(completions)

    async def _post(self, name, body, *, timeout=60):
        path = PREFIX + name
        raw, headers = await asyncio.to_thread(self._key.signed_json, "POST", path, body)
        if self._session is None:
            self._session = aiohttp.ClientSession(
                trust_env=False, auto_decompress=False, timeout=aiohttp.ClientTimeout(total=None, connect=3)
            )
        try:
            async with self._requests:
                async with self._session.post(
                    self._origin + path,
                    data=raw,
                    headers={**headers, "Accept-Encoding": "identity"},
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout, connect=3),
                ) as response:
                    if response.headers.get("Content-Encoding", "identity") not in ("identity", ""):
                        raise CoreUnavailable()
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(16384):
                        if len(data) + len(chunk) > MAX_RESPONSE:
                            raise CoreUnavailable()
                        data.extend(chunk)
                    status = response.status
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError):
            raise CoreUnavailable() from None
        if status == 409:
            raise StaleTurn()
        try:
            result = json.loads(data) if data else None
        except (ValueError, RecursionError):
            result = None
        if status == 200 and isinstance(result, dict):
            return result
        if 400 <= status < 500:
            # Typed refusals (`denied`, `forbidden`, `bad_args`, ...) come back as results.
            if isinstance(result, dict) and isinstance(result.get("error"), str):
                return {"error": result["error"]}
            raise CoreRejected("core_rejected")
        raise CoreUnavailable()

    async def bootstrap(self, fingerprint):
        return await self._post(
            "bootstrap",
            {"agent_pubkey_fingerprint": fingerprint, "agent_api_version": AGENT_API_VERSION, "build": BUILD},
        )

    async def health(self, turns):
        return await self._post("health", {"turns": turns})

    async def context(self, envelope):
        return await self._post("context", await envelope.next())

    async def classify_intent(self, envelope):
        async with self._completions:
            return await self._post("intent", await envelope.next(), timeout=45)

    async def complete(self, envelope, messages, tools):
        body = {**await envelope.next(), "messages": messages, "tools": tools}
        async with self._completions:
            # Core enforces 30 s per completion and the shared slots; this only bounds the wait.
            return await self._post("complete", body, timeout=45)

    async def tool(self, envelope, name, arguments, *, declared_intent=None, wrap_up=False, capability_block=False):
        body = {**await envelope.next(), "name": name, "arguments": arguments,
                "declared_intent": declared_intent, "wrap_up": wrap_up}
        if capability_block is True:
            body["capability_block"] = True
        return await self._post("tool", body)

    async def action(self, envelope, name, inputs, *, declared_intent=None, wrap_up=False, operator_quotes=None):
        return await self._post("action", {**await envelope.next(), "name": name, "inputs": inputs,
                                          "declared_intent":declared_intent,"wrap_up":wrap_up, **({"operator_quotes":operator_quotes} if operator_quotes is not None else {})})

    async def cancel_pending(self, envelope, card):
        return await self._post("cancel_pending",{**await envelope.next(),"card":card})

    async def reply(self, envelope, reply_seq, kind, text, evidence_refs, *, subject_closed=False):
        body = {
            **await envelope.next(),
            "reply_seq": reply_seq,
            "kind": kind,
            "text": text,
            "evidence_refs": evidence_refs,
        }
        if subject_closed:
            body["subject_closed"] = True  # Optional (L3): Core closes the investigation as finished.
        return await self._post("reply", body)

    async def investigation(self, envelope, reason):
        """Ask Core to close this investigation and open a new one bound to the turn (L1.2)."""
        return await self._post("investigation", {**await envelope.next(), "action": "close_and_open", "reason": reason})

    async def ack(self, envelope, resume_id):
        return await self._post("ack", {**await envelope.next(), "resume_id": resume_id})

    async def close(self):
        if self._session is not None:
            await self._session.close()
            self._session = None
