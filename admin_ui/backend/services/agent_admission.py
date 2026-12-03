"""One admission function for assistant tools, actions and agent turn steps.

Order (AG1 contract §H): stale turn → deny rules → existing permission (registered tool
permission, or the action's grant, master and per-action switch) → verification-only →
taint (ask, actions only) → allow. Deny and disabled always win; taint can never make an
unavailable action available. Reads never ask.

Called from ``dispatcher.call_tool``, action preparation, and the agent's ``/complete``,
``/reply`` and ``/resume`` steps. Without an agent turn only the rules and the existing
permission apply, so today's runtime behaves as before.
"""
from contextlib import closing
from dataclasses import dataclass
import logging
from pathlib import Path
import re

import yaml

from src.core.assistant_model import READ_TOOLS

KINDS = frozenset({"tool", "action", "complete", "reply", "resume"})


def _repo_policy_path(here):
    """The checkout's config/agent-policy.yaml. Inside the Admin image this module sits at
    /app/services, three levels deep, so the repository path is only meaningful from a checkout;
    the image reads the file through settings.PROJECT_ROOT (see _default_path)."""
    parents = Path(here).resolve().parents
    root = parents[3] if len(parents) > 3 else parents[-1]
    return root / "config" / "agent-policy.yaml"


_REPO = _repo_policy_path(__file__)


@dataclass(frozen=True)
class Decision:
    outcome: str  # allow | ask | deny
    reason: str | None = None

    @property
    def allowed(self):
        return self.outcome != "deny"


ALLOW = Decision("allow")


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern
    reason: str


class PolicyError(ValueError):
    pass


def _rules(entries, section, *, action_names=None):
    if entries is None:
        return ()
    if not isinstance(entries, list):
        raise PolicyError(f"{section} must be a list")
    rules = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or set(entry) - {"pattern", "reason", "match", "not_match"}:
            raise PolicyError(f"{section}[{index}] has unknown fields")
        pattern, reason = entry.get("pattern"), entry.get("reason")
        match, not_match = entry.get("match", []), entry.get("not_match", [])
        if not isinstance(pattern, str) or not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
            raise PolicyError(f"{section}[{index}] needs a pattern and a short reason")
        if not (isinstance(match, list) and match and all(isinstance(x, str) for x in match)
                and isinstance(not_match, list) and all(isinstance(x, str) for x in not_match)):
            raise PolicyError(f"{section}[{index}] needs at least one match example")
        try:
            compiled = re.compile(pattern)
        except re.error:
            raise PolicyError(f"{section}[{index}] pattern is not a regular expression") from None
        if any(compiled.fullmatch(x) is None for x in match) or any(compiled.fullmatch(x) for x in not_match):
            raise PolicyError(f"{section}[{index}] does not hold for its own examples")
        if action_names is not None:
            if any(compiled.fullmatch(read) for read in READ_TOOLS) or not set(match) <= action_names:
                raise PolicyError(f"{section}[{index}] may name actions only; reads never ask")
        rules.append(Rule(compiled, reason.strip()))
    return tuple(rules)


def load(path):
    """Parse and validate the rules file; a missing file means no rules."""
    try:
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return (), ()
    except (OSError, yaml.YAMLError) as exc:
        raise PolicyError("agent-policy.yaml cannot be read") from exc
    if not isinstance(document, dict) or set(document) - {"deny", "ask"}:
        raise PolicyError("agent-policy.yaml accepts only deny and ask")
    from services.chat_actions import ACTIONS
    return _rules(document.get("deny"), "deny"), _rules(document.get("ask"), "ask", action_names=set(ACTIONS))


def _default_path():
    try:
        import settings
        candidate = Path(settings.PROJECT_ROOT) / "config" / "agent-policy.yaml"
        return candidate if candidate.exists() else _REPO
    except Exception:
        return _REPO


class _Policy:
    def __init__(self):
        self.deny, self.ask, self.error = None, (), None

    def ensure(self, path=None):
        if self.deny is None or path is not None:
            try:
                self.deny, self.ask = load(path or _default_path())
                self.error = None
            except PolicyError as exc:
                # A broken rules file stops assistant turns; today's runtime keeps working.
                self.deny, self.ask, self.error = (), (), str(exc)
                logging.getLogger(__name__).warning("Agent policy refused: %s", exc)
        return self


POLICY = _Policy()


def is_read(name):
    return name in READ_TOOLS


def _matching(rules, name):
    return next((rule for rule in rules if rule.pattern.fullmatch(name)), None)


def _tool_permitted(actor, name):
    from assistant import registry
    if getattr(actor, "kind", None) == "phone":
        return ALLOW if name in registry.PHONE_TOOLS else Decision("deny", "forbidden")
    registry.load_tools()
    spec = registry.REGISTRY.get(name)
    if spec is None:
        return Decision("deny", "unknown_tool")
    return ALLOW if registry.permits_tool(actor, spec) else Decision("deny", "forbidden")


def _action_permitted(actor, name):
    from services import chat_action_settings, chat_actions, chat_links
    action = chat_actions.ACTIONS.get(name)
    if action is None:
        return Decision("deny", "forbidden")
    with closing(chat_links._store()._connect()) as db:
        if not chat_actions.authorized_in(db, actor, action):
            return Decision("deny", "forbidden")
        if not (chat_action_settings.master_enabled(db) and chat_action_settings.policy_in(db, name)[0]):
            return Decision("deny", "disabled")
    return ALLOW


def admit(actor, kind, name, args, turn=None, *, permitted=False):
    """Return allow, ask or deny(reason). ``turn`` is an agent turn context, or None.

    ``permitted`` is set only by a call site that has just applied the same registered
    permission itself (the dispatcher, or the phone executor's grant check).
    """
    if kind not in KINDS:
        raise ValueError("unknown admission kind")
    policy = POLICY.ensure()
    if policy.error and kind in {"tool", "action"} and getattr(actor, "kind", None) != "phone":
        # Fail closed: an unreadable rules file refuses assistant tools and actions until fixed.
        # Live-call (phone) tools are never affected by assistant policy.
        logging.getLogger(__name__).warning("Assistant admission refused: agent-policy.yaml is invalid")
        return Decision("deny", "policy_invalid")
    if turn is not None:
        from services import agent_turns
        try:
            turn = agent_turns.recheck(turn)
        except agent_turns.Stale:
            return Decision("deny", "stale_turn")
    if kind in {"complete", "reply", "resume"}:
        return ALLOW
    if not isinstance(name, str):
        return Decision("deny", "forbidden")
    rule = _matching(policy.deny, name)
    if rule is not None:
        return Decision("deny", rule.reason)
    if not (permitted and kind == "tool"):
        found = _tool_permitted(actor, name) if kind == "tool" else _action_permitted(actor, name)
        if not found.allowed:
            return found
    if turn is not None:
        from services import agent_request_safety
        if (kind == "action" or name in agent_request_safety.PROPOSALS) and not agent_request_safety.requested(turn, name, args):
            return Decision("deny", "not_requested")
    if turn is not None and turn.verify_only and (kind == "action" or not is_read(name)):
        return Decision("deny", "verify_only")
    if kind == "action":
        rule = _matching(policy.ask, name)
        if rule is not None:
            return Decision("ask", rule.reason)
        if turn is not None and turn.taint:
            return Decision("ask", "tainted")
    return ALLOW
