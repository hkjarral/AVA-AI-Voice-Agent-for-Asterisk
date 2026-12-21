from __future__ import annotations

import importlib
import json
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest


def _load_ws_protocol_modules():
    local_ai_dir = Path(__file__).resolve().parents[1] / "local_ai_server"
    sys.path.insert(0, str(local_ai_dir))
    try:
        ws_protocol = importlib.import_module("ws_protocol")
        session_mod = importlib.import_module("session")
        constants_mod = importlib.import_module("constants")
        return ws_protocol, session_mod, constants_mod
    finally:
        if sys.path and sys.path[0] == str(local_ai_dir):
            sys.path.pop(0)


class _FakeServer:
    def __init__(self):
        self.ws_auth_token = None
        self.sent_payloads = []
        self.clear_calls = []
        self.cancel_calls = []
        self.rollback_calls = []
        self.live_sessions = set()

    def _apply_tts_output_preferences(self, session, data, *, reset_if_missing=False):
        encoding = data.get("output_encoding")
        rate = data.get("output_sample_rate_hz")
        if encoding is None and rate is None and not reset_if_missing:
            return
        session.tts_output_encoding = encoding or "mulaw"
        session.tts_output_sample_rate_hz = int(rate or 8000)

    async def _send_json(self, _websocket, payload):
        self.sent_payloads.append(payload)

    def _clear_whisper_stt_suppression(self, session, *, reason: str):
        self.clear_calls.append({"call_id": session.call_id, "reason": reason})

    def _cancel_session_response_tasks(self, session, *, reason: str):
        session.output_generation += 1
        self.cancel_calls.append({"call_id": session.call_id, "reason": reason})

    def _rollback_interrupted_exchange(self, session):
        self.rollback_calls.append(session.call_id)

    def _mark_live_session(self, session):
        self.live_sessions.add(id(session))

    def _reset_stt_session(self, session):
        session.stt_segment_cancel_generation += 1

    def _release_live_session(self, session):
        self.live_sessions.discard(id(session))

    def _start_session_response_task(self, session, coroutine, **_kwargs):
        assert id(session) in self.live_sessions
        coroutine.close()

    async def _handle_tts_request(self, *_args):
        pass

    async def _handle_llm_request(self, *_args):
        pass

    async def _handle_tool_context(self, _websocket, session, data):
        assert id(session) in self.live_sessions
        session.call_id = data["call_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    {"type": "switch_model", "scope": "session", "llm_config": {"system_prompt": "hello"}},
    {"type": "tool_context", "allowed_tools": []},
    {"type": "tts_request", "text": "hello caller"},
    {"type": "llm_request", "text": "hello"},
])
async def test_full_provider_setup_protects_live_session_before_audio(message):
    ws, session_mod, _ = _load_ws_protocol_modules()
    server = _FakeServer()
    server.ws_auth_token = "test-token"
    protocol = ws.WebSocketProtocol(server)
    session = session_mod.SessionContext()
    # LocalProvider authenticates without a call ID and never sends set_mode.
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "auth", "auth_token": "test-token",
    }))
    assert not server.live_sessions
    await protocol.handle_json_message(None, session, json.dumps({
        **message, "call_id": "full-provider-call",
    }))
    assert server.live_sessions == {id(session)}
    if message["type"] in {"tts_request", "llm_request"}:
        await protocol.handle_json_message(None, session, json.dumps({
            "type": "barge_in", "reason": "stop_session", "call_id": "full-provider-call",
        }))
        assert server.cancel_calls == [{"call_id": "full-provider-call", "reason": "stop_session"}]
        assert not server.live_sessions


@pytest.mark.asyncio
async def test_idle_and_unauthenticated_connections_do_not_reserve_live_session():
    ws, session_mod, _ = _load_ws_protocol_modules()
    server = _FakeServer()
    server.ws_auth_token = "test-token"
    server.model_manager = SimpleNamespace(status=lambda: {"type": "status_response"})
    protocol = ws.WebSocketProtocol(server)
    session = session_mod.SessionContext()
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "tts_request", "call_id": "unauthorized", "text": "hello",
    }))
    assert not server.live_sessions
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "auth", "auth_token": "test-token",
    }))
    await protocol.handle_json_message(None, session, '{"type":"status"}')
    assert not server.live_sessions


@pytest.mark.asyncio
async def test_stop_session_releases_admission_and_next_call_reserves_it():
    ws, session_mod, _ = _load_ws_protocol_modules()
    server = _FakeServer()
    protocol = ws.WebSocketProtocol(server)
    session = session_mod.SessionContext()
    async def start(call_id):
        await protocol.handle_json_message(None, session, json.dumps({
            "type": "switch_model", "scope": "session", "call_id": call_id,
            "llm_config": {"system_prompt": "hello"},
        }))
    await start("first")
    session.stt_audio_owner = "first"
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "barge_in", "call_id": "first", "reason": "stop_session",
    }))
    assert not server.live_sessions
    await start("second")
    assert server.live_sessions == {id(session)}
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "barge_in", "call_id": "first", "reason": "stop_session",
    }))
    assert server.live_sessions == {id(session)}
    assert session.stt_segment_cancel_generation == 1
    assert len(server.cancel_calls) == 1
    await protocol.handle_json_message(None, session, json.dumps({
        "type": "barge_in", "call_id": "second", "reason": "stop_session",
    }))
    assert not server.live_sessions


@pytest.mark.asyncio
async def test_set_mode_applies_scoped_whisper_segmenter_policy():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="seed")

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message=(
            '{"type":"set_mode","mode":"stt","call_id":"call-policy",'
            '"segment_energy_threshold":800,"segment_silence_ms":1200}'
        ),
    )

    assert session.stt_segment_energy_threshold == 800
    assert session.stt_segment_silence_ms == 1200
    assert protocol._server.sent_payloads[-1] == {
        "type": "mode_ready",
        "mode": "stt",
        "call_id": "call-policy",
        "segment_energy_threshold": 800,
        "segment_silence_ms": 1200,
        "output_encoding": "mulaw",
        "output_sample_rate_hz": 8000,
    }


@pytest.mark.asyncio
async def test_set_mode_ignores_invalid_whisper_segmenter_policy(caplog):
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="seed")

    with caplog.at_level("WARNING"):
        await protocol.handle_json_message(
            websocket=None,
            session=session,
            message=(
                '{"type":"set_mode","mode":"stt","call_id":"call-invalid",'
                '"segment_energy_threshold":true,"segment_silence_ms":50}'
            ),
        )

    assert session.stt_segment_energy_threshold is None
    assert session.stt_segment_silence_ms is None
    assert caplog.text.count("Ignoring invalid Local STT session option") == 2


@pytest.mark.asyncio
async def test_set_mode_omission_restores_server_segmenter_defaults():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-policy")
    session.stt_segment_energy_threshold = 800
    session.stt_segment_silence_ms = 1200

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message='{"type":"set_mode","mode":"stt","call_id":"call-defaults"}',
    )

    assert session.stt_segment_energy_threshold is None
    assert session.stt_segment_silence_ms is None
    assert protocol._server.sent_payloads[-1] == {
        "type": "mode_ready",
        "mode": "stt",
        "call_id": "call-defaults",
        "segment_energy_threshold": None,
        "segment_silence_ms": None,
        "output_encoding": "mulaw",
        "output_sample_rate_hz": 8000,
    }


@pytest.mark.asyncio
async def test_set_mode_negotiates_per_session_tts_output():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="seed")

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message=(
            '{"type":"set_mode","mode":"tts","call_id":"call-wideband",'
            '"output_encoding":"linear16","output_sample_rate_hz":16000}'
        ),
    )

    assert session.tts_output_encoding == "linear16"
    assert session.tts_output_sample_rate_hz == 16000
    assert protocol._server.sent_payloads[-1]["output_encoding"] == "linear16"
    assert protocol._server.sent_payloads[-1]["output_sample_rate_hz"] == 16000


@pytest.mark.asyncio
async def test_ws_protocol_handles_barge_in_and_returns_ack():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext()

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message='{"type":"barge_in","call_id":"call-123","request_id":"barge-1"}',
    )

    assert protocol._server.clear_calls == [{"call_id": "call-123", "reason": "engine_barge_in"}]
    assert protocol._server.sent_payloads[-1] == {
        "type": "barge_in_ack",
        "status": "ok",
        "call_id": "call-123",
        "request_id": "barge-1",
    }


@pytest.mark.asyncio
async def test_ws_protocol_normalizes_hyphenated_barge_type():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext()

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message='{"type":"  barge-in\\u0000  ","call_id":"call-xyz","request_id":"barge-2"}',
    )

    assert protocol._server.clear_calls == [{"call_id": "call-xyz", "reason": "engine_barge_in"}]
    assert protocol._server.sent_payloads[-1]["type"] == "barge_in_ack"
    assert protocol._server.sent_payloads[-1]["request_id"] == "barge-2"


@pytest.mark.asyncio
async def test_ws_protocol_uses_stop_session_cancellation_reason():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-stop")

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message=(
            '{"type":"barge_in","call_id":"call-stop",'
            '"request_id":"stop-1","reason":"stop_session"}'
        ),
    )

    assert protocol._server.cancel_calls == [
        {"call_id": "call-stop", "reason": "stop_session"}
    ]
    assert protocol._server.clear_calls == [
        {"call_id": "call-stop", "reason": "engine_stop_session"}
    ]
    assert protocol._server.sent_payloads[-1]["type"] == "barge_in_ack"


@pytest.mark.asyncio
async def test_ws_protocol_rolls_back_interrupted_exchange_when_requested():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-rollback")

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message=(
            '{"type":"barge_in","call_id":"call-rollback",'
            '"request_id":"barge-rollback","rollback_assistant":true}'
        ),
    )

    assert protocol._server.rollback_calls == ["call-rollback"]


@pytest.mark.asyncio
async def test_stop_session_never_rolls_back_conversation_history():
    ws_protocol_mod, session_mod, _constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-stop")

    await protocol.handle_json_message(
        websocket=None,
        session=session,
        message=(
            '{"type":"barge_in","call_id":"call-stop",'
            '"reason":"stop_session","rollback_assistant":true}'
        ),
    )

    assert protocol._server.rollback_calls == []


# MED-R5: protocol-version handshake


@pytest.mark.asyncio
async def test_matching_protocol_version_does_not_warn(caplog):
    ws_protocol_mod, session_mod, constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-ok")

    with caplog.at_level("WARNING"):
        await protocol.handle_json_message(
            websocket=None,
            session=session,
            message=(
                '{"type":"barge_in","call_id":"call-ok",'
                f'"protocol_version":{constants_mod.PROTOCOL_VERSION}}}'
            ),
        )

    assert "PROTOCOL MISMATCH" not in caplog.text
    assert session.protocol_version_warned is False
    # Message still processed normally.
    assert protocol._server.sent_payloads[-1]["type"] == "barge_in_ack"


@pytest.mark.asyncio
async def test_mismatched_protocol_version_warns_once_but_still_processes(caplog):
    ws_protocol_mod, session_mod, constants_mod = _load_ws_protocol_modules()
    protocol = ws_protocol_mod.WebSocketProtocol(_FakeServer())
    session = session_mod.SessionContext(call_id="call-skew")
    bad_version = constants_mod.PROTOCOL_VERSION + 99

    with caplog.at_level("WARNING"):
        await protocol.handle_json_message(
            websocket=None,
            session=session,
            message=(
                '{"type":"barge_in","call_id":"call-skew",'
                f'"protocol_version":{bad_version}}}'
            ),
        )
        # Second mismatched message must not warn again.
        await protocol.handle_json_message(
            websocket=None,
            session=session,
            message=(
                '{"type":"barge_in","call_id":"call-skew",'
                f'"protocol_version":{bad_version}}}'
            ),
        )

    assert caplog.text.count("PROTOCOL MISMATCH") == 1
    assert session.protocol_version_warned is True
    # Mismatch is best-effort: the message is still handled (call not dropped).
    assert protocol._server.sent_payloads[-1]["type"] == "barge_in_ack"


def test_protocol_version_is_single_source_of_truth():
    """Server-emitted protocol_version literals must come from constants.PROTOCOL_VERSION."""
    _ws, _session, constants_mod = _load_ws_protocol_modules()
    server_src = (
        Path(__file__).resolve().parents[1] / "local_ai_server" / "server.py"
    ).read_text()
    # No bare numeric protocol_version literals should remain in server.py.
    assert '"protocol_version": 2' not in server_src
    assert "protocol_version" in server_src
    assert server_src.count('"protocol_version": PROTOCOL_VERSION') >= 2
    assert isinstance(constants_mod.PROTOCOL_VERSION, int)


@pytest.mark.asyncio
async def test_old_barge_and_tool_result_cannot_claim_replacement_session():
    ws, session_mod, _ = _load_ws_protocol_modules()
    server = _FakeServer()
    protocol = ws.WebSocketProtocol(server)
    session = session_mod.SessionContext(call_id="first")

    async def send(kind, call_id, **kwargs):
        await protocol.handle_json_message(None, session, json.dumps({
            "type": kind, "call_id": call_id, **kwargs,
        }))

    await send("barge_in", "first", reason="stop_session")
    await send("tool_result", "first", result={})
    assert not server.live_sessions
    await send("set_mode", "second", mode="full")
    await send("barge_in", "first", rollback_assistant=True)
    await send("tool_result", "first", result={})
    assert session.call_id == "second"
    assert session.stt_barge_generation == 0
    assert not server.rollback_calls
    assert len(server.cancel_calls) == 1
    await send("barge_in", "second")
    assert session.stt_barge_generation == 1
    assert len(server.cancel_calls) == 2
