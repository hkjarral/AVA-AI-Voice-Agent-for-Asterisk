"""Admission cannot be bypassed: one tool door and one model-driven action door."""
import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SOURCES = [p for p in BACKEND.rglob("*.py") if "tests" not in p.relative_to(BACKEND).parts]


def _calls(predicate, *, references=False):
    found = set()
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (references and predicate(node)) or (isinstance(node, ast.Call) and predicate(node.func)):
                found.add(path.relative_to(BACKEND).as_posix())
    return found


def test_only_the_dispatcher_invokes_a_registered_tool_handler():
    def handler(func):
        return isinstance(func, ast.Attribute) and func.attr == "handler" and not (
            isinstance(func.value, ast.Attribute) and func.value.attr == "pwd_context")
    users = {p for p in _calls(handler) if p != "services/account_backup.py"}
    assert users == {"assistant/dispatcher.py"}


def test_model_driven_action_requests_go_through_request_card():
    def request(func):
        return (isinstance(func, ast.Attribute) and func.attr == "request"
                and isinstance(func.value, ast.Name) and func.value.id == "chat_actions")
    # Deterministic operator commands (the fast call request and notice buttons) are not model-driven.
    assert _calls(request, references=True) == {"assistant/tools/actions.py", "services/chat_call_request.py",
                               "services/chat_notice_actions.py"}
    source = (BACKEND / "assistant/tools/actions.py").read_text()
    tree = ast.parse(source)
    card = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "request_card")
    names = [ast.unparse(n) for n in ast.walk(card) if isinstance(n, ast.Call)]
    assert names.index(next(n for n in names if "admit" in n)) < names.index(next(n for n in names if "chat_actions.request" in n))


def test_http_tools_router_and_mcp_use_call_tool():
    for module in ("api/assistant.py", "api/mcp_server.py", "api/v1.py"):
        text = (BACKEND / module).read_text()
        assert "from assistant.dispatcher import" in text and "call_tool" in text


@pytest.mark.asyncio
async def test_call_tool_admits_before_counts_and_phone_early_returns(monkeypatch):
    from assistant import dispatcher
    from services import agent_admission
    from services.agent_admission import Decision

    seen = []
    def refuse(actor, kind, name, args, turn=None, *, permitted=False):
        seen.append((kind, name))
        return Decision("deny", "rule")
    monkeypatch.setattr(agent_admission, "admit", refuse)

    class Phone:
        kind = "phone"
        call_id = "c"
        grant = None
    with pytest.raises(dispatcher.Denied) as denied:
        await dispatcher.call_tool(Phone(), "anything", {})
    assert denied.value.reason == "rule" and denied.value.code == "denied"

    class Counts:
        kind = "service"
        audience = "counts"
        capabilities = frozenset({"calls.read", "config.read"})
        def has(self, name):
            return name in self.capabilities
    import services.chat_authority as authority
    monkeypatch.setattr(authority, "current", lambda principal: True)
    with pytest.raises(dispatcher.Denied):
        await dispatcher.call_tool(Counts(), "list_active_calls", {})
    assert seen == [("tool", "anything"), ("tool", "list_active_calls")]
