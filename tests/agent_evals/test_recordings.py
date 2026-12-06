import json

import pytest

from tests.agent_evals.recordings import RecordingError, Recordings, normalise, parse


def test_normalise_drops_empty_values_and_collapses_whitespace():
    assert normalise({"b": None, "a": "  two   words ", "c": [], "d": {}, "e": "", "f": [{"x": None, "y": 1}]}) == \
        {"a": "two words", "f": [{"y": 1}]}


def test_match_ignores_key_order_and_nulls():
    rec = parse({"tool": "query_calls", "args": {"period": "all", "group_by": "outcome"}, "response": {"result": {}}})
    assert rec.matches("query_calls", {"group_by": "outcome", "period": "all", "agent": None})
    assert not rec.matches("query_calls", {"period": "today", "group_by": "outcome"})
    assert not rec.matches("search_logs", {"period": "all", "group_by": "outcome"})


def test_wildcard_and_subset():
    star = parse({"tool": "system_health", "args": "*", "response": {"result": {}}})
    assert star.matches("system_health", {"anything": 1})
    sub = parse({"tool": "search_logs", "args": {"q": "401"}, "match": "subset", "response": {"result": {}}})
    assert sub.matches("search_logs", {"q": "401", "limit": 50}) and not sub.matches("search_logs", {"q": "500"})


def test_after_recordings_apply_only_once_the_action_ran_and_win():
    recs = Recordings([parse({"tool": "system_health", "args": "*", "response": {"result": {"state": "down"}}}),
                       parse({"tool": "system_health", "args": "*", "after": "service.restart",
                              "response": {"result": {"state": "ready"}}})])
    assert recs.find("tool", "system_health", {}).response["result"]["state"] == "down"
    assert recs.find("tool", "system_health", {}, ["service.restart"]).response["result"]["state"] == "ready"


def test_action_recordings_are_separate_from_tools():
    recs = Recordings([parse({"action": "service.restart", "inputs": "*", "response": {"error": "denied(disabled)"}})])
    assert recs.find("action", "service.restart", {"service": "ai_engine"}).response == {"error": "denied(disabled)"}
    assert recs.find("tool", "service.restart", {}) is None


@pytest.mark.parametrize("row, message", [
    ([], "not an object"),
    ({"args": {}}, "tool or action name"),
    ({"tool": "x", "args": [1], "response": {"result": 1}}, "object or"),
    ({"tool": "x", "response": {"nothing": 1}}, "result, card or error"),
    ({"tool": "x", "match": "fuzzy", "response": {"result": 1}}, "exact or subset"),
])
def test_bad_rows_are_refused(row, message):
    with pytest.raises(RecordingError, match=message):
        parse(row)


def test_load_reports_file_and_line(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text(json.dumps({"tool": "x", "response": {"result": 1}}) + "\n\n{broken\n")
    with pytest.raises(RecordingError, match=r"r.jsonl:3"):
        Recordings.load([path])
