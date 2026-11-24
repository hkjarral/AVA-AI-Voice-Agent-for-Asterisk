"""Process-local, bounded sliding-window counters for Admin UI login attempts."""

import hashlib
import math
import time
from collections import OrderedDict, deque


class LoginThrottle:
    def __init__(
        self, max_failures: int = 5, window_s: int = 900, lockout_s: int = 900, clock=time.monotonic
    ):
        self._max_failures = max_failures
        self._window_s = window_s
        self._lockout_s = lockout_s
        self._clock = clock
        self._failures: OrderedDict[bytes, deque[float]] = OrderedDict()

    @staticmethod
    def _key_id(key: str) -> bytes:
        # A username comes from form data. Bound its retained size as well as the key count.
        return hashlib.sha256(key.encode()).digest()

    def retry_after(self, key: str) -> int:
        return self._retry_after(self._key_id(key), self._clock())

    def _retry_after(self, key_id: bytes, now: float) -> int:
        failures = self._failures.get(key_id)
        if failures is None or len(failures) < self._max_failures:
            return 0
        remaining = failures[-1] + self._lockout_s - now
        if remaining > 0:
            return math.ceil(remaining)
        del self._failures[key_id]
        return 0

    def record_failure(self, key: str) -> None:
        now = self._clock()
        key_id = self._key_id(key)
        if self._retry_after(key_id, now):
            return
        failures = self._failures.get(key_id)
        if failures is None:
            if len(self._failures) == 10_000:
                self._failures.popitem(last=False)
            failures = self._failures[key_id] = deque()
        while failures and failures[0] <= now - self._window_s:
            failures.popleft()
        failures.append(now)

    def record_success(self, key: str) -> None:
        self._failures.pop(self._key_id(key), None)
