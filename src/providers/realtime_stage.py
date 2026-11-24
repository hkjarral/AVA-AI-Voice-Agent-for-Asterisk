"""Correlate native Realtime response IDs with their initiating turn."""


class RealtimeStageTurn:
    def __init__(self):
        self._pending = 0
        self._origin = None
        self._response_id = None
        self._purpose = None

    def request(self, origin: str) -> None:
        self._pending += 1
        # Two concurrent causes cannot be matched by arrival order.
        self._origin = origin if self._pending == 1 else None

    def created(self, response_id: str) -> None:
        self._response_id = response_id
        self._purpose = self._origin if self._origin in ("greeting", "model_reply") else None
        self._pending = max(0, self._pending - 1)
        self._origin = None

    def purpose(self, response_id: str | None) -> str | None:
        if response_id and response_id == self._response_id:
            return self._purpose
        return None
