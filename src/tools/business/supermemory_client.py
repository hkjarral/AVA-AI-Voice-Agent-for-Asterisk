"""Supermemory v5 transport for exact caller-approved notes."""
from __future__ import annotations

import asyncio
import json
import re

import aiohttp

ORIGIN = "https://api.supermemory.ai"
NAMESPACE = re.compile(r"^ava_[a-f0-9]{64}$")


class MemoryProviderError(Exception):
    def __init__(self, code: str, *, uncertain: bool = False, retry_after: float = 0):
        super().__init__(code)
        self.code, self.uncertain, self.retry_after = code, uncertain, retry_after


class SupermemoryClient:
    def __init__(self, api_key: str, *, base_url: str = ORIGIN, timeout: float = 3.0):
        self._api_key, self._base_url, self._timeout = api_key, base_url, timeout

    async def _request(self, method: str, namespace: str, path: str, body: dict) -> dict:
        if not NAMESPACE.fullmatch(namespace):
            raise MemoryProviderError("invalid_namespace")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.request(method, f"{self._base_url}/ns/{namespace}/{path}", json=body, allow_redirects=False,
                                           headers={"Authorization": f"Bearer {self._api_key}"}) as response:
                    if response.status == 429:
                        retry_after = response.headers.get("Retry-After", "")
                        raise MemoryProviderError("rate_limited", retry_after=float(retry_after) if retry_after.isdigit() else 5)
                    if response.status >= 500:
                        raise MemoryProviderError("provider_unavailable", uncertain=True)
                    if response.status != 200:
                        raise MemoryProviderError("provider_rejected")
                    payload = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            raise MemoryProviderError("provider_unavailable", uncertain=True) from None
        if not isinstance(payload, dict):
            raise MemoryProviderError("provider_unavailable", uncertain=True)
        return payload

    async def save(self, namespace: str, note_id: str, text: str) -> None:
        await self._request("POST", namespace, "document",
                            {"id": note_id, "content": text, "taskType": "superrag", "metadata": {"note_id": note_id}})

    async def delete(self, namespace: str, note_id: str) -> str:
        payload = await self._request("DELETE", namespace, "document", {"ids": [note_id]})
        if payload.get("count") == 1:
            return "deleted"
        errors = [str(item.get("error")) for item in payload.get("errors") or [] if item.get("id") == note_id]
        return "absent" if errors == ["Document not found"] else "processing"

    async def search(self, namespace: str, query: str, limit: int) -> list[tuple[str, str]]:
        payload = await self._request("POST", namespace, "search",
                                      {"query": query, "searchMode": "chunks", "limit": limit, "threshold": 0})
        results = []
        for item in payload.get("results") or []:
            note_id, text = (item.get("metadata") or {}).get("note_id"), item.get("chunk")
            if isinstance(note_id, str) and isinstance(text, str):
                results.append((note_id, text))
        return results
