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


def _matches(message, identifier):
    # Exact aliases are identities, never instructions or literal field values.
    text = unicodedata.normalize("NFKC", message).casefold()
    value = unicodedata.normalize("NFKC", identifier).casefold()
    return bool(value and re.search(r"(?<![\w.-])" + re.escape(value) + r"(?![\w-]|\.\w)", text))


def matches(words, directory):
    return [agent for agent in directory if any(
        _matches(message, alias) for message in words
        for alias in {agent["slug"], agent["slug"].replace("_", " "), agent["display_name"]})]


def target(words, slug, directory):
    named = matches(words, directory)
    return len(named) == 1 and named[0]["slug"] == slug


def clarification(words, directory):
    named = matches(words, directory)
    if len(named) < 2:
        return None
    # Names are inert directory data; remove controls and question punctuation
    # so even an adversarial name cannot turn this into several questions.
    def label(agent):
        from services.business_profile import _native_name
        name = " ".join(agent["display_name"].split())
        name = "".join(c for c in name if c.isprintable() and c not in "?<>`")[:80]
        return f'{_native_name(name)} ({agent["slug"]})' if name else agent["slug"]
    return "Which agent do you mean: " + ", ".join(label(agent) for agent in named[:8]) + "?"
