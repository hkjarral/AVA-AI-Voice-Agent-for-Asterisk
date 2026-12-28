"""Private mid-call PIN entry for one caller identity challenge. No live call path imports this module yet."""

import asyncio
import math
from enum import Enum
from typing import Awaitable, Callable, Protocol

from src.core.caller_identity import AccessRequest, CallerIdentity, Trust, VerificationPolicy, VerificationSession

PIN_LENGTH = 6


class KeypadMedia(Protocol):
    """The owning call's media. Every method must be bounded, stop when cancelled and keep digits out of logs."""

    async def isolate(self) -> bool:
        """Save the current state, then stop recording, transcription and upstream audio.

        Return True only when all of them are confirmed stopped.
        """

    def private(self) -> bool:
        """True while the isolation holds and this call and Agent still own the media.

        It is only sampled. If it is lost before ``restore`` is called it must stay False, and the adapter must also
        call ``cancel``.
        """

    async def prompt(self, *, retry: bool) -> bool:
        """Play a local prompt. Return True when it finished. When cancelled, stop the playback before returning."""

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
    hangup, together with the session's own ``close``, also while the media is being restored.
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
        """``timeout`` must match the session's challenge time. ``access`` returns the current policy and permission.

        ``verify`` owns the profile limits. It must be bounded and stop when cancelled.
        """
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
        self._stopped = False
        self._isolating = False
        self._last_key: float | None = None
        self._digits = bytearray()
        self._key = asyncio.Event()
        self._entry: asyncio.Task | None = None

    def digit(self, key: str) -> bool:
        """Consume a key press. False means no private entry is active and the key is an ordinary one."""
        if not self._active:
            return False
        if self._collecting:
            now = asyncio.get_running_loop().time()
            if self._last_key is not None and now - self._last_key >= self._gap:
                # Prompt cancellation can still be draining. Consume late keys
                # without appending them to the preceding entry.
                self._collecting = False
                self._key.set()
                return True
            self._last_key = now
            if not self._private():
                self._stop()
            elif key == "#":
                self._collecting = False
            elif isinstance(key, str) and len(key) == 1 and key in "0123456789" and len(self._digits) < PIN_LENGTH:
                self._digits.extend(key.encode("ascii"))
            else:
                self._invalid = True
            self._key.set()
        return True

    def cancel(self) -> None:
        """Stop and discard the input. ``run`` still restores the media, grants nothing and returns CANCELLED."""
        self._cancelled = True
        self._stop()
        if self._entry is not None:
            self._entry.cancel()

    async def run(self) -> KeypadResult:
        """Run the challenge. Identity is granted last, once the media is back.

        If ``restore`` fails, nothing is granted, its error is raised and the call must end.
        """
        if self._used:
            raise RuntimeError("Private keypad entry can only run once")
        self._used = True
        if self._cancelled:
            return KeypadResult.CANCELLED
        candidate = self._request.candidate
        if candidate is None or candidate.trust is not Trust.PIN:
            return KeypadResult.REFUSED  # Before ``begin``, which would replace the current challenge or grant.
        policy, permitted = self._access()
        ticket = self._session.begin(self._request, policy, permitted=permitted)
        if ticket is None:
            return KeypadResult.REFUSED
        self._active = True
        self._entry = entry = asyncio.create_task(self._collect_and_verify())
        interrupted = False
        try:
            await asyncio.wait({entry}, timeout=self._timeout)
        except asyncio.CancelledError:
            interrupted = True
        # Decided before the cleanup below: a task may absorb its cancellation and still return a result.
        if not entry.done():
            result, identity = KeypadResult.TIMED_OUT, None
        elif entry.cancelled():  # An adapter or the verifier cancelled itself.
            result, identity = KeypadResult.REFUSED, None
        else:
            result, identity = entry.result()
        self._stop()
        entry.cancel()
        interrupted |= await self._settle(entry)
        self._entry = None

        restore_error = None
        if self._isolating:
            restore = asyncio.create_task(self._media.restore())
            interrupted |= await self._settle(restore)
            restore_error = asyncio.CancelledError() if restore.cancelled() else restore.exception()
        self._active = False
        if interrupted or self._cancelled or restore_error is not None:
            identity = None
        if identity is not None:
            try:
                policy, permitted = self._access()
            except Exception:
                identity = None
        # Always consumes this ticket. A newer challenge has another ticket and is not affected.
        granted = self._session.complete(ticket, self._request, identity, policy, permitted=permitted)
        if interrupted:
            raise asyncio.CancelledError from restore_error
        if restore_error is not None:
            raise RuntimeError("Call media could not be restored") from restore_error
        if self._cancelled:
            return KeypadResult.CANCELLED
        if result is KeypadResult.VERIFIED and not granted:
            return KeypadResult.REJECTED
        return result

    @staticmethod
    async def _settle(*tasks: asyncio.Task) -> bool:
        """Wait until the tasks end, even if the waiting task is cancelled meanwhile. True if it was."""
        interrupted = False
        while any(not task.done() for task in tasks):
            try:
                await asyncio.wait(tasks)
            except asyncio.CancelledError:
                interrupted = True
        for task in tasks:
            if not task.cancelled():
                task.exception()  # Retrieved, so asyncio never logs it.
        return interrupted

    def _private(self) -> bool:
        """Anything but a clear True ends the entry, even if the media reports private again."""
        try:
            private = self._media.private() is True
        except Exception:
            private = False
        self._stopped = self._stopped or not private
        return not self._stopped

    def _stop(self) -> None:
        self._stopped = True
        self._collecting = False
        self._digits.clear()

    async def _collect_and_verify(self) -> tuple[KeypadResult, CallerIdentity | None]:
        refused = KeypadResult.REFUSED, None
        try:
            self._isolating = True
            if await self._media.isolate() is not True:
                return refused
            for attempt in range(self._max_prompts):
                if not self._private() or not await self._collect(retry=attempt > 0) or not self._private():
                    return refused
                if len(self._digits) == PIN_LENGTH and not self._invalid:
                    break
            else:
                return KeypadResult.INCOMPLETE, None
            pin = self._digits.decode("ascii")
            self._digits.clear()
            identity = await self._verify(self._request, pin)
            if not self._private():
                return refused
            return (KeypadResult.REJECTED if identity is None else KeypadResult.VERIFIED), identity
        except Exception:
            # The error could quote the input, so it is not logged, raised or kept on the task.
            return refused

    async def _collect(self, *, retry: bool) -> bool:
        """Prompt and gather keys until # or a pause. A key during the prompt stops it. False if it can't be played."""
        self._digits.clear()
        self._invalid = False
        self._last_key = None
        self._key.clear()
        self._collecting = True
        prompt = asyncio.create_task(self._media.prompt(retry=retry))
        pressed = asyncio.create_task(self._key.wait())
        try:
            await asyncio.wait({prompt, pressed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            interrupted_prompt = not prompt.done() and prompt.cancelling() == 0
            prompt.cancel()
            pressed.cancel()
            if await self._settle(prompt, pressed):
                raise asyncio.CancelledError
        # Only cancellation requested here is a normal interruption. An
        # already failed prompt or failed shutdown cannot authorize a PIN.
        if prompt.cancelled():
            if not interrupted_prompt:
                return False
        elif prompt.result() is not True:
            return False
        loop = asyncio.get_running_loop()
        while self._collecting:
            self._key.clear()
            deadline = (self._last_key if self._last_key is not None else loop.time()) + self._gap
            try:
                async with asyncio.timeout_at(deadline):
                    await self._key.wait()
            except TimeoutError:
                self._collecting = False
        return True
