"""admit(): stale turn → deny rules → permission/switches → verify-only → taint → allow."""
from pathlib import Path

import pytest

from services import agent_admission, agent_turns
from services.agent_admission import Decision, PolicyError, admit, load

REPO_POLICY = Path(__file__).resolve().parents[4] / "config" / "agent-policy.yaml"


@pytest.fixture
def rules(tmp_path):
    def write(text):
        path = tmp_path / "agent-policy.yaml"
        path.write_text(text)
        agent_admission.POLICY.ensure(path)
        return path
    yield write
    agent_admission.POLICY.ensure(REPO_POLICY)


def test_shipped_rules_file_validates():
    deny, ask = load(REPO_POLICY)
    assert deny == () and ask == ()


def test_repo_policy_path_survives_the_admin_image_layout():
    # In the image the module is /app/services/agent_admission.py: three parents, no checkout.
    assert agent_admission._repo_policy_path("/app/services/agent_admission.py") == Path("/config/agent-policy.yaml")
    assert agent_admission._repo_policy_path(agent_admission.__file__) == REPO_POLICY


@pytest.mark.parametrize("text, fragment", [
    ("deny: [{pattern: 'pbx\\\\..*', reason: r, match: ['system_health']}]", "own examples"),
    ("deny: [{pattern: 'a', reason: r, match: ['a'], not_match: ['a']}]", "own examples"),
    ("deny: [{pattern: 'a', reason: r}]", "match example"),
    ("deny: [{pattern: '(', reason: r, match: ['(']}]", "regular expression"),
    ("ask: [{pattern: 'system_health', reason: r, match: ['system_health']}]", "reads never ask"),
    ("ask: [{pattern: '.*', reason: r, match: ['service.restart']}]", "reads never ask"),
    ("allow: []", "deny and ask"),
])
def test_invalid_rules_fail_at_load(tmp_path, text, fragment):
    path = tmp_path / "p.yaml"
    path.write_text(text)
    with pytest.raises(PolicyError, match=fragment):
        load(path)


def test_deny_rule_wins_for_runtime_and_agent_callers(chat_site, rules):
    _, _, person, room = chat_site
    assert admit(person, "tool", "call_stats", {}) == agent_admission.ALLOW
    rules("deny: [{pattern: 'call_stats', reason: 'Counts stay on the dashboard.', match: ['call_stats'], not_match: ['list_calls']}]")
    assert admit(person, "tool", "call_stats", {}) == Decision("deny", "Counts stay on the dashboard.")
    assert admit(person, "tool", "list_calls", {}).allowed


def test_stale_turn_is_first(chat_site, rules):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    agent_turns.set_state(turn.turn_id, "finished")
    assert admit(person, "tool", "call_stats", {}, turn) == Decision("deny", "stale_turn")
    assert admit(person, "complete", "complete", {}, turn) == Decision("deny", "stale_turn")


def test_permission_then_verify_only_then_taint(chat_site, monkeypatch):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    assert admit(person, "tool", "not_a_tool", {}, turn) == Decision("deny", "unknown_tool")
    # Actions are off by default: disabled, and taint cannot turn that into ask.
    agent_turns.set_investigation(turn.investigation, taint=1)
    assert admit(person, "action", "service.restart", {}, turn) == Decision("deny", "disabled")
    assert admit(person, "action", "no.such", {}, turn) == Decision("deny", "forbidden")
    from services.agent_request_safety import freeze
    freeze(turn,"action:service.restart")
    monkeypatch.setattr(agent_admission, "_action_permitted", lambda actor, name: agent_admission.ALLOW)
    assert admit(person, "action", "service.restart", {}, turn) == Decision("ask", "tainted")
    agent_turns.set_investigation(turn.investigation, verify_only=1)
    assert admit(person, "action", "service.restart", {}, turn) == Decision("deny", "verify_only")
    assert admit(person, "tool", "propose_agent_update", {}, turn).reason in {"verify_only", "forbidden", "not_requested"}
    assert admit(person, "tool", "system_health", {}, turn).allowed, "reads stay available while verifying"


def test_broken_rules_fail_closed(chat_site, rules):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    rules("deny: [{pattern: 'x', reason: r, match: ['y']}]")
    assert admit(person, "tool", "call_stats", {}, turn) == Decision("deny", "policy_invalid")
    assert admit(person, "tool", "call_stats", {}) == Decision("deny", "policy_invalid")
    assert admit(person, "complete", "complete", {}, turn).allowed
