"""Check operands from an isolated builder against the operator's typed words.

The model decides intent and asks about ambiguity. This guard never infers a
value from model context: schema labels can be paraphrased, concrete values
must occur in one actual message. A successful check only permits a preview.
"""
import re
import unicodedata

from pydantic import ValidationError


_LABELS = {
    "display_name": ("display name", "name", "called"),
    "engine": ("engine",),
    "voice": ("voice",),
    "greeting": ("greeting", "greet", "greets", "opening", "welcome message"),
    "prompt": ("prompt", "instructions", "system message"),
    "tools": ("tools", "tool"),
    "advanced": ("advanced",),
    "barge_in": ("barge in", "interruptions", "interruption", "interrupt"),
    "vad": ("vad", "voice activity detection"),
}
_ACKNOWLEDGMENTS = {"ok", "okay", "yes", "no", "please", "do it", "ok do it", "that one",
                    "yes please", "yes that one please", "sure", "go ahead", "that one please"}


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("_", " ").replace("-", " ").split())


def _has(text, phrase):
    phrase = _normal(phrase)
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", _normal(text)))


def _label(messages, key):
    return any(_has(message, label) for message in messages
               for label in _LABELS.get(key, (key.replace("_", " "),)))


def _agent_target(messages, slug):
    # A human name can spell a slug's underscores as spaces. Do not truncate
    # another concrete identifier such as desk_backup or desk-backup to desk.
    pattern = r"[ _]".join(re.escape(part) for part in slug.split("_"))
    return any(re.search(r"(?<![\w.-])" + pattern + r"(?![\w-]|\.\w)",
                         unicodedata.normalize("NFKC", message).casefold()) for message in messages)


def _value(messages, value):
    if isinstance(value, bool):
        wanted = ("true", "on", "enabled") if value else ("false", "off", "disabled")
        # 'enabled' is also the fixed field name in e.g. enabled=false.
        opposite = ("false", "off", "disabled") if value else ("true", "on")
        return (any(_has(message, word) for message in messages for word in wanted)
                and not any(_has(message, word) for message in messages for word in opposite))
    if isinstance(value, (int, float)):
        # Compare whole numeric tokens, never 4 in 0.4 or 0.4 in 0.45.
        return any(str(value) in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?!\w)", message)
                   for message in messages)
    if value is None:
        return any(_has(message, word) for message in messages for word in ("null", "none", "unset"))
    if isinstance(value, str):
        literal = unicodedata.normalize("NFKC", value).casefold()
        return bool(literal and any(
            _normal(message).strip(" .!?,”’\"'") not in _ACKNOWLEDGMENTS and
            re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)",
                      unicodedata.normalize("NFKC", message).casefold()) for message in messages))
    if isinstance(value, list):
        return bool(value) and all(_value(messages, item) for item in value)
    return False


def _fields(messages, fields, *, implicit_enabled=False, implicit_agent_field=False):
    if not fields:
        return False
    for key, value in fields.items():
        if isinstance(value, dict):
            if not _fields(messages, value):
                return False
        else:
            named = _label(messages, key)
            if not named and implicit_agent_field and len(fields) == 1 and isinstance(value, str):
                # Ordinary language may identify a field without using our UI
                # label. Leave that interpretation to the isolated builder,
                # unless the sender explicitly named a different field.
                named = not any(_label(messages, other) for other in
                                ("display_name", "engine", "voice", "greeting", "prompt", "tools")
                                if other != key)
            if not (named or (key == "enabled" and implicit_enabled)) or not _value(messages, value):
                return False
    return True


def grounded(tool_name, arguments, operator_messages, *, review=None) -> bool:
    """Fail closed for invented targets, fields, values, or unknown tool shapes."""
    from assistant.tools.propose import CreateArgs, SettingArgs, UpdateArgs
    from services.chat_conversation import ordinary_operator_text

    if not isinstance(operator_messages, (tuple, list)) or not operator_messages:
        return False
    if not all(ordinary_operator_text(message) for message in operator_messages):
        return False
    words = tuple(operator_messages)
    models = {"propose_agent_create": CreateArgs, "propose_agent_update": UpdateArgs,
              "propose_setting_change": SettingArgs}
    try:
        if tool_name == "prepare_agent_text_update":
            from assistant.tools.text_rewrite import RewriteArgs
            parsed = RewriteArgs.model_validate(arguments)
            return (_agent_target(words, parsed.slug) and _label(words, parsed.field)
                    and parsed.instruction in words
                    and _normal(parsed.instruction).strip(" .!?") not in _ACKNOWLEDGMENTS)
        if tool_name == "request_action":
            from assistant.tools.actions import CardRequest
            from services.chat_actions import ACTIONS
            request = CardRequest.model_validate(arguments)
            action = ACTIONS.get(request.name)
            if action is None:
                return False
            inputs = action.inputs.model_validate(request.inputs, strict=True, extra="forbid")
            # The operation is chosen by the isolated builder from ordinary
            # language, never by requiring an implementation name in the text.
            if request.name in {"proposal.apply", "proposal.undo"}:
                return (set(request.inputs) == {"id"}
                        and _value(words, inputs.id))
            values = inputs.model_dump(exclude_unset=True)
            return bool(values) and all(_value(words, value) for value in values.values())
        if tool_name not in models:
            return False
        parsed = models[tool_name].model_validate(arguments)
        if tool_name == "propose_agent_update":
            return (_agent_target(words, parsed.slug)
                    and _fields(words, parsed.changes.model_dump(exclude_unset=True), implicit_agent_field=True))
        if tool_name == "propose_agent_create":
            fields = parsed.draft.model_dump(exclude_unset=True)
            return _value(words, fields.pop("display_name")) and _fields(words, fields)
        from assistant.proposals import SETTING_PATHS
        return (_label(words, parsed.section)
                and all(f"{parsed.section}.{key}" in SETTING_PATHS for key in parsed.changes)
                and _fields(words, parsed.changes, implicit_enabled=parsed.section == "barge_in"))
    except (ValidationError, TypeError, ValueError):
        return False
