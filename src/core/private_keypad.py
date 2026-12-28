"""Private mid-call PIN entry for one caller identity challenge. No live call path imports this module yet."""

import asyncio
import math
from enum import Enum
from typing import Awaitable, Callable, Protocol

from src.core.caller_identity import AccessRequest, CallerIdentity, VerificationPolicy, VerificationSession

PIN_LENGTH = 6


class KeypadMedia(Protocol):
    """The owning call's media. Every method must be bounded and keep digits out of logs."""

    async def isolate(self) -> bool:
        """Save the current state, then stop recording, transcription and upstream audio.

        Return True only when all of them are confirmed stopped.
        """

    def private(self) -> bool:
        """True while the isolation holds and this call and Agent still own the media."""

    async def prompt(self, *, retry: bool) -> bool:
        """Play a local prompt. Return True when it finished. Cancelling it stops the playback."""

    async def restore(self) -> None:
        """Put back the saved state, also after a partial ``isolate``. Leave media this call no longer owns alone."""


class KeypadResult(Enum):
    VERIFIED = "verified"
    REJECTED = "rejected"
    INCOMPLETE = "incomplete"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    REFUSED = "refused"


class PrivateKeypadEntry:
    """Collect one PIN for one ticket. Use an instance once, on the owning call's event loop.

    Route every key press to ``digit`` first and stop when it returns True. Call ``cancel`` on transfer, handoff and
    hangup, together with the session's own ``close``.
    """

    def __init__(
        self,
        session: VerificationSession,
        request: AccessRequest,
        media: KeypadMedia,
        verify: Callable[[AccessRequest, str], Awaitable[CallerIdentity | None]],
        access: Callable[[], tuple[VerificationPolicy, bool]],
        *,
        timeout: float,
        key_gap: float = 5.0,
        max_prompts: int = 3,
    ) -> None:
        """``access`` returns the current policy and permission. ``verify`` owns the profile limits."""
        for duration in (timeout, key_gap):
            if type(duration) not in (int, float) or not 0 < duration < math.inf:
                raise ValueError("Expected positive finite timeouts")
        if type(max_prompts) is not int or max_prompts < 1:
            raise ValueError("Expected at least one prompt")
        self._session = session
        self._request = request
        self._media = media
        self._verify = verify
        self._access = access
        self._timeout = timeout
        self._gap = key_gap
        self._max_prompts = max_prompts
        self._used = False
        self._active = False
        self._collecting = False
        self._cancelled = False
        self._invalid = False
        self._lost = False
        self._digits = bytearray()
        self._key = asyncio.Event()
        self._entry: asyncio.Task | None = None

    def digit(self, key: str) -> bool:
        """Consume a key press. False means no private entry is active and the key is an ordinary one."""
        if not self._active:
            return False
        if self._collecting:
            if not self._private():
                self._stop_collecting()
            elif key == "#":
                self._collecting = False
            elif isinstance(key, str) and len(key) == 1 and key in "0123456789" and len(self._digits) < PIN_LENGTH:
                self._digits.extend(key.encode("ascii"))
            else:
                self._invalid = True
            self._key.set()
        return True

    def cancel(self) -> None:
        """Stop and discard the input. ``run`` still restores the media and then returns CANCELLED."""
        if self._active:
            self._cancelled = True
            self._stop_collecting()
            if self._entry is not None:
                self._entry.cancel()

    async def run(self) -> KeypadResult:
        """Run the challenge. If ``restore`` fails its error is raised, any grant is revoked and the call must end."""
        if self._used:
            raise RuntimeError("Private keypad entry can only run once")
        self._used = True
        policy, permitted = self._access()
        ticket = self._session.begin(self._request, policy, permitted=permitted)
        if ticket is None:
            return KeypadResult.REFUSED
        self._active = True
        interrupted = False
        self._entry = asyncio.create_task(self._collect_and_verify(ticket))
        try:
            await asyncio.wait({self._entry}, timeout=self._timeout)
        except asyncio.CancelledError:
            interrupted = True
        self._stop_collecting()
        self._entry.cancel()
        interrupted |= await self._finish(self._entry)
        if self._entry.cancelled():
            result = KeypadResult.TIMED_OUT
        elif self._entry.exception() is not None:
            # The error could quote the input, so it is neither logged nor raised.
            result = KeypadResult.REFUSED
        else:
            result = self._entry.result()
        # Consumes this ticket if it is still pending. A newer challenge has another ticket and is not affected.
        self._session.complete(ticket, self._request, None, policy, permitted=False)

        restore = asyncio.create_task(self._media.restore())
        interrupted |= await self._finish(restore)
        self._active = False
        failed = restore.cancelled() or restore.exception() is not None
        if result is KeypadResult.VERIFIED and (failed or interrupted or self._cancelled):
            self._session.revoke()
        if interrupted:
            raise asyncio.CancelledError
        restore.result()
        return KeypadResult.CANCELLED if self._cancelled else result

    @staticmethod
    async def _finish(task: asyncio.Task) -> bool:
        """Wait for cleanup even if the caller's task is cancelled meanwhile. True if it was."""
        interrupted = False
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                interrupted = True
        return interrupted

    def _private(self) -> bool:
        """Privacy lost once ends the entry, even if the media reports private again."""
        if self._media.private() is not True:
            self._lost = True
        return not self._lost

    def _stop_collecting(self) -> None:
        self._collecting = False
        self._digits.clear()

    async def _collect_and_verify(self, ticket: object) -> KeypadResult:
        if await self._media.isolate() is not True or not self._private():
            return KeypadResult.REFUSED
        for attempt in range(self._max_prompts):
            if not await self._collect(retry=attempt > 0) or not self._private():
                return KeypadResult.REFUSED
            if len(self._digits) == PIN_LENGTH and not self._invalid:
                break
        else:
            return KeypadResult.INCOMPLETE
        pin = self._digits.decode("ascii")
        self._digits.clear()
        identity = await self._verify(self._request, pin)
        del pin
        if not self._private():
            return KeypadResult.REFUSED
        policy, permitted = self._access()
        verified = self._session.complete(ticket, self._request, identity, policy, permitted=permitted)
        return KeypadResult.VERIFIED if verified else KeypadResult.REJECTED

    async def _collect(self, *, retry: bool) -> bool:
        """Prompt and gather keys until # or a pause. A key during the prompt stops it. False if it can't be played."""
        self._digits.clear()
        self._invalid = False
        self._key.clear()
        self._collecting = True
        prompt = asyncio.create_task(self._media.prompt(retry=retry))
        pressed = asyncio.create_task(self._key.wait())
        try:
            await asyncio.wait({prompt, pressed}, return_when=asyncio.FIRST_COMPLETED)
            if not pressed.done() and prompt.result() is not True:
                return False
        finally:
            prompt.cancel()
            pressed.cancel()
            await asyncio.gather(prompt, pressed, return_exceptions=True)
        while self._collecting:
            self._key.clear()
            try:
                async with asyncio.timeout(self._gap):
                    await self._key.wait()
            except TimeoutError:
                self._collecting = False
        return True
