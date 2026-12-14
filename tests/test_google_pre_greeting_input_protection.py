"""Google engine-gated caller input before the first greeting audio.

Engine playback gating engages on the first playback token. Before it does, caller
audio on an engine-gated Google session reaches Google unless the pre-greeting guard
substitutes silence. Google's server VAD can treat that audio as an interruption and
discard the in-progress greeting generation.

Tests that expect real caller audio assert the provider payload first, so they also
describe unchanged behavior on a tree without the guard.
"""
import time as real_time
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

import src.core.session_store as session_store_module
import src.engine as engine_module
from src.audio.audiosocket_protocol import AudioSocketAudioFrame
from src.config import BargeInConfig
from src.core.models import CallSession
from src.engine import Engine
from tests.test_deferred_transfer_commit_audio_gate import _build_engine
from tests.test_google_playback_input_protection import PCM, ingress_fixture, receive
from tests.test_websocket_provider_contracts import _Provider, _capabilities, _register_session

TRANSPORTS = ["audiosocket", "externalmedia", "websocket"]
WALL0 = 1000.0
MONO0 = 100.0
SILENCE = bytes(len(PCM))
ENGAGED = "Google pre-greeting input protection engaged"
RELEASED = "Google pre-greeting input protection released"
HELPER = "_google_pre_greeting_decision"
CHECK_FAILED = "Google pre-greeting protection check failed"


class _Clock:
    """Controllable stand-in for the engine module's wall and monotonic clocks."""

    def __init__(self):
        """Start both clocks at fixed values."""
        self.wall = WALL0
        self.mono = MONO0

    def time(self):
        """Return the controlled wall-clock time."""
        return self.wall

    def monotonic(self):
        """Return the controlled monotonic time."""
        return self.mono

    def at(self, elapsed_ms):
        """Advance both clocks to elapsed_ms after the fixture's call start."""
        self.mono = MONO0 + elapsed_ms / 1000
        self.wall = WALL0 + elapsed_ms / 1000

    def __getattr__(self, name):
        """Delegate any other time function to the real module."""
        return getattr(real_time, name)


class _Log:
    """Records structured log calls so a test can count per-call lines."""

    def __init__(self):
        """Start with no recorded events."""
        self.events = []

    def __getattr__(self, level):
        """Return a recorder for any log level."""
        def record(event, *args, **kwargs):
            """Record one log call as (level, event, fields)."""
            self.events.append((level, event, kwargs))
        return record

    def named(self, event):
        """Return the recorded entries for one event name."""
        return [entry for entry in self.events if entry[1] == event]


def configure_call(e, s, p, *, window_ms=2500, greeting="Thanks for calling.", start_mono=MONO0):
    """Configure one call's window, greeting and call start on both clocks."""
    e.config.barge_in.pre_greeting_input_suppress_ms = window_ms
    p.config.greeting = greeting
    s.start_monotonic = start_mono
    s.start_time = datetime.fromtimestamp(WALL0 + (start_mono - MONO0), tz=timezone.utc)


async def pre_greeting_fixture(monkeypatch, transport, *, full_duplex=False, kind="google_live", guard_ms=0, **call):
    """Build an ingress engine with a controlled clock, recorded logs and a configured greeting."""
    e, s, p = await ingress_fixture(transport, full_duplex=full_duplex, kind=kind, guard_ms=guard_ms)
    configure_call(e, s, p, **call)
    clock, log = _Clock(), _Log()
    monkeypatch.setattr(engine_module, "time", clock)
    monkeypatch.setattr(engine_module, "logger", log)
    return e, s, p, clock, log


def sent(p):
    """Return the payload of the most recent provider send."""
    return p.send_audio.await_args.args[0]


def helper_reports(e, s):
    """Return whether the guard protects the session now, or None on a tree without the guard."""
    check = getattr(e, HELPER, None)
    return None if check is None else check(s)[0]


async def receive_for(e, transport, call_id, conn_id):
    """Deliver one caller frame for a specific call on the given transport."""
    if transport == "audiosocket":
        await e._audiosocket_handle_audio(conn_id, AudioSocketAudioFrame(PCM, 0x12, "slin16", 16000))
    else:
        await e._on_transport_pcm(call_id, PCM, 16000, source=transport)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("elapsed_ms", [2500, 4000])
async def test_caller_audio_flows_after_the_window(monkeypatch, transport, elapsed_ms):
    """Caller audio received after the window elapses reaches the provider unchanged."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    clock.at(elapsed_ms)
    await receive(e, transport)
    assert sent(p) == PCM
    assert not log.named(ENGAGED)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("elapsed_ms", [0, 100, 2499])
async def test_caller_audio_is_silenced_inside_the_window(monkeypatch, transport, elapsed_ms):
    """Caller audio received before the window elapses is replaced with silence."""
    e, s, p, clock, _ = await pre_greeting_fixture(monkeypatch, transport)
    clock.at(elapsed_ms)
    await receive(e, transport)
    assert p.send_audio.await_count == 1
    assert sent(p) == SILENCE
    # Pre-greeting frames are not caller barge-in evidence for the local fallback.
    e._maybe_provider_barge_in_fallback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_window_expiry_releases_input_even_when_no_greeting_arrives(monkeypatch, transport):
    """Window expiry restores caller audio without a greeting and never re-engages."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == SILENCE
    clock.at(2600)
    await receive(e, transport)
    assert sent(p) == PCM
    # Even a clock that reads inside the window again cannot re-engage a released guard.
    clock.at(200)
    await receive(e, transport)
    assert sent(p) == PCM
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == ["window_expired"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("step_s", [-2.0, 5.0], ids=["wall-back", "wall-forward"])
@pytest.mark.parametrize("when", ["before-engagement", "after-engagement"])
async def test_wall_clock_steps_do_not_change_the_window(monkeypatch, transport, step_s, when):
    """The window follows the monotonic clock, so wall-clock steps neither extend nor shorten it."""
    e, s, p, clock, _ = await pre_greeting_fixture(monkeypatch, transport)
    clock.at(100)
    if when == "before-engagement":
        clock.wall += step_s
    await receive(e, transport)
    assert sent(p) == SILENCE
    if when == "after-engagement":
        clock.wall += step_s
    clock.mono = MONO0 + 2.4
    await receive(e, transport)
    assert sent(p) == SILENCE
    clock.mono = MONO0 + 2.6
    await receive(e, transport)
    assert sent(p) == PCM


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_greeting_playback_hands_over_to_existing_gating(monkeypatch, transport):
    """Greeting playback releases the guard and leaves silencing to playback gating."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == SILENCE
    # The first playback token disables capture, so the existing gate silences input.
    await e.session_store.set_gating_token(s.call_id, "stream:greeting")
    clock.at(200)
    await receive(e, transport)
    assert sent(p) == SILENCE
    # Once the greeting has started, the pre-greeting window no longer applies,
    # even though the configured window has not yet elapsed.
    await e.session_store.clear_gating_token(s.call_id, "stream:greeting")
    clock.at(300)
    await receive(e, transport)
    assert sent(p) == PCM
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == ["greeting_started"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize(
    "full_duplex,kind",
    [(True, "google_live"), (False, "openai_realtime"), (False, "grok"), (False, "deepgram"), (False, "elevenlabs_agent")],
)
async def test_full_duplex_and_other_providers_keep_real_caller_audio(monkeypatch, transport, full_duplex, kind):
    """Full-duplex Google and other providers never engage the guard."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport, full_duplex=full_duplex, kind=kind)
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == PCM
    assert not log.named(ENGAGED)
    assert "google_pre_greeting_protection" not in s.audio_diagnostics
    assert helper_reports(e, s) in (None, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize(
    "call",
    [
        {"window_ms": 0},
        {"window_ms": -5},
        {"start_mono": 0.0},
        {"greeting": ""},
        {"greeting": "   "},
        {"greeting": None},
    ],
    ids=["zero-disables", "negative-disables", "no-start", "empty-greeting", "blank-greeting", "no-greeting"],
)
async def test_caller_audio_flows_when_the_guard_does_not_apply(monkeypatch, transport, call):
    """A disabled window, missing call start or missing greeting forwards caller audio."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport, **call)
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == PCM
    assert not log.named(ENGAGED)
    assert helper_reports(e, s) in (None, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_malformed_call_start_forwards_caller_audio_without_raising(monkeypatch, transport):
    """Malformed session state declines protection instead of failing ingress."""
    e, s, p, clock, _ = await pre_greeting_fixture(monkeypatch, transport)
    s.start_monotonic = "not-a-number"
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == PCM
    assert helper_reports(e, s) in (None, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_malformed_call_start_logs_the_declined_check_once_per_call(monkeypatch, transport):
    """A check that keeps failing leaves one debug line with the call and the exception."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    s.start_monotonic = "not-a-number"
    for elapsed_ms in (100, 120, 140, 160, 180):
        clock.at(elapsed_ms)
        await receive(e, transport)
        assert sent(p) == PCM
    failures = log.named(CHECK_FAILED)
    assert len(failures) == 1, "expected exactly one debug line for the declined check"
    assert failures[0][0] == "debug"
    assert failures[0][2] == {"call_id": s.call_id, "exc_info": True}


class _RefusingDiagnostics(dict):
    """Per-call diagnostics that refuse any pre-greeting entry, as a malformed session might."""

    def __setitem__(self, key, value):
        """Refuse pre-greeting keys and store every other key normally."""
        if "pre_greeting" in str(key):
            raise RuntimeError("diagnostics refused the entry")
        super().__setitem__(key, value)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_declined_check_never_raises_when_its_log_state_cannot_be_recorded(monkeypatch, transport):
    """A failed check whose once-per-call state cannot be stored still forwards audio and never floods."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    s.start_monotonic = "not-a-number"
    s.audio_diagnostics = _RefusingDiagnostics(s.audio_diagnostics)
    for elapsed_ms in (100, 120, 140):
        clock.at(elapsed_ms)
        await receive(e, transport)
        assert sent(p) == PCM
    assert not log.named(CHECK_FAILED)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("handoff", ["full_duplex", "other_provider"])
async def test_playback_start_outranks_a_handoff_in_the_release_reason(monkeypatch, transport, handoff):
    """A first playback that started before the next frame is the release reason, even after a handoff."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    e.provider_kinds["other-instance"] = "openai_realtime"
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == SILENCE

    await e.session_store.set_gating_token(s.call_id, "stream:greeting")
    if handoff == "full_duplex":
        p.uses_full_duplex_barge_in = lambda: True
    else:
        s.provider_name = "other-instance"
    clock.at(200)
    await receive(e, transport)
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == ["greeting_started"]
    assert s.audio_diagnostics["google_pre_greeting_protection"]["released"] == "greeting_started"


# Hot reload scenarios. Each step is (elapsed_ms, actions, expected payload), and
# the actions run before that step's frame: an int reloads
# barge_in.pre_greeting_input_suppress_ms on the running engine, and "playback"
# starts and ends one playback, as a short greeting does.
RELOAD_SCENARIOS = {
    "larger-value-extends-an-engaged-guard": (
        2500,
        [(100, (), SILENCE), (2000, (5000,), SILENCE), (3000, (), SILENCE), (4990, (), SILENCE), (5000, (), PCM)],
        ["window_expired"],
    ),
    "value-equal-to-elapsed-releases": (
        2500,
        [(100, (), SILENCE), (1000, (1000,), PCM)],
        ["window_expired"],
    ),
    "value-below-elapsed-releases": (
        2500,
        [(100, (), SILENCE), (1000, (500,), PCM)],
        ["window_expired"],
    ),
    "zero-releases": (
        2500,
        [(100, (), SILENCE), (200, (0,), PCM)],
        ["not_applicable"],
    ),
    "unengaged-call-engages-after-reload": (
        0,
        [(100, (), PCM), (200, (2500,), SILENCE), (2490, (), SILENCE), (2500, (), PCM)],
        ["window_expired"],
    ),
    "unengaged-call-stays-open-after-playback": (
        0,
        [(100, (), PCM), (200, ("playback", 2500), PCM), (300, (), PCM)],
        [],
    ),
    "unengaged-call-stays-open-when-the-new-window-has-elapsed": (
        0,
        [(100, (), PCM), (3000, (2500,), PCM)],
        [],
    ),
    "expired-guard-stays-released": (
        2500,
        [(100, (), SILENCE), (2600, (), PCM), (2700, (10000,), PCM)],
        ["window_expired"],
    ),
    "disabled-guard-stays-released": (
        2500,
        [(100, (), SILENCE), (200, (0,), PCM), (300, (2500,), PCM)],
        ["not_applicable"],
    ),
    "playback-outranks-a-window-shortened-below-elapsed": (
        2500,
        [(100, (), SILENCE), (1500, ("playback", 1000), PCM)],
        ["greeting_started"],
    ),
    "playback-outranks-a-window-that-elapsed-on-its-own": (
        2500,
        [(100, (), SILENCE), (3000, ("playback",), PCM)],
        ["greeting_started"],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("scenario", list(RELOAD_SCENARIOS))
async def test_hot_reloaded_window_applies_at_the_next_frame(monkeypatch, transport, scenario):
    """A reloaded window takes effect at the next frame, measured from the call's own start."""
    window_ms, steps, reasons = RELOAD_SCENARIOS[scenario]
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport, window_ms=window_ms)
    for elapsed_ms, actions, expected in steps:
        for action in actions:
            if action == "playback":
                await e.session_store.set_gating_token(s.call_id, "stream:greeting")
                await e.session_store.clear_gating_token(s.call_id, "stream:greeting")
            else:
                e.config.barge_in.pre_greeting_input_suppress_ms = action
        clock.at(elapsed_ms)
        await receive(e, transport)
        assert sent(p) == expected, f"unexpected payload at {elapsed_ms} ms"
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == reasons
    assert len(log.named(ENGAGED)) == (1 if SILENCE in [step[2] for step in steps] else 0)
    if not reasons:
        assert "google_pre_greeting_protection" not in s.audio_diagnostics


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_frames_before_the_provider_session_starts_are_not_classified(monkeypatch, transport):
    """Frames dropped before the provider session is active never count as protected."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    s.provider_session_active = False
    clock.at(100)
    await receive(e, transport)
    p.send_audio.assert_not_awaited()
    assert "google_pre_greeting_protection" not in s.audio_diagnostics
    assert not log.named(ENGAGED)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_post_tts_guard_after_the_greeting_leaves_pre_greeting_counters_alone(monkeypatch, transport):
    """Pre-greeting silence hands over to playback gating, then to the post-TTS guard."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport, guard_ms=600)
    monkeypatch.setattr(session_store_module, "time", clock)
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == SILENCE
    await e.session_store.set_gating_token(s.call_id, "stream:greeting")
    clock.at(200)
    await receive(e, transport)
    assert sent(p) == SILENCE
    pre_greeting = dict(s.audio_diagnostics["google_pre_greeting_protection"])
    assert pre_greeting == {"frames": 1, "duration_ms": 20.0, "released": "greeting_started"}
    # Playback ends at 250 ms, so the 600 ms post-TTS guard covers the next frames.
    clock.at(250)
    await e.session_store.clear_gating_token(s.call_id, "stream:greeting")
    for elapsed_ms in (300, 400):
        clock.at(elapsed_ms)
        await receive(e, transport)
        assert sent(p) == SILENCE
    assert s.audio_diagnostics["google_post_tts_protection"]["frames"] == 2
    assert s.audio_diagnostics["google_pre_greeting_protection"] == pre_greeting
    clock.at(1000)
    await receive(e, transport)
    assert sent(p) == PCM
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == ["greeting_started"]
    assert len(log.named(ENGAGED)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
@pytest.mark.parametrize("handoff", ["full_duplex", "other_provider"])
async def test_handoff_mid_window_releases_once_and_never_re_engages(monkeypatch, transport, handoff):
    """A session that stops qualifying releases as not_applicable and stays released."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    e.provider_kinds["other-instance"] = "openai_realtime"
    clock.at(100)
    await receive(e, transport)
    assert sent(p) == SILENCE

    if handoff == "full_duplex":
        p.uses_full_duplex_barge_in = lambda: True
    else:
        s.provider_name = "other-instance"
    clock.at(200)
    await receive(e, transport)
    assert sent(p) == PCM

    if handoff == "full_duplex":
        p.uses_full_duplex_barge_in = lambda: False
    else:
        s.provider_name = "named-instance"
    clock.at(300)
    await receive(e, transport)
    assert sent(p) == PCM
    assert len(log.named(ENGAGED)) == 1
    assert [entry[2]["reason"] for entry in log.named(RELEASED)] == ["not_applicable"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_engage_and_release_are_logged_once_per_call(monkeypatch, transport):
    """Engagement and release each log one line and record diagnostics."""
    e, s, p, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    for elapsed_ms in (100, 120, 140, 160, 2600, 2620):
        clock.at(elapsed_ms)
        await receive(e, transport)

    engaged, released = log.named(ENGAGED), log.named(RELEASED)
    assert len(engaged) == 1 and len(released) == 1
    assert engaged[0][0] == "info" and released[0][0] == "info"
    assert engaged[0][2] == {"call_id": s.call_id, "window_ms": 2500, "elapsed_ms": 100}
    assert released[0][2] == {
        "call_id": s.call_id,
        "reason": "window_expired",
        "elapsed_ms": 2600,
        "frames": 4,
        "duration_ms": 80,
    }
    assert s.audio_diagnostics["google_pre_greeting_protection"] == {
        "frames": 4,
        "duration_ms": 80.0,
        "released": "window_expired",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", TRANSPORTS)
async def test_concurrent_calls_keep_independent_windows(monkeypatch, transport):
    """Each call measures its own window and keeps its own release state."""
    e, s1, p1, clock, log = await pre_greeting_fixture(monkeypatch, transport)
    p2 = _Provider(_capabilities())
    p2.uses_full_duplex_barge_in = lambda: False
    e._call_providers["call-2"] = p2
    e.conn_to_channel["conn-2"] = "call-2"
    s2 = await _register_session(e, "call-2", provider_name="named-instance", capture_enabled=True)
    s2.media_rx_confirmed = True
    s2.audio_diagnostics["inbound_first_frame"] = True
    s2.vad_state["format_probe_done"] = True
    configure_call(e, s2, p2, start_mono=MONO0 + 1.5)

    async def frame(elapsed_ms):
        """Deliver one frame on each call at the given time after the first call started."""
        clock.at(elapsed_ms)
        await receive_for(e, transport, "call-1", "conn")
        await receive_for(e, transport, "call-2", "conn-2")
        return sent(p1), sent(p2)

    assert await frame(1600) == (SILENCE, SILENCE)
    assert await frame(2600) == (PCM, SILENCE)
    assert await frame(4100) == (PCM, PCM)
    assert [entry[2]["call_id"] for entry in log.named(ENGAGED)] == ["call-1", "call-2"]
    assert [(entry[2]["call_id"], entry[2]["elapsed_ms"]) for entry in log.named(RELEASED)] == [
        ("call-1", 2600),
        ("call-2", 2600),
    ]


@pytest.mark.asyncio
async def test_call_end_summary_carries_counters_while_the_guard_is_engaged(monkeypatch):
    """Cleanup during an engaged guard still reports the protected frames in RCA_CALL_END."""
    engine = _build_engine()
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    engine.ari_client.destroy_bridge = AsyncMock(return_value=True)
    session = CallSession(call_id="call-rca", caller_channel_id="call-rca")
    # Engaged state as recorded by the guard: counters present, not yet released.
    session.audio_diagnostics["google_pre_greeting_protection"] = {"frames": 3, "duration_ms": 60.0}
    await engine.session_store.upsert_call(session)
    log = _Log()
    monkeypatch.setattr(engine_module, "logger", log)

    await engine._cleanup_call("call-rca")

    summaries = log.named("RCA_CALL_END")
    assert len(summaries) == 1
    assert summaries[0][2]["google_pre_greeting_protection"] == {"frames": 3, "duration_ms": 60.0}


@pytest.mark.asyncio
async def test_session_creation_stamps_a_monotonic_call_start(monkeypatch):
    """The ARI entry path records the call start on the monotonic clock."""
    clock = _Clock()
    clock.mono = 4321.5
    monkeypatch.setattr(engine_module, "time", clock)
    engine = Engine.__new__(Engine)
    engine._outbound_attempt_meta_by_attempt_id = {}
    engine._outbound_attempt_meta_by_channel_id = {}
    engine.config = SimpleNamespace(
        default_provider="google_live",
        audio_transport="audiosocket",
        downstream_mode="stream",
        providers={"google_live": {"model": "gemini-live"}},
        streaming=None,
        vad=None,
        barge_in=None,
        audiosocket=SimpleNamespace(format="slin", port=8090),
    )
    engine.ari_client = SimpleNamespace(
        send_command=AsyncMock(return_value={}),
        answer_channel=AsyncMock(),
        create_bridge=AsyncMock(return_value="bridge-1"),
        add_channel_to_bridge=AsyncMock(return_value=True),
    )
    engine.session_store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=None))
    engine.bridges = {}
    engine._called_number_cache = {}
    engine._get_provider_kind = lambda provider: provider
    engine._tool_generation = None
    engine._resolve_session_tool_runtime = lambda _session: None
    engine._should_use_local_vad = lambda _provider: False
    engine.vad_manager = None
    engine._cleanup_call = AsyncMock()
    captured = []

    async def save(session, *, new=False):
        """Capture the new session, then stop setup at the first update."""
        if new:
            captured.append(deepcopy(session))
            return
        raise RuntimeError("stop after initial session registration")

    engine._save_session = save
    await Engine._handle_caller_stasis_start_hybrid(
        engine, "monotonic-start-call", {"caller": {"name": "Test", "number": "anonymous"}}
    )
    assert captured and getattr(captured[0], "start_monotonic", None) == 4321.5


def test_config_default_and_bounds():
    """The setting defaults to 8000 ms and accepts only whole numbers from 0 to 10000 ms."""
    assert BargeInConfig().pre_greeting_input_suppress_ms == 8000
    assert BargeInConfig(pre_greeting_input_suppress_ms=0).pre_greeting_input_suppress_ms == 0
    assert BargeInConfig(pre_greeting_input_suppress_ms=10000).pre_greeting_input_suppress_ms == 10000
    for invalid in (-1, 10001, "2500", 2500.0, True):
        with pytest.raises(ValidationError):
            BargeInConfig(pre_greeting_input_suppress_ms=invalid)


def test_call_diagnostics_snapshot_records_the_window():
    """Per-call diagnostics snapshots include the setting."""
    from src.core.call_diagnostics import BARGE_FIELDS

    assert "pre_greeting_input_suppress_ms" in BARGE_FIELDS
