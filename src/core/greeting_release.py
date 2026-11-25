"""Correlate file greeting playback with release in one ordered ARI event stream."""
from dataclasses import dataclass
import time

from .models import PlaybackRef


@dataclass
class _ActiveGreeting:
    playback: PlaybackRef
    expires: float
    phase: str = "playing"


class GreetingReleaseObserver:
    """Ephemeral, channel-scoped evidence. A fresh connection starts empty."""

    def __init__(self):
        self.active = {}

    async def observe(self, event, store):
        kind = event.get("type")
        if kind in ("PlaybackStarted", "PlaybackFinished"):
            playback = event.get("playback") or {}
            target, pid = playback.get("target_uri"), playback.get("id")
            if not isinstance(target, str) or not target.startswith("channel:") or not isinstance(pid, str) or not pid:
                return False
            channel = target.removeprefix("channel:")
            if kind == "PlaybackStarted":
                self.active.pop(channel, None)
                if store is None or playback.get("state") != "playing":
                    return False
                ref = await store.get_playback(pid)
                if not ref or ref.channel_id != channel or ref.stage_event != "greeting_audio_first_sent":
                    return False
                session = await store.get_by_channel_id(channel)
                if session and session.call_id == ref.call_id and session.caller_channel_id == channel:
                    if len(self.active) >= 1024:
                        self.active.pop(next(iter(self.active)))
                    self.active[channel] = _ActiveGreeting(ref, time.monotonic() + 60)
                return False
            current = self.active.get(channel)
            if current and current.playback.playback_id == pid:
                if current.phase == "releasing" and playback.get("state") == "failed":
                    current.phase = "interrupted"
                else:
                    self.active.pop(channel)
            return False
        channel = (event.get("channel") or {}).get("id")
        current = self.active.get(channel)
        if current is None:
            return False
        if kind == "StasisStart" or current.expires < time.monotonic() or current.playback.cancel_cleanup_pending:
            self.active.pop(channel)
        elif kind == "ChannelHangupRequest" and current.phase == "playing":
            current.phase = "releasing"
        elif kind == "ChannelDestroyed":
            self.active.pop(channel)
            return current.phase == "interrupted"
        return False
