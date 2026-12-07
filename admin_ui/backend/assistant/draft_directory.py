"""Core-owned field definitions and bounded, inert live agent identities."""
import re
import unicodedata

from agents_store import AgentsStore
from assistant.dispatcher import ToolError


def read(words=()):
    bounded, mentioned = [], []
    with AgentsStore() as store:
        for row in store.conn.execute("SELECT slug,display_name FROM agents ORDER BY slug"):
            agent = {"slug":row["slug"], "display_name":str(row["display_name"] or "")[:160]}
            if len(bounded) <= 512:
                bounded.append(agent)
            if matches(words, [agent]):
                mentioned.append(agent)
                if len(mentioned) > 32:
                    raise ToolError("not_proposable")
    # Large installations need only the identities the sender actually named.
    # Stream all identities so an unrelated early row cannot hide a match.
    return bounded if len(bounded) <= 512 else mentioned


def fields():
    from assistant.proposals import _SETTING_TYPES
    descriptions = {
        "display_name": "The agent's name shown to operators.",
        "engine": "The voice processing engine used by this agent.",
        "voice": "The voice used when the agent speaks.",
        "greeting": "What the agent says when it first answers a call.",
        "prompt": "Instructions that guide the agent throughout a call.",
        "tools": "Tools that the agent may use during a call.",
        "advanced.role_label": "The agent's role label.",
        "advanced.audio_profile": "The agent's audio profile identifier.",
    }
    result = [{"name":"agent." + name, "description":description,
               "type":"array of strings" if name == "tools" else "string"}
              for name, description in descriptions.items()]
    for name, kind in sorted(_SETTING_TYPES.items()):
        description = name.replace("_", " ").replace(".", ": ")
        if name == "barge_in.enabled":
            description = "Whether callers may interrupt the agent while it is speaking."
        result.append({"name":name, "description":description,
                       "type":{bool:"boolean",int:"integer",float:"number",str:"string"}[kind]})
    return result


def _literal_values(values):
    if isinstance(values, dict):
        for value in values.values():
            yield from _literal_values(value)
    elif isinstance(values, (tuple, list)):
        for value in values:
            yield from _literal_values(value)
    elif isinstance(values, str) and values:
        yield " ".join(unicodedata.normalize("NFKC", values).casefold().split())


def _identity_text(message, values=()):
    # Assignment operands are content, not identities. Keep the target clause.
    text = " ".join(unicodedata.normalize("NFKC", message).casefold().split())
    # Literal values have already been quoted from typed messages by Core.
    # Exclude their last occurrence without requiring any command vocabulary.
    for value in sorted(_literal_values(values),key=len,reverse=True):
        spans=list(re.finditer(r"(?<!\w)" + re.escape(value) + r"(?!\w)",text))
        if spans:
            span=spans[-1]
            text=text[:span.start()] + " "*len(span.group()) + text[span.end():]
    return text


def _mentions(message, directory, values=()):
    text = _identity_text(message, values)
    found = []
    for agent in directory:
        for alias in {agent["slug"], agent["slug"].replace("_", " "), agent["display_name"]}:
            alias = " ".join(unicodedata.normalize("NFKC", alias).casefold().split())
            if not alias:
                continue
            for match in re.finditer(r"(?<![\w.-])" + re.escape(alias) + r"(?![\w-]|\.\w)", text):
                found.append((match.start(), match.end(), agent["slug"]))
    # Suppress only contained shorter aliases. Separate mentions and duplicate
    # full aliases remain ambiguous.
    slugs = {slug for start, end, slug in found if not any(
        other_start <= start and end <= other_end and other_end - other_start > end - start
        for other_start, other_end, _ in found)}
    return [agent for agent in directory if agent["slug"] in slugs]


def matches(words, directory, *, values=()):
    # A clarification answer is a current message; a pronoun falls back one
    # message at a time rather than accumulating every target in the chat.
    for message in reversed(words):
        named = _mentions(message, directory, values)
        if named:
            return named
    return []


def target(words, slug, directory, *, values=()):
    named = matches(words, directory, values=values)
    return len(named) == 1 and named[0]["slug"] == slug


def _question(agents):
    # Names are inert directory data; remove controls and question punctuation.
    def label(agent):
        from services.business_profile import _native_name
        name = " ".join(agent["display_name"].split())
        name = "".join(c for c in name if c.isprintable() and c not in "?<>`")[:80]
        return f'{_native_name(name)} ({agent["slug"]})' if name else agent["slug"]
    return "Which agent do you mean: " + ", ".join(label(agent) for agent in agents[:8]) + "?" if agents else "Which agent should I use?"


def clarification(words, directory, *, values=()):
    named = matches(words, directory, values=values)
    return _question(named) if len(named) > 1 else None


def missing_detail(words, directory, calls=()):
    """Ask for one missing operand after a rejected clean-builder candidate."""
    agent_calls = [call for call in calls if call.name in {"prepare_agent_text_update", "propose_agent_update"}
                   or (call.name == "request_action" and call.arguments.get("name") in {"agent.set_enabled", "agent.set_default"})]
    if agent_calls:
        named = matches(words, directory)
        if len(named) != 1:
            return _question(named or directory)
        for call in agent_calls:
            proposed = call.arguments.get("inputs",{}).get("slug") if call.name == "request_action" else call.arguments.get("slug")
            if proposed and proposed != named[0]["slug"]:
                candidates=[agent for agent in directory if agent["slug"] in {proposed,named[0]["slug"]}]
                return _question(candidates)
            if call.name == "request_action":
                return ("Should I enable or disable that agent?" if call.arguments.get("name") == "agent.set_enabled"
                        else "Which agent should become the default?")
            if call.name == "prepare_agent_text_update":
                field = call.arguments.get("field")
                if field not in {"greeting", "prompt"}:
                    return "Which field should I change for that agent?"
                return f"How should I change the {field}?"
            changes = call.arguments.get("changes", {})
            if isinstance(changes, dict) and len(changes) == 1:
                field = next(iter(changes))
                if field in {"greeting", "prompt"}:
                    return f"What should the new {field} say?"
                if field in {"voice", "engine", "display_name"}:
                    return f"What should the new {field.replace('_', ' ')} be?"
        return "Which field should I change for that agent?"
    return "Which setting should I change?"
