"""Pre-model Stasis admission for the built-in operator call."""

import asyncio
from datetime import datetime, timezone
from dataclasses import dataclass, field
import re

RESERVED = "ava-system-phone"
ENTER = "sound:ai-generated/aava-phone-enter"
REFUSE = "sound:ai-generated/aava-phone-refused"
BUSY = "tone:busy"
_GRANT = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(eq=False, repr=False)
class PhoneCall:
    call_id: str
    task: asyncio.Task
    ended: bool = False
    hangup_requested: bool = False
    collecting: bool = False
    overflow: bool = False
    granted: bool = False
    grant: str | None = field(default=None, repr=False)
    digits: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=8))


class PhoneGate:
    def __init__(self, store, actions, *, gap=5.0, limit=600):
        self.store, self.actions = store, actions
        self.gap, self.limit = gap, limit

    async def digit(self, call_id, digit):
        state = await self.store.phone(call_id)
        if state is None:
            return False
        if (
            state.collecting
            and isinstance(digit, str)
            and digit in "0123456789*#ABCD"
            and len(digit) == 1
        ):
            try:
                state.digits.put_nowait(digit)
            except asyncio.QueueFull:
                state.overflow = True
        return True

    async def end(self, call_id, *, hangup=False):
        state = await self.store.phone(call_id)
        if state is None:
            return False
        if hangup:
            state.hangup_requested = True
        if not state.ended:
            state.ended = True
            state.task.cancel()
        return True

    async def _attempt(self, state, caller):
        state.overflow = False
        while not state.digits.empty():
            state.digits.get_nowait()
        state.collecting = True
        digits = bytearray()
        try:
            if not await self.actions.play(state.call_id, ENTER):
                raise RuntimeError("phone_prompt_unavailable")
            while not state.ended:
                try:
                    async with asyncio.timeout(self.gap):
                        digit = await state.digits.get()
                except asyncio.TimeoutError:
                    break
                if digit == "#":
                    break
                if digit not in "0123456789" or len(digits) >= 6:
                    state.overflow = True
                else:
                    digits.extend(digit.encode("ascii"))
            state.collecting = False
            if state.ended:
                raise asyncio.CancelledError
            if not digits or state.overflow:
                return {"granted": False}
            # Admin may already have issued a grant when a hangup interrupts the reply.
            # Retain the bounded acknowledgement so teardown can revoke that exact grant.
            async def verify():
                reply = await self.actions.verify(state.call_id, caller, digits.decode("ascii"))
                token = reply.get("grant") if isinstance(reply, dict) and reply.get("granted") is True else None
                if isinstance(token, str) and _GRANT.fullmatch(token):
                    state.grant = token
                return reply

            checking = asyncio.create_task(asyncio.wait_for(verify(), 5))
            try:
                return await asyncio.shield(checking)
            except asyncio.CancelledError:
                await asyncio.gather(checking, return_exceptions=True)
                raise
        finally:
            state.collecting = False
            digits.clear()

    async def _run(self, state, caller):
        await self.actions.answer(state.call_id)
        for attempt in range(3):
            reply = await self._attempt(state, caller)
            if not isinstance(reply, dict) or type(reply.get("granted")) is not bool:
                raise RuntimeError("phone_verify_unavailable")
            if state.ended:
                raise asyncio.CancelledError
            if reply["granted"]:
                grant = reply.get("grant")
                if not isinstance(grant, str) or not _GRANT.fullmatch(grant) or "engine" not in reply:
                    raise RuntimeError("phone_grant_invalid")
                await self.actions.model(state.call_id, grant, reply["engine"])
                return
            # Every denied caller receives the same number of prompts.
        await self.actions.play(state.call_id, REFUSE)

    async def enter(self, call_id, caller):
        if not isinstance(call_id, str) or re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", call_id) is None:
            return
        deadline = asyncio.get_running_loop().time() + self.limit
        state = PhoneCall(call_id, asyncio.current_task())
        admission = await self.store.claim_phone(state)
        start = datetime.now(timezone.utc)
        if admission == "duplicate":
            return
        if admission == "busy":
            try:
                await self.actions.answer(call_id)
                await asyncio.wait_for(self.actions.play(call_id, BUSY), 2)
            except Exception:
                pass
            finally:
                try:
                    await self.actions.hangup(call_id)
                finally:
                    await self.actions.record(call_id, start, False)
            return
        try:
            async with asyncio.timeout(self.limit):
                await self._run(state, caller)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            if not state.ended:
                raise
        except Exception:
            if not state.ended:
                try:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining > 0:
                        await asyncio.wait_for(self.actions.play(call_id, REFUSE), min(4, remaining))
                except Exception:
                    pass
        finally:
            try:
                if state.grant:
                    try:
                        await self.actions.revoke(call_id, state.grant)
                    except Exception:
                        # Admin can be offline at hangup. Its fixed expiry still bounds this grant.
                        pass
                    finally:
                        state.grant = None
                if not state.ended or state.hangup_requested:
                    await self.actions.hangup(call_id)
            finally:
                await self.store.release_phone(state)
                await self.actions.record(call_id, start, state.granted)


class PhoneClient:
    """One signed, bounded request to the paired local Admin per operation."""

    def __init__(self, origin=None):
        import os

        port = os.getenv("UVICORN_PORT", "3003")
        self.origin = origin if origin is not None else "http://127.0.0.1:" + port

    async def _post(self, path, payload):
        import json
        import aiohttp
        from src.core.phone_pairing import signed_phone_json

        url = self.origin + "/internal/call-ava/" + path
        raw, headers = await asyncio.to_thread(signed_phone_json, "POST", url, payload)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4), trust_env=False
        ) as client:
            async with client.post(url, data=raw, headers=headers, allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError("phone_admin_unavailable")
                data = bytearray()
                async for chunk in response.content.iter_chunked(2048):
                    if len(data) + len(chunk) > 8192:
                        raise RuntimeError("phone_admin_unavailable")
                    data.extend(chunk)
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise RuntimeError("phone_admin_unavailable")
                return result

    async def verify(self, call_id, extension, digits):
        return await self._post(
            "verify", {"call_id": call_id, "caller_extension": extension, "digits": digits}
        )

    async def revoke(self, call_id, grant):
        return await self._post("revoke", {"call_id": call_id, "grant": grant})

    async def tool(self, name, call_id, grant, arguments):
        from src.core.phone_tools import PHONE_TOOLS

        if name not in PHONE_TOOLS:
            raise ValueError("phone_tool_refused")
        return await self._post(
            "tools/" + name, {"call_id": call_id, "grant": grant, "arguments": arguments}
        )


class EnginePhone:
    def __init__(self, engine):
        self.engine = engine
        self.client = PhoneClient()

    async def answer(self, call_id):
        await self.engine.ari_client.answer_channel(call_id)

    async def hangup(self, call_id):
        await self.engine.ari_client.hangup_channel(call_id)

    async def play(self, call_id, uri):
        # This ARI primitive registers the waiter before the request and checks
        # the final PlaybackFinished state, including a missing media file.
        return await self.engine._play_outbound_voicemail(call_id, uri, timeout_sec=6)

    async def verify(self, call_id, extension, digits):
        return await self.client.verify(call_id, extension, digits)

    async def revoke(self, call_id, grant):
        await self.client.revoke(call_id, grant)

    async def record(self, call_id, start, admitted):
        import logging
        from src.core.call_history import CallRecord, get_call_history_store_async
        from src.core.call_ava_agent import METHOD

        try:
            end = datetime.now(timezone.utc)
            store = await get_call_history_store_async()
            await store.save(
                CallRecord(
                    call_id=call_id,
                    start_time=start,
                    end_time=end,
                    duration_seconds=(end - start).total_seconds(),
                    provider_name="call_ava",
                    routing_method=METHOD,
                    outcome="completed" if admitted else "failed",
                )
            )
        except Exception:
            logging.getLogger(__name__).warning("phone_history_unavailable")

    async def model(self, call_id, grant, route):
        from src.core.call_ava_agent import serve_phone

        await serve_phone(self.engine, call_id, grant, route, self.client)
