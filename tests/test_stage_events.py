import json

import pytest

from src.core.models import CallSession
from src.core.stage_events import StageRecorder


@pytest.fixture
def recorder():
    times = iter(10 + n / 4 for n in range(512))
    return StageRecorder(clock=lambda: next(times))


def test_first_write_uses_one_relative_clock(recorder):
    assert recorder.mark("user_transcript_first_final", source="provider", detail="final")
    assert not recorder.mark("user_transcript_first_final", source="engine")
    assert recorder.to_dict()["events"]["user_transcript_first_final"] == {
        "at_ms": 250, "source": "provider", "detail": "final"
    }
    assert recorder.mark("model_output_first", source="provider")
    assert recorder.to_dict()["events"]["model_output_first"]["at_ms"] == 500


def test_audio_flags_and_session_isolation():
    first = CallSession("one", "one").stage_events
    second = CallSession("two", "two").stage_events
    assert not first.seen_caller_frame and not first.seen_reply_audio
    first.mark("caller_frame_first_received", source="engine")
    first.mark("reply_audio_first_sent", source="engine")
    assert first.seen_caller_frame and first.seen_reply_audio
    assert not second.seen_caller_frame and not second.seen_reply_audio
    assert json.loads(json.dumps(second.to_dict())) == {
        "v": 1, "events": {}, "tools": [], "transfer": None, "hangup": None,
    }


def test_event_vocabulary(recorder):
    with pytest.raises(ValueError):
        recorder.mark("caller_might_have_heard", source="engine")
    with pytest.raises(ValueError):
        recorder.mark("session_registered", source="device")


def test_tools_keep_first_observations_including_orphan_and_bound(recorder):
    recorder.tool_finished("orphan", "failed")
    recorder.tool_started("a", "lookup")
    recorder.tool_started("a", "wrong")
    recorder.tool_finished("a", "ok")
    recorder.tool_finished("a", "failed")
    for i in range(200):
        recorder.tool_started(str(i), "lookup")
    recorder.tool_finished("0", "ok")
    rows = recorder.to_dict()["tools"]
    assert len(rows) == 100
    assert rows[0] == {"invocation_id": "orphan", "name": None, "source": "engine",
                       "start_ms": None, "end_ms": 250, "status": "failed"}
    assert rows[1] == {"invocation_id": "a", "name": "lookup", "source": "engine",
                       "start_ms": 500, "end_ms": 750, "status": "ok"}
    assert rows[2]["status"] == "ok"


def test_transfer_and_hangup_preserve_first_evidence(recorder):
    recorder.transfer("blind", "requested", evidence="transfer tool")
    recorder.transfer("blind", "requested", evidence="duplicate")
    recorder.transfer("blind", "pbx_accepted", evidence="continueInDialplan succeeded")
    recorder.hangup(side="agent", cause=None, source="engine")
    recorder.hangup(side="caller", cause="16", source="asterisk")
    data = json.loads(json.dumps(recorder.to_dict()))
    assert data["transfer"]["state"] == "pbx_accepted"
    assert [(s["state"], s["at_ms"], s["source"]) for s in data["transfer"]["observations"]] == [
        ("requested", 250, "engine"), ("pbx_accepted", 500, "asterisk"),
    ]
    assert data["hangup"] == {"side": "agent", "cause": "16", "source": "engine", "at_ms": 750,
                              "cause_source": "asterisk", "cause_at_ms": 1000}
