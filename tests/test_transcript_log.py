"""Live transcript log: ordering, corrections, caps and the history helper."""
from src.core.models import CallSession
from src.core.transcript_log import TranscriptLog, append_history


def test_ids_and_seq_are_call_local_and_monotonic():
    log = TranscriptLog()
    assert log.append("caller", "Hello, is the shop open today?") == 1
    assert log.append("ava", "Yes, until six this evening.") == 2
    data = log.slice()
    assert [(m["id"], m["seq"], m["rev"], m["role"]) for m in data["messages"]] == [
        (1, 1, 0, "caller"), (2, 2, 0, "ava")]
    assert data["reset"] is False and data["truncated"] is False and data["last_seq"] == 2
    assert TranscriptLog().append("caller", "Another call starts at one") == 1


def test_blank_and_unknown_roles_are_not_recorded():
    log = TranscriptLog()
    assert log.append("caller", "   ") is None
    assert log.append("tool", "lookup result") is None
    assert log.append("ava", None) is None
    assert log.slice()["messages"] == [] and log.last_seq == 0


def test_correction_keeps_id_bumps_rev_and_issues_new_seq():
    log = TranscriptLog()
    log.append("caller", "I need a table for four")
    log.append("ava", "Sure, for what time?")
    assert log.correct(1, "I need a table for five")
    delta = log.slice(after=2)
    assert delta["reset"] is False
    assert [(m["id"], m["seq"], m["rev"], m["corrected"], m["text"]) for m in delta["messages"]] == [
        (1, 3, 1, True, "I need a table for five")]
    assert [m["id"] for m in log.slice()["messages"]] == [2, 1]
    assert not log.correct(99, "missing")


def test_interruption_marks_last_ava_entry_without_rewriting_text():
    log = TranscriptLog()
    log.append("ava", "Our opening hours are")
    log.append("caller", "Sorry, one moment")
    assert log.mark_last_interrupted()
    entry = log.slice(after=2)["messages"][0]
    assert (entry["id"], entry["rev"], entry["seq"], entry["interrupted"], entry["corrected"]) == (1, 1, 3, True, False)
    assert entry["text"] == "Our opening hours are"
    assert not log.mark_last_interrupted()


def test_message_cap_drops_oldest_and_flags_truncation():
    log = TranscriptLog(max_messages=3)
    for number in range(5):
        log.append("caller", f"utterance {number}")
    data = log.slice()
    assert [m["seq"] for m in data["messages"]] == [3, 4, 5]
    assert data["truncated"] is True and data["reset"] is True
    # A reader behind the retained window is reset to the backfill.
    behind = log.slice(after=1)
    assert behind["reset"] is True and [m["seq"] for m in behind["messages"]] == [3, 4, 5]
    assert log.slice(after=4)["messages"][0]["seq"] == 5


def test_byte_cap_drops_oldest_but_keeps_newest():
    log = TranscriptLog(max_bytes=10)
    log.append("caller", "12345")
    log.append("ava", "67890")
    log.append("caller", "abc")
    assert [m["text"] for m in log.slice()["messages"]] == ["67890", "abc"]
    log.append("ava", "x" * 50)
    assert [m["text"] for m in log.slice()["messages"]] == ["x" * 50]
    assert log.truncated


def test_backfill_is_bounded_and_delta_is_exact():
    log = TranscriptLog()
    for number in range(250):
        log.append("caller" if number % 2 else "ava", f"line {number}")
    backfill = log.slice()
    assert len(backfill["messages"]) == 200 and backfill["reset"] is True
    assert backfill["messages"][0]["seq"] == 51
    assert [m["seq"] for m in log.slice(after=248)["messages"]] == [249, 250]
    assert log.slice(after=250)["messages"] == []
    assert log.slice(after=999)["reset"] is True


def test_slice_returns_copies():
    log = TranscriptLog()
    log.append("caller", "original")
    log.slice()["messages"][0]["text"] = "tampered"
    assert log.slice()["messages"][0]["text"] == "original"


def test_append_history_writes_both_lists_for_each_role_and_skips_tool_and_system():
    session = CallSession(call_id="fixture", caller_channel_id="fixture")
    append_history(session, "user", "What time do you close?")
    append_history(session, "assistant", "We close at six.", event="fixture_event")
    append_history(session, "tool", "lookup result")
    append_history(session, "system", "instructions")
    append_history(session, "assistant", "")
    assert [m["role"] for m in session.conversation_history] == ["user", "assistant", "tool", "system", "assistant"]
    assert session.conversation_history[1]["event"] == "fixture_event"
    assert all("timestamp" in m for m in session.conversation_history)
    messages = session.transcript.slice()["messages"]
    assert [(m["role"], m["text"]) for m in messages] == [("caller", "What time do you close?"), ("ava", "We close at six.")]
    assert messages[0]["at"] == session.conversation_history[0]["timestamp"]


def test_append_history_can_target_a_working_copy():
    session = CallSession(call_id="fixture", caller_channel_id="fixture")
    working = list(session.conversation_history)
    append_history(session, "user", "Book me in for Tuesday", history=working)
    assert session.conversation_history == [] and working[0]["content"] == "Book me in for Tuesday"
    assert session.transcript.slice()["messages"][0]["text"] == "Book me in for Tuesday"


def test_append_history_recreates_missing_history_and_ignores_non_text():
    session = CallSession(call_id="fixture", caller_channel_id="fixture")
    session.conversation_history = None
    append_history(session, "assistant", [{"type": "text", "text": "structured"}])
    assert len(session.conversation_history) == 1
    assert session.transcript.slice()["messages"] == []
