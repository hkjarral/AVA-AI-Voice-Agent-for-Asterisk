"""Monotonic Telegram integer IDs for a synthetic burst; independent of send timing."""
import itertools
import threading
import time


class NativeIds:
    def __init__(self, start=None):
        self._values = itertools.count(start if start is not None else time.time_ns() // 1000)
        self._lock = threading.Lock()

    def next(self):
        with self._lock:
            return next(self._values)
