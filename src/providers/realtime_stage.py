"""Correlate native Realtime response IDs with their initiating turn."""


class RealtimeStageTurn:
    def __init__(self):
        self._pending = 0
        self._origin = None
        self.response_id = None
        self.active_purpose = None

    def request(self, origin: str) -> None:
        self._pending += 1
        # Two concurrent causes cannot be matched by arrival order.
        self._origin = origin if self._pending == 1 else None

    def created(self, response_id: str) -> None:
        self.response_id = response_id
        self.active_purpose = self._origin if self._origin in ("greeting", "model_reply") else None
        self._pending = max(0, self._pending - 1)
        self._origin = None

    def purpose(self, response_id: str | None) -> str | None:
        if response_id and response_id == self.response_id:
            return self.active_purpose
        return None


class NativeAudioTurn:
    """Attribute an unnumbered provider burst to one observed initiating event.

    Pending caller speech never relabels a burst already playing. Competing
    greeting, speech, and announcement requests have no reliable ordering.
    """

    def __init__(self, *, hosted_greeting=False):
        self.pending = "greeting" if hosted_greeting else None
        self.active = None

    def requested(self, purpose):
        if self.pending and self.pending != purpose:
            self.pending = "ambiguous"
        else:
            self.pending = purpose

    def text_purpose(self, in_audio_burst):
        return self.active if in_audio_burst else self.pending

    def start_audio(self):
        self.active = self.pending if self.pending in ("greeting", "model_reply") else None
        self.pending = None
