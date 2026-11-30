"""A bounded sampler of the engine's Prometheus text for ``query_metrics`` (AG1 §5.3).

Every 5 seconds while the assistant container is enabled, Core reads the engine's
``/metrics`` (at most 256 KiB), keeps only the allowlisted series below, and holds the
last 60 samples. Provider and pipeline labels pass through the viewer display-id rule.
Histograms keep only their ``_sum`` and ``_count``. A counter that goes backwards is a
reset: its delta restarts from the new value. Unknown names are refused with the list.
"""
import asyncio
from collections import deque
import logging
import re
import time

import httpx

INTERVAL = 5
RING = 60
MAX_BYTES = 256 * 1024
STALE_SECONDS = 3 * INTERVAL
ALLOWLIST = {
    "ai_agent_stt_to_tts_seconds": "histogram",
    "ai_agent_turn_response_seconds": "histogram",
    "ai_agent_barge_in_reaction_seconds": "histogram",
    "ai_agent_barge_in_actions_total": "counter",
    "ai_agent_barge_in_events_total": "counter",
    "ai_agent_call_duration_seconds": "histogram",
    "ai_agent_vad_frames_total": "counter",
    "ai_agent_vad_confidence": "histogram",
    "ai_agent_streaming_active": "gauge",
    "ai_agent_streaming_fallbacks_total": "counter",
    "ai_agent_stream_underflow_events_total": "counter",
    "ai_agent_stream_first_frame_seconds": "histogram",
    "ai_agent_stream_end_reason_total": "counter",
    "ai_agent_streaming_jitter_buffer_depth": "gauge",
    "ai_agent_openai_provider_output_sample_rate_hz": "gauge",
    "ai_agent_openai_measured_output_sample_rate_hz": "gauge",
    "ai_agent_deepgram_input_sample_rate_hz": "gauge",
    "ai_agent_deepgram_output_sample_rate_hz": "gauge",
    "ai_agent_audiosocket_active_connections": "gauge",
    "ai_agent_no_input_events_total": "counter",
}
_LINE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([-+]?(?:[0-9.]+(?:[eE][-+]?[0-9]+)?|NaN|[+-]?Inf))(?:\s+[0-9]+)?$")
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')
_DISPLAY_LABELS = {"provider", "pipeline"}
_MAX_SERIES = 512


def _base(name):
    for suffix in ("_sum", "_count"):
        if name.endswith(suffix) and ALLOWLIST.get(name[: -len(suffix)]) == "histogram":
            return name[: -len(suffix)], suffix
    if ALLOWLIST.get(name) in {"counter", "gauge"}:
        return name, ""
    return None, None


def parse(text):
    """Allowlisted samples only, as {series key: value}; labels mapped through display ids."""
    from services.viewer_projection import display_id
    samples = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = _LINE.match(line.strip())
        if not match:
            continue
        base, suffix = _base(match.group(1))
        if base is None:
            continue
        labels = []
        for key, value in _LABEL.findall(match.group(2) or ""):
            if key == "le":
                break
            labels.append((key, display_id(value) if key in _DISPLAY_LABELS else value[:64]))
        else:
            try:
                value = float(match.group(3))
            except ValueError:
                continue
            key = base + suffix + ("{" + ",".join(f"{k}={v}" for k, v in sorted(labels)) + "}" if labels else "")
            samples[key] = value
            if len(samples) >= _MAX_SERIES:
                break
    return samples


class Sampler:
    def __init__(self, *, clock=time.time):
        self.clock = clock
        self.ring = deque(maxlen=RING)
        self.last_ok = None

    def add(self, text):
        self.ring.append((self.clock(), parse(text)))
        self.last_ok = self.clock()

    def stale(self):
        return self.last_ok is None or self.clock() - self.last_ok > STALE_SECONDS

    def query(self, names, window_s=None):
        """Current values and windowed deltas for allowlisted names; unknown names are refused."""
        unknown = sorted(set(names) - set(ALLOWLIST))
        if unknown or not names:
            return {"error": "unknown_metric", "unknown": unknown, "allowlist": sorted(ALLOWLIST)}
        window = max(INTERVAL, min(int(window_s or 60), INTERVAL * RING))
        if not self.ring:
            return {"series": [], "stale": True, "window_s": window}
        now, latest = self.ring[-1]
        start = next(((at, values) for at, values in self.ring if at >= now - window), self.ring[0])
        series = []
        for key, value in sorted(latest.items()):
            base = key.split("{", 1)[0]
            family = _base(base)[0]
            if family not in names:
                continue
            entry = {"series": key, "value": value}
            if ALLOWLIST[family] != "gauge":
                before = start[1].get(key)
                entry["delta"] = value if before is None or value < before else value - before
            series.append(entry)
        return {"series": series, "stale": self.stale(), "window_s": int(now - start[0]) or window,
                "samples": len(self.ring)}


SAMPLER = Sampler()


def read(names, window_s=None, sampler=None):
    """query_metrics' view: [{metric, labels, current, delta, samples, stale}]; unknown names raise ValueError."""
    sampler = sampler or SAMPLER
    answer = sampler.query(list(names), window_s)
    if "error" in answer:
        raise ValueError("unknown_metric: " + ", ".join(answer["unknown"]))
    rows = []
    for entry in answer["series"]:
        name, _, rest = entry["series"].partition("{")
        labels = dict(part.split("=", 1) for part in rest.rstrip("}").split(",") if "=" in part)
        rows.append({"metric": name, "labels": labels, "current": entry["value"], "delta": entry.get("delta"),
                     "samples": answer.get("samples", 0), "stale": answer["stale"]})
    return rows


async def scrape_once(sampler=SAMPLER):
    from api.system import _ai_engine_health_urls
    urls = await asyncio.to_thread(_ai_engine_health_urls, "/metrics")
    async with httpx.AsyncClient(timeout=httpx.Timeout(2, connect=1), trust_env=False, follow_redirects=False) as client:
        for url in urls:
            try:
                async with client.stream("GET", url) as response:
                    if response.status_code != 200:
                        continue
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_BYTES:
                            return False
                        body.extend(chunk)
            except httpx.HTTPError:
                continue
            await asyncio.to_thread(sampler.add, body.decode("utf-8", "replace"))
            return True
    return False


async def run(stop, enabled, sampler=SAMPLER):
    """Sample while ``enabled()`` says the assistant container is on."""
    while not stop.is_set():
        try:
            if await asyncio.to_thread(enabled):
                await scrape_once(sampler)
        except Exception:
            logging.getLogger(__name__).debug("Metrics sample skipped")
        try:
            await asyncio.wait_for(stop.wait(), timeout=INTERVAL)
        except asyncio.TimeoutError:
            pass
