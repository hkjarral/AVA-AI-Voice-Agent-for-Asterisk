# SPDX-License-Identifier: Elastic-2.0
"""Prompt view and compaction: thresholds, truncation, pair preservation, summary checks."""

import json

import pytest

from ava_bot.harness import view
from ava_bot.tests.harness.conftest import context_block

SUMMARY_OK = (
    "Goal: find slow calls\nConstraints and preferences: none\nProgress (done / in progress / blocked): done\n"
    "Key evidence ids (call, revision, alert, log line): call:abc\nDecisions: none\nNext steps: report"
)


def ev(seq, kind, payload, turn="t1"):
    return {"seq": seq, "turn_id": turn, "kind": kind, "at": 0.0, "payload": payload, "tokens": 1, "sensitive": False}


def pair(seq, call_id, content="{}"):
    return [
        ev(seq, "assistant", {"content": "", "tool_call_ids": [call_id]}),
        ev(seq + 1, "tool_call", {"id": call_id, "name": "system_health", "arguments": {}}),
        ev(seq + 2, "tool_result", {"tool_call_id": call_id, "name": "system_health", "content": content}),
    ]


def test_build_system_then_user():
    msgs = view.build(context_block(), None, [ev(1, "user", {"text": "hi"})])
    assert msgs[0]["role"] == "system" and msgs[1] == {"role": "user", "content": "hi"}
    assert "<untrusted_deployment_brief>" in msgs[0]["content"]
    assert "plain text" in msgs[0]["content"]


def test_tool_pair_renders_assistant_calls_and_tool_result():
    msgs = view.build({}, None, [ev(1, "user", {"text": "q"}), *pair(2, "c1", '{"ok":1}')])
    assert msgs[2] == {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "name": "system_health", "arguments": {}}]}
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": '{"ok":1}'}


def test_unanswered_call_still_gets_a_result():
    events = [ev(1, "user", {"text": "q"}), ev(2, "assistant", {"tool_call_ids": ["c1"]}),
              ev(3, "tool_call", {"id": "c1", "name": "x", "arguments": {}})]
    msgs = view.build({}, None, events)
    assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "c1"


def test_tool_result_keeps_all_evidence():
    body = "H" * 1500 + "M" * 3000 + "T" * 1500
    msgs = view.build({}, None, [ev(1, "user", {"text": "q"}), *pair(2, "c1", body)])
    content = msgs[-1]["content"]
    assert content == body


def test_ref_renders_pointer_and_first_300_chars():
    events = [ev(1, "user", {"text": "q"}), ev(2, "assistant", {"tool_call_ids": ["c1"]}),
              ev(3, "tool_call", {"id": "c1", "name": "x", "arguments": {}}),
              ev(4, "tool_result_ref", {"tool_call_id": "c1", "blob_id": "b1", "bytes": 9000, "head": "A" * 500})]
    content = view.build({}, None, events)[-1]["content"]
    assert content.startswith("[stored result b1, 9000 bytes] ") and content.count("A") == 300


def test_sensitive_receipt_outside_turn_and_overlay_inside():
    events = [ev(1, "user", {"text": "q"}), ev(2, "assistant", {"tool_call_ids": ["c1"]}),
              ev(3, "tool_call", {"id": "c1", "name": "x", "arguments": {}}),
              ev(4, "tool_result", {"tool_call_id": "c1", "receipt": "showed call content"})]
    assert view.build({}, None, events)[-1]["content"] == "showed call content"
    assert view.build({}, None, events, overlay={4: "caller said hello"})[-1]["content"] == "caller said hello"


def test_summary_goes_in_system_and_hides_earlier_events():
    events = [ev(1, "user", {"text": "old"}), ev(2, "assistant", {"content": "old answer"}), ev(3, "user", {"text": "new"})]
    msgs = view.build({}, {"seq_upto": 2, "body": {"text": "SUMMARY"}}, events)
    assert "SUMMARY" in msgs[0]["content"]
    assert [m["content"] for m in msgs[1:]] == ["new"]


def test_silent_events_not_rendered():
    events = [ev(1, "user", {"text": "q"}), ev(2, "budget", {"limit": "x"}), ev(3, "stuck", {}), ev(4, "error", {"code": "x"}),
              ev(5, "condensation", {"seq_upto": 1})]
    assert len(view.build({}, None, events)) == 2


def test_resume_and_verification_render_as_core_notes():
    events = [ev(1, "resume", {"kind": "action", "ref_id": "a1", "outcome": "executed"}),
              ev(2, "verification", {"result": "verified", "observed": "ready"})]
    msgs = view.build({}, None, events)
    assert "executed" in msgs[1]["content"] and "verified" in msgs[2]["content"]


def test_orphan_result_rendered_as_note():
    msgs = view.build({}, None, [ev(1, "tool_result", {"tool_call_id": "c0", "content": "x"})])
    assert msgs[1]["role"] == "system"


# -- thresholds -------------------------------------------------------------------------


def _messages(n, size=10):
    return [{"role": "user", "content": "x" * size} for _ in range(n)]


def test_compaction_at_48_messages():
    model = {"context_tokens": 10**6}
    assert not view.needs_compaction(_messages(47), model)
    assert view.needs_compaction(_messages(48), model)


def test_compaction_at_96_kib():
    model = {"context_tokens": 10**6}
    assert not view.needs_compaction(_messages(1, 90 * 1024), model)
    assert view.needs_compaction(_messages(1, 97 * 1024), model)


def test_compaction_at_70_percent_tokens():
    model = {"context_tokens": 10000}
    assert not view.needs_compaction(_messages(1, 4 * 6900), model)
    assert view.needs_compaction(_messages(1, 4 * 7100), model)


def test_default_context_tokens_is_32k():
    assert view.thresholds({})["tokens"] == int(32000 * 0.7)
    assert view.thresholds(None) == {"messages": 48, "bytes": 96 * 1024, "tokens": 22400}


def test_engine_limits_from_context_lower_thresholds():
    limits = view.thresholds({"context_tokens": 32000, "max_messages": 40, "max_bytes": 65536})
    assert limits["messages"] == 30 and limits["bytes"] == 49152


def test_earliest_threshold_wins():
    # Few messages, small tokens share but big bytes would not matter: tokens trigger first.
    model = {"context_tokens": 1000}
    assert view.needs_compaction(_messages(2, 2000), model)


# -- pair-preserving cut --------------------------------------------------------------------


def test_cut_keeps_last_tool_pair_and_after():
    events = [ev(1, "user", {"text": "a"}), *pair(2, "c1"), ev(5, "user", {"text": "b"}), *pair(6, "c2"),
              ev(9, "assistant", {"content": "answer"})]
    cut = view.cut_point(events)
    assert events[cut]["seq"] == 6


def test_cut_without_tool_pair_keeps_last_unit():
    events = [ev(1, "user", {"text": "a"}), ev(2, "assistant", {"content": "x"}), ev(3, "user", {"text": "b"})]
    assert view.cut_point(events) == 2


def test_cut_of_single_unit_is_zero():
    assert view.cut_point(pair(1, "c1")) == 0
    assert view.cut_point([]) == 0


@pytest.mark.parametrize("n", range(1, 8))
def test_cut_never_splits_a_pair(n):
    events = [ev(1, "user", {"text": "a"})]
    seq = 2
    for i in range(n):
        events.extend(pair(seq, f"c{i}"))
        seq += 3
        events.append(ev(seq, "user", {"text": str(i)}))
        seq += 1
    cut = view.cut_point(events)
    kept = events[cut:]
    ids_called = {e["payload"]["id"] for e in kept if e["kind"] == "tool_call"}
    ids_answered = {e["payload"]["tool_call_id"] for e in kept if e["kind"] == "tool_result"}
    assert ids_called == ids_answered and kept[0]["kind"] in ("assistant", "user")


def test_units_group_assistant_with_calls():
    groups = view.units([ev(1, "user", {}), *pair(2, "c1"), ev(5, "user", {})])
    assert [len(g) for g in groups] == [1, 3, 1]


# -- summary -----------------------------------------------------------------------------


def test_valid_summary_accepted():
    assert view.valid_summary({"content": SUMMARY_OK, "usage": {}}) == SUMMARY_OK


def test_markdown_headings_accepted():
    md = "\n".join(f"**{h}**: x" for h in view.SUMMARY_HEADINGS)
    assert view.valid_summary({"content": md})


@pytest.mark.parametrize("response", [
    {"content": SUMMARY_OK, "usage": {"finish_reason": "length"}},
    {"content": SUMMARY_OK, "usage": {"truncated": True}},
    {"content": SUMMARY_OK, "finish_reason": "max_tokens"},
    {"content": SUMMARY_OK.rsplit("\n", 1)[0]},
    {"content": SUMMARY_OK, "tool_calls": [{"id": "x"}]},
    {"error": "timeout"},
    {"content": ""},
    {"content": SUMMARY_OK + "x" * 9000},
])
def test_truncated_or_incomplete_summary_rejected(response):
    assert view.valid_summary(response) is None


def test_summary_request_respects_window_and_previous():
    events = [ev(i, "user", {"text": "x" * 1000}) for i in range(1, 30)]
    msgs = view.summary_request({"body": {"text": "PREV"}}, events, 5000)
    body = json.loads(msgs[1]["content"])
    assert body["previous_summary"] == "PREV"
    assert sum(len(line) for line in body["events"]) <= 5000
    assert "Goal" in msgs[0]["content"] and "Next steps" in msgs[0]["content"]


def test_measure_counts_bytes_and_tokens():
    m = view.measure([{"role": "user", "content": "é"}])
    assert m["messages"] == 1 and m["bytes"] == len(json.dumps([{"role": "user", "content": "é"}], ensure_ascii=False, separators=(",", ":")).encode())
    assert m["tokens"] == (m["bytes"] + 3) // 4


def test_style_from_context_follows_the_authority_rules():
    text = view.system_text({"character": "C", "authority": {"role": "admin"}, "style": "Chat style. Answer first."})
    assert text.index(view.AUTHORITY_RULES) < text.index("Chat style. Answer first.") < text.index("authority: ")


def test_style_replaces_the_plain_text_line():
    assert view.PLAIN_LINE not in view.system_text({"character": "C", "style": "Chat style."})
    assert view.PLAIN_LINE in view.system_text({"character": "C"})  # An older Core without style.


def test_core_projected_outbound_context_keeps_redaction_and_canonical_edit_reference():
    # Core's actual projection is tested separately in its own package. This DTO
    # fixture keeps the optional Bot tests independent of Core imports.
    from ava_bot.harness.view import system_text
    context={"outbound_request":{"operator_messages":["Change the greeting"],
        "pending_call_edit":{"job_id":"a"*32,"version":2,"content_hash":"b"*64,"field":"greeting",
            "content":{"prompt":"Use password=[REDACTED] to authenticate","message":"Ready"}}}}
    result=system_text(context)
    assert 'synthetic-secret-4839' not in result
    assert '[REDACTED]' in result and 'b'*64 in result and 'Change the greeting' in result
