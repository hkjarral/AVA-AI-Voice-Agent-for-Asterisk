"""Keep generated commentary separate from the outcome observed by the engine."""
import re

# Include both persisted identifiers and the labels operators use for them.
_ALIASES = {
    "reached": r"reached|registration|session registration|dialplan entry",
    "greeting": r"greeting",
    "caller_audio": r"caller audio|audio ingress",
    "speech_recognised": r"speech recogni[sz](?:ed|tion)|stt|transcription",
    "reply_generated": r"reply (?:generated|generation)|model (?:output|reply)|llm",
    "reply_spoken": r"reply (?:spoken|playback)|tts",
    "tools": r"tools?|tool execution",
    "transfer": r"transfer|handoff",
    "hangup": r"hangup|hang up|disconnect",
}
_FAILURE = r"fail(?:ed|ure|ing|s)?|broke|broken|unsuccessful"


def contradicts(text, failing_stage):
    """Decline commentary that assigns failure to a different named stage."""
    normalized = text.lower().replace("_", " ").replace("*", "").replace("`", "")
    for clause in re.split(r"[.;!?\n]|\b(?:but|whereas)\b", normalized):
        for name, words in _ALIASES.items():
            stage = r"\b(?:" + words + r")\b"
            if not re.search(stage, clause):
                continue
            if name == failing_stage:
                if re.search(stage + r" (?:succeeded|worked|was successful|did not fail|passed)\b", clause):
                    return True
                continue
            if (re.search(stage + r"(?: stage)? (?:was |has |is |had |had a )?(?:" + _FAILURE + r")\b", clause)
                    or re.search(r"\b(?:" + _FAILURE + r")\b(?:\s+(?:the|at|of|was|is|in|during|stage|step|point|to))*\s*[:=]?\s*" + stage, clause)
                    or re.fullmatch(r"\s*" + stage + r"\s*", clause)):
                return True
    return bool(failing_stage and re.search(r"\b(?:no (?:failing stage|stage failed|failure (?:was )?(?:found|observed))|all stages (?:passed|succeeded))\b", normalized))


def refusal(text):
    return bool(re.match(r"\s*(?:sorry[, .]*|i(?:'m| am) sorry[, .]*)?(?:i (?:can(?:not|'t)|am unable to)|i'm unable to)\b", text, re.I))
