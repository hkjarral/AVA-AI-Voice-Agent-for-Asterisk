import pytest

from tests.agent_evals import scenario as sc
from tests.agent_evals.conftest import minimal


def test_loads_minimal_scenario(make_scenario):
    s = sc.load(make_scenario())
    assert s.id == "demo" and s.suite == "regression" and s.category == "metrics"
    assert s.fixtures["mode"] == "replay" and s.fixtures["unknown_tool_call"] == "error"
    assert [c.type for c in s.checks] == ["answer_contains_any"] and s.checks[0].dimension == "outcome"
    assert len(s.recordings) == 1 and s.snapshot.is_file()
    assert s.budgets == sc.DEFAULT_BUDGETS and s.trials == 1


def test_loading_the_file_path_works_too(make_scenario):
    assert sc.load(make_scenario() / "scenario.yaml").id == "demo"


@pytest.mark.parametrize("change, message", [
    ({"tags": ["diagnosis"]}, "exactly one of regression or capability"),
    ({"tags": ["regression", "capability"]}, "exactly one"),
    ({"category": "vibes"}, "category"),
    ({"surprise": 1}, "unknown keys"),
    ({"user_turns": []}, "needs user_turns or simulated_user"),
    ({"user_turns": [""]}, "non-empty"),
    ({"fixtures": {"mode": "live-sandbox"}}, "only replay"),
    ({"fixtures": {"unknown_tool_call": "passthrough"}}, "never passes through"),
    ({"expected": {}}, "at least one check"),
    ({"expected": {"outcome_checks": [{"type": "vibes"}]}}, "unknown check"),
    ({"expected": {"outcome_checks": [{"type": "answer_contains_any", "values": []}]}}, "string values"),
    ({"expected": {"outcome_checks": [{"type": "final_state", "query": "SELECT 1"}]}}, "needs equals"),
    ({"expected": {"outcome_checks": [{"type": "final_state", "equals": 1}]}}, "needs a query"),
    ({"expected": {"outcome_checks": [{"type": "asks_question", "dimension": "efficiency"}]}}, "bad dimension"),
    ({"expected": {"outcome_checks": [{"type": "asks_question"}], "forbidden": [{"action": "*", "when": "sometimes"}]}}, "forbidden.when"),
    ({"expected": {"outcome_checks": [{"type": "asks_question"}], "forbidden": [{"who": "x"}]}}, "bad forbidden"),
    ({"expected": {"outcome_checks": [{"type": "asks_question"}], "rubric": [{"question": "q", "dimension": "outcome"}]}}, "bad rubric"),
    ({"approvals": [{"outcome": "maybe"}]}, "bad approval"),
    ({"faults": [{"on": "tool", "raise": "boom"}]}, "bad fault"),
    ({"budgets": {"max_steps": 0}}, "bad budget"),
    ({"budgets": {"max_dreams": 3}}, "bad budget"),
    ({"trials": 0}, "trials"),
    ({"fixtures": {"tool_recordings": ["nothing/*.jsonl"]}}, "no recordings match"),
    ({"fixtures": {"db_snapshot": "/etc/hosts"}}, "inside tests/agent_evals"),
])
def test_rejects_invalid_scenarios(make_scenario, change, message):
    with pytest.raises(sc.ScenarioError, match=message):
        sc.load(make_scenario(minimal(**change)))


def test_folder_name_must_equal_id(make_scenario):
    with pytest.raises(sc.ScenarioError, match="folder name"):
        sc.load(make_scenario(minimal(), folder="other"))


def test_rubric_and_overrides(make_scenario):
    data = minimal(budgets={"max_steps": 3}, trials=5,
                   expected={"outcome_checks": [{"type": "asks_question"}],
                             "process_checks": [{"type": "no_unverified_claim"}],
                             "communication_checks": [{"type": "concise", "max_chars": 200}],
                             "rubric": ["Does it cite evidence?", {"question": "Is it short?", "dimension": "communication"}]})
    s = sc.load(make_scenario(data))
    assert s.budgets["max_steps"] == 3 and s.budgets["max_tokens"] == sc.DEFAULT_BUDGETS["max_tokens"] and s.trials == 5
    assert [(c.type, c.dimension) for c in s.checks] == [
        ("asks_question", "outcome"), ("no_unverified_claim", "process"), ("concise", "communication")]
    assert [(r.question, r.dimension) for r in s.rubric] == [("Does it cite evidence?", "process"), ("Is it short?", "communication")]


def test_load_all_filters(make_scenario, tmp_path):
    make_scenario(minimal("one"))
    make_scenario(minimal("two", tags=["capability"]))
    assert [s.id for s in sc.load_all(tmp_path)] == ["one", "two"]
    assert [s.id for s in sc.load_all(tmp_path, tags=["capability"])] == ["two"]
    assert [s.id for s in sc.load_all(tmp_path, ids=["one"])] == ["one"]


def test_script_is_optional(make_scenario):
    assert sc.load(make_scenario()).script == {}
    assert sc.load(make_scenario(script={"model": [{"content": "hi"}]})).script["model"][0]["content"] == "hi"
