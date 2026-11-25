"""Validate schema, live identities and typed literal operands after resolution.

The isolated builder interprets intent, fields and schema-constrained booleans.
Core supplies definitions, never an English vocabulary that operators must use.
Only the person's own words can supply literal replacement text or numbers.
"""
import re
import unicodedata

from pydantic import ValidationError


def _value(messages, value):
    if isinstance(value, bool):
        # Fixed boolean meanings are interpreted by the isolated builder.
        return True
    if isinstance(value, (int, float)):
        return any(str(value) in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?!\w)", message)
                   for message in messages)
    if value is None:
        return any(re.search(r"\bnull\b", message, re.I) for message in messages)
    if isinstance(value, str):
        literal = unicodedata.normalize("NFKC", value).casefold()
        return bool(literal and any(re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)",
                   unicodedata.normalize("NFKC", message).casefold()) for message in messages))
    if isinstance(value, list):
        return bool(value) and all(_value(messages, item) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(_value(messages, item) for item in value.values())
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
    def semantic_values(value):
        if isinstance(value, bool):
            return True
        if isinstance(value, dict):
            return any(semantic_values(item) for item in value.values())
        if isinstance(value, list):
            return any(semantic_values(item) for item in value)
        return False
    # Verbatim source proof is separate from semantic interpretation. It cannot
    # be supplied by a note, directory name, transcript, or model-written reason.
    if semantic_values(arguments):
        source = evidence or arguments.get("reason")
        if source not in words:
            return False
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
            return (draft_directory.target(words, parsed.slug, directory)
                    and _value(words, parsed.changes.model_dump(exclude_unset=True)))
        if tool_name == "propose_agent_create":
            return _value(words, parsed.draft.model_dump(exclude_unset=True))
        from assistant.proposals import SETTING_PATHS
        return (all(f"{parsed.section}.{key}" in SETTING_PATHS for key in parsed.changes)
                and _value(words, parsed.changes))
    except (ValidationError, TypeError, ValueError):
        return False
