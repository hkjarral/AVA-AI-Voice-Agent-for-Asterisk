import pytest
from unittest.mock import AsyncMock

from src.core.models import CallSession
from src.tools.telephony.deferred_transfer import DEFERRED_TRANSFER_RESULT_KEY
from src.tools.telephony.attended_transfer import AttendedTransferTool


class _FakeAriClient:
    def __init__(self, *, originate_response=None, engine=None):
        self.calls = []
        self._originate_response = originate_response
        self.engine = engine

    async def send_command(self, *, method: str, resource: str, data=None, params=None):
        self.calls.append(
            {
                "method": method,
                "resource": resource,
                "data": data,
                "params": params,
            }
        )
        if method == "POST" and resource == "channels":
            return self._originate_response
        return {"ok": True}


class _FakeSessionStore:
    def __init__(self):
        self.sessions = {}

    async def upsert_call(self, session: CallSession) -> None:
        self.sessions[session.call_id] = session

    async def get_by_call_id(self, call_id):
        return self.sessions.get(call_id)


class _FakeContext:
    def __init__(self, *, config: dict, caller_channel_id: str, ari_client: _FakeAriClient, session: CallSession):
        self._config = config
        self.call_id = session.call_id
        self.caller_channel_id = caller_channel_id
        self.ari_client = ari_client
        self.session_store = _FakeSessionStore()
        self._session = session

    def get_config_value(self, key: str, default=None):
        cur = self._config
        for part in (key or "").split("."):
            if not part:
                continue
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur

    async def get_session(self) -> CallSession:
        return self._session


class _FakeEngine:
    def __init__(self):
        self.tasks = []

    def _fire_and_forget_for_call(self, call_id, coro, *, name=None):
        self.tasks.append((call_id, name, coro))
        coro.close()
        return None


def test_destination_key_resolution_prefers_exact_and_target_matches():
    tool = AttendedTransferTool()
    destinations = {
        "support_agent": {"type": "extension", "target": "6000", "description": "Support agent", "attended_allowed": True},
        "sales_agent": {"type": "extension", "target": "6001", "description": "Sales agent", "attended_allowed": True},
        "support_team": {"type": "ringgroup", "target": "601", "description": "Support team", "attended_allowed": True},
    }
    allowed = tool._allowed_attended_destinations(destinations)

    assert tool._resolve_destination_key("support_agent", destinations, allowed) == "support_agent"
    assert tool._resolve_destination_key("SUPPORT_AGENT", destinations, allowed) == "support_agent"
    assert tool._resolve_destination_key("6000", destinations, allowed) == "support_agent"
    assert tool._resolve_destination_key("support", destinations, allowed) == "support_agent"


def test_resolve_dial_endpoint_honors_dial_string_then_internal_mapping_then_technology():
    tool = AttendedTransferTool()

    # 1) Destination dial_string wins.
    context = _FakeContext(
        config={"tools": {"extensions": {"internal": {"6000": {"dial_string": "PJSIP/override-6000"}}}}},
        caller_channel_id="caller-1",
        ari_client=_FakeAriClient(),
        session=CallSession(call_id="caller-1", caller_channel_id="caller-1"),
    )
    dial = tool._resolve_dial_endpoint(
        "6000",
        {"type": "extension", "target": "6000", "dial_string": "SIP/6000"},
        {"technology": "PJSIP"},
        context,
    )
    assert dial == "SIP/6000"

    # 2) Internal extension mapping used when destination has no dial_string.
    dial = tool._resolve_dial_endpoint(
        "6000",
        {"type": "extension", "target": "6000"},
        {"technology": "SIP"},
        context,
    )
    assert dial == "PJSIP/override-6000"

    # 3) Technology falls back to PJSIP when nothing else is configured.
    context2 = _FakeContext(
        config={},
        caller_channel_id="caller-2",
        ari_client=_FakeAriClient(),
        session=CallSession(call_id="caller-2", caller_channel_id="caller-2"),
    )
    dial = tool._resolve_dial_endpoint(
        "6000",
        {"type": "extension", "target": "6000"},
        {},
        context2,
    )
    assert dial == "PJSIP/6000"


@pytest.mark.asyncio
async def test_execute_deferred_attended_transfer_arms_pending_action_without_originate():
    tool = AttendedTransferTool()
    call_id = "1760000000.0003"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    ari = _FakeAriClient(originate_response={"id": "agent-chan-3"})
    context = _FakeContext(
        config={
            "asterisk": {"app_name": "asterisk-ai-voice-agent"},
            "tools": {
                "attended_transfer": {"enabled": True, "moh_class": "default", "dial_timeout_seconds": 30},
                "transfer": {
                    "defer_until_playback_complete": True,
                    "technology": "SIP",
                    "destinations": {
                        "support_agent": {
                            "type": "extension",
                            "target": "6000",
                            "description": "Support agent",
                            "attended_allowed": True,
                        }
                    },
                },
            },
        },
        caller_channel_id=call_id,
        ari_client=ari,
        session=session,
    )

    result = await tool.execute({"destination": "support_agent"}, context)

    assert result["status"] == "success"
    assert result["defer_until_playback_complete"] is True
    assert result[DEFERRED_TRANSFER_RESULT_KEY]["commit_tool"] == "attended_transfer"
    assert session.pending_deferred_transfer["target"] == "6000"
    assert session.current_action is None
    assert ari.calls == []


@pytest.mark.asyncio
async def test_execute_deferred_attended_transfer_rejects_lost_admission(monkeypatch):
    tool = AttendedTransferTool()
    session = CallSession(call_id="lost-admission", caller_channel_id="lost-admission")
    ari = _FakeAriClient()
    context = _FakeContext(
        config={
            "tools": {
                "attended_transfer": {"enabled": True},
                "transfer": {
                    "defer_until_playback_complete": True,
                    "destinations": {
                        "support_agent": {
                            "type": "extension",
                            "target": "6000",
                            "description": "Support agent",
                            "attended_allowed": True,
                        }
                    },
                },
            }
        },
        caller_channel_id=session.caller_channel_id,
        ari_client=ari,
        session=session,
    )
    store = AsyncMock(return_value=("conflict", {"id": "existing-owner"}))
    monkeypatch.setattr(
        "src.tools.telephony.attended_transfer.store_pending_deferred_transfer",
        store,
    )

    result = await tool.execute({"destination": "support_agent"}, context)

    assert result == {"status": "failed", "message": "A transfer is already in progress."}
    store.assert_awaited_once()
    assert ari.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("invocation_id", [None, "provider-immediate-invocation"])
async def test_execute_success_sets_action_and_originates_agent_leg(invocation_id):
    tool = AttendedTransferTool()
    call_id = "1760000000.0000"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    ari = _FakeAriClient(originate_response={"id": "agent-chan-1"})
    context = _FakeContext(
        config={
            "asterisk": {"app_name": "asterisk-ai-voice-agent"},
            "tools": {
                "ai_identity": {"name": "Ava", "number": "6789"},
                "attended_transfer": {"enabled": True, "moh_class": "default", "dial_timeout_seconds": 30},
                "transfer": {
                    "defer_until_playback_complete": False,
                    "technology": "SIP",
                    "destinations": {
                        "support_agent": {
                            "type": "extension",
                            "target": "6000",
                            "description": "Support agent",
                            "attended_allowed": True,
                        }
                    },
                },
            },
        },
        caller_channel_id=call_id,
        ari_client=ari,
        session=session,
    )

    context.tool_call_id = invocation_id
    original_send = ari.send_command

    async def assert_origin_before_originate(**kwargs):
        if kwargs["method"] == "POST" and kwargs["resource"] == "channels":
            origin = session.current_action.get("_tool_history_origin")
            assert origin == ({"tool_call_id": invocation_id} if invocation_id else None)
        return await original_send(**kwargs)

    ari.send_command = assert_origin_before_originate
    result = await tool.execute({"destination": "support_agent"}, context)
    assert result["status"] == "success"
    assert result["type"] == "attended_transfer"
    assert "_tool_history_origin" not in result

    # MOH start + originate were requested.
    assert any(c["method"] == "POST" and c["resource"].endswith(f"channels/{call_id}/moh") for c in ari.calls)
    assert any(c["method"] == "POST" and c["resource"] == "channels" for c in ari.calls)

    # Session action and capture gating are set.
    assert session.current_action and session.current_action.get("type") == "attended_transfer"
    assert session.audio_capture_enabled is False

    if invocation_id:
        from types import SimpleNamespace
        from src.engine import Engine
        from src.tools.execution_history import record_in_call_tool_result
        await record_in_call_tool_result(
            session_store=context.session_store, call_id=call_id,
            tool_call_id=invocation_id, tool_name="attended_transfer",
            parameters={}, result=result)
        await Engine._record_attended_transfer_outcome(
            SimpleNamespace(session_store=context.session_store), session,
            session.current_action, reason="no-answer")
        assert [entry["tool_call_id"] for entry in session.tool_calls] == [invocation_id, invocation_id]
        assert [entry["action"] for entry in session.tool_calls] == [
            "attended_transfer_initiated", "attended_transfer_failed"]


@pytest.mark.asyncio
async def test_execute_originate_failure_stops_moh_and_clears_action():
    tool = AttendedTransferTool()
    call_id = "1760000000.0001"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    ari = _FakeAriClient(originate_response=None)
    context = _FakeContext(
        config={
            "asterisk": {"app_name": "asterisk-ai-voice-agent"},
            "tools": {
                "attended_transfer": {"enabled": True, "moh_class": "default", "dial_timeout_seconds": 1},
                "transfer": {
                    "defer_until_playback_complete": False,
                    "technology": "SIP",
                    "destinations": {
                        "support_agent": {
                            "type": "extension",
                            "target": "6000",
                            "description": "Support agent",
                            "attended_allowed": True,
                        }
                    },
                },
            },
        },
        caller_channel_id=call_id,
        ari_client=ari,
        session=session,
    )

    result = await tool.execute({"destination": "support_agent"}, context)
    assert result["status"] == "failed"
    assert "Unable to place the transfer call" in result["message"]

    # Cleanup issued a MOH stop.
    assert any(c["method"] == "DELETE" and c["resource"].endswith(f"channels/{call_id}/moh") for c in ari.calls)
    assert session.current_action is None


@pytest.mark.asyncio
async def test_execute_caller_recording_mode_stages_transfer_before_originate():
    tool = AttendedTransferTool()
    call_id = "1760000000.0002"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    engine = _FakeEngine()
    ari = _FakeAriClient(originate_response={"id": "agent-chan-2"}, engine=engine)
    context = _FakeContext(
        config={
            "asterisk": {"app_name": "asterisk-ai-voice-agent"},
            "tools": {
                "attended_transfer": {
                    "enabled": True,
                    "screening_mode": "caller_recording",
                    "caller_screening_prompt": "Please say your name and reason.",
                    "caller_screening_max_seconds": 6,
                    "caller_screening_silence_ms": 1200,
                },
                "transfer": {
                    "defer_until_playback_complete": False,
                    "technology": "SIP",
                    "destinations": {
                        "support_agent": {
                            "type": "extension",
                            "target": "6000",
                            "description": "Support agent",
                            "attended_allowed": True,
                        }
                    },
                },
            },
        },
        caller_channel_id=call_id,
        ari_client=ari,
        session=session,
    )

    result = await tool.execute({"destination": "support_agent"}, context)

    assert result["status"] == "success"
    assert result["message"] == "Please say your name and reason."
    assert session.current_action is not None
    assert session.current_action.get("screening_mode") == "caller_recording"
    assert session.current_action.get("screening_status") == "pending"
    assert not any(c["resource"].endswith(f"channels/{call_id}/moh") for c in ari.calls)
    assert not any(c["resource"] == "channels" and c["method"] == "POST" for c in ari.calls)
    assert engine.tasks
