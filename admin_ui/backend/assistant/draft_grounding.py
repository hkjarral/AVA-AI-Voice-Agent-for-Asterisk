"""Validate schema, live identities and typed literal operands after resolution.

The isolated builder resolves fields; Core independently checks typed operands,
including the direction and setting of boolean and clearing requests.
"""
import re
import unicodedata

from pydantic import ValidationError


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("_", " ").replace("-", " ")


_BOOLEAN_SUBJECTS = {
    "barge_in.enabled": r"barge[ .]+in(?:[ .]+enabled)?|(?:callers?\s+)?interrupt(?:ions?|ing)?",
    "barge_in.pipeline_talk_detect_enabled": r"(?:barge[ .]+in[ .]+)?pipeline[ .]+talk[ .]+detect(?:[ .]+enabled)?",
    "barge_in.provider_fallback_enabled": r"(?:barge[ .]+in[ .]+)?provider[ .]+fallback(?:[ .]+enabled)?(?:\s+for\s+barge[ .]+in)?",
    "vad.enhanced_enabled": r"(?:vad[ .]+enhanced(?:[ .]+enabled)?|enhanced\s+(?:vad|voice\s+activity\s+detection))",
    "vad.adaptive_threshold_enabled": r"(?:vad[ .]+)?adaptive[ .]+threshold(?:[ .]+enabled)?",
    "vad.fallback_enabled": r"(?:vad[ .]+fallback(?:[ .]+enabled)?|fallback\s+(?:vad|for\s+vad))",
    "vad.upstream_squelch_enabled": r"(?:vad[ .]+)?upstream[ .]+squelch(?:[ .]+enabled)?",
}
_ON = r"\b(?:enable|allow|let|letting|permit|activate|on|true)\b"
_OFF = r"\b(?:disable|stop|prevent|disallow|deactivate|off|false)\b"


def _clauses(message):
    return re.split(r"[,;!?\n]|\.(?!\w)|\b(?:and|but|then)\b", _normalized(message))


def _boolean(message, path, value):
    if path not in _BOOLEAN_SUBJECTS:
        return False
    intent = set()
    for clause in _clauses(message):
        # Negating permission expresses off intent; negating the change itself
        # ("don't disable", "don't change") supplies no operand authority.
        clause = re.sub(r"\b(?:do\s+not|don['’]t|never)\s+(?:let|allow|permit)\b",
                        "prevent", clause)
        if re.search(r"\b(?:not|never|don['’]t|cannot|can['’]t)\b", clause):
            continue
        # The longest subject owns its words: provider fallback for barge-in
        # cannot also authorize the main interruption switch.
        subjects = [(match.start(), match.end(), key)
                    for key, pattern in _BOOLEAN_SUBJECTS.items()
                    for match in re.finditer(r"(?<!\w)(?:" + pattern + r")(?!\w)", clause)]
        subjects = [item for item in subjects if not any(
            other[0] <= item[0] and item[1] <= other[1] and other[1]-other[0] > item[1]-item[0]
            for other in subjects)]
        if not any(key == path for _, _, key in subjects):
            continue
        # More than one subject in a clause needs a separate, explicit request.
        if {key for _, _, key in subjects} != {path}:
            continue
        off = bool(re.search(_OFF, clause))
        on = bool(re.search(_ON, clause))
        if off and re.search(r"\bstop\s+(?:letting|allowing|permitting)\b", clause):
            on = False
        if off != on:
            intent.add(not off)
    return intent == {value}


_CLEAR_SUBJECTS = {
    "display_name": r"display\s+name|name", "voice": r"voice",
    "greeting": r"greeting|opening", "prompt": r"prompt|instructions",
    "advanced.role_label": r"role\s+label", "advanced.audio_profile": r"audio\s+profile",
}


def _clearing(messages, path):
    if path not in _CLEAR_SUBJECTS:
        return False
    for message in messages:
        for clause in _clauses(message):
            if re.search(r"\b(?:not|never|don['’]t)\b", clause):
                continue
            subjects = sorted((match.start(), match.end(), key)
                              for key, pattern in _CLEAR_SUBJECTS.items()
                              for match in re.finditer(r"\b(?:" + pattern + r")\b", clause))
            for verb in re.finditer(r"\b(?:remove|clear|delete|no)\b", clause):
                after = [subject for subject in subjects if subject[0] >= verb.end()]
                if after and after[0][2] == path:
                    return True
            for literal in re.finditer(r"\bnull\b", clause):
                before = [subject for subject in subjects if subject[1] <= literal.start()]
                if before and before[-1][2] == path:
                    return True
    return False


def _value(messages, value, path="", *, evidence=None):
    if isinstance(value, bool):
        return evidence is not None and _boolean(evidence, path, value)
    if isinstance(value, (int, float)):
        return any(str(value) in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?!\w)", message)
                   for message in messages)
    if value is None:
        return _clearing(messages, path)
    if isinstance(value, str):
        literal = unicodedata.normalize("NFKC", value).casefold()
        return bool(literal and any(re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)",
                   unicodedata.normalize("NFKC", message).casefold()) for message in messages))
    if isinstance(value, list):
        return bool(value) and all(_value(messages, item, path, evidence=evidence) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(_value(messages, item, f"{path}.{key}" if path else key,
                                         evidence=evidence) for key, item in value.items())
    return False


def grounded(tool_name, arguments, operator_messages, *, review=None, directory=None) -> bool:
    """Core validates concrete operands; resolution is the clean builder's job."""
    from assistant import draft_directory
    from assistant.tools.propose import CreateArgs, SettingArgs, UpdateArgs
    from services.chat_conversation import ordinary_operator_text

    if not isinstance(operator_messages, (tuple, list)) or not operator_messages:
        return False
    if not all(ordinary_operator_text(message) for message in operator_messages):
        return False
    words = tuple(operator_messages)
    if not isinstance(arguments, dict):
        return False
    arguments = dict(arguments)
    evidence = arguments.pop("operator_evidence", None)
    if evidence is not None and (not isinstance(evidence, str) or evidence not in words):
        return False
    source = evidence or arguments.get("reason")
    source = source if source in words else None
    models = {"propose_agent_create":CreateArgs, "propose_agent_update":UpdateArgs,
              "propose_setting_change":SettingArgs}
    try:
        if tool_name == "prepare_agent_text_update":
            from assistant.tools.text_rewrite import RewriteArgs
            parsed = RewriteArgs.model_validate(arguments)
            directory = draft_directory.read(words) if directory is None else directory
            return (draft_directory.target(words, parsed.slug, directory)
                    and parsed.instruction in words)
        if tool_name == "request_action":
            from assistant.tools.actions import CardRequest
            from services.chat_actions import ACTIONS
            request = CardRequest.model_validate(arguments)
            action = ACTIONS.get(request.name)
            if action is None:
                return False
            inputs = action.inputs.model_validate(request.inputs, strict=True, extra="forbid")
            values = inputs.model_dump(exclude_unset=True)
            return bool(values) and all(_value(words, value) for value in values.values())
        if tool_name not in models:
            return False
        parsed = models[tool_name].model_validate(arguments)
        if tool_name == "propose_agent_update":
            directory = draft_directory.read(words) if directory is None else directory
            return (draft_directory.target(words, parsed.slug, directory,
                                           values=parsed.changes.model_dump(exclude_unset=True))
                    and _value(words, parsed.changes.model_dump(exclude_unset=True)))
        if tool_name == "propose_agent_create":
            return _value(words, parsed.draft.model_dump(exclude_unset=True))
        from assistant.proposals import SETTING_PATHS
        return (all(f"{parsed.section}.{key}" in SETTING_PATHS for key in parsed.changes)
                and _value(words, parsed.changes, parsed.section, evidence=source))
    except (ValidationError, TypeError, ValueError):
        return False
