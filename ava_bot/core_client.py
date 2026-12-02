# SPDX-License-Identifier: Elastic-2.0
"""Direct, signed HTTP transport to the install's designated Compose bridge gateway."""

import asyncio
import ipaddress
import json
import os

import aiohttp


class CoreUnavailable(ConnectionError):
    def __init__(self):
        super().__init__("core_unavailable")


class CoreNotSent(CoreUnavailable):
    """The connector failed before an HTTP request body could be written."""


class StaleConfiguration(CoreUnavailable):
    pass


class CoreRejected(CoreUnavailable):
    """Core answered 4xx: resending the same request cannot succeed."""


class CoreClient:
    def __init__(self, pairing, *, host=None, port=None):
        host = ipaddress.IPv4Address(host or os.getenv("AVA_CHAT_CORE_HOST", "172.31.248.1"))
        if not any(host in net for net in _BRIDGE_RANGES):
            raise ValueError("invalid_core_bridge")
        port = int(port or os.getenv("AVA_CHAT_CORE_PORT", "3003"))
        if not 1 <= port <= 65535:
            raise ValueError("invalid_core_port")
        self._origin = f"http://{host}:{port}"
        self._pairing = pairing
        self._session = None
        self._requests = asyncio.Semaphore(4)
        self._business = asyncio.Semaphore(3)

    def observe_time(self, install, timestamp):
        return self._pairing.observe_time(install, timestamp)

    def observe_install(self, install):
        return self._pairing.observe_install(install)

    def signing_diagnostic(self):
        return self._pairing.signing_diagnostic()

    def clock_diagnostic(self):
        return self._pairing.clock_diagnostic()

    async def post(self, path, body):
        # Core checks four signatures concurrently. Reserve admission for control
        # even if report delivery or long-running messages occupy the business lanes.
        if path == "/internal/chat/control":
            async with self._requests:
                return await self._post(path, body)
        async with self._business, self._requests:
            return await self._post(path, body)

    async def _post(self, path, body):
        raw, headers = await asyncio.to_thread(self._pairing.signed_json, "POST", path, body)
        if self._session is None:
            self._session = aiohttp.ClientSession(
                trust_env=False,
                auto_decompress=False,
                timeout=aiohttp.ClientTimeout(total=60, connect=3),
            )
        try:
            # Core compresses large responses for browsers; this client never decompresses.
            async with self._session.post(
                self._origin + path,
                data=raw,
                headers={**headers, "Accept-Encoding": "identity"},
                allow_redirects=False,
            ) as response:
                if response.status == 409:
                    raise StaleConfiguration()
                if 400 <= response.status < 500:
                    raise CoreRejected()
                if response.status != 200:
                    raise CoreUnavailable()
                data = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(data) + len(chunk) > 128 * 1024:
                        raise CoreUnavailable()
                    data.extend(chunk)
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise CoreUnavailable()
                return result
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
            raise CoreNotSent() from None
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError):
            raise CoreUnavailable() from None

    async def close(self):
        if self._session is not None:
            await self._session.close()
            self._session = None


_BRIDGE_RANGES = tuple(
    ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
