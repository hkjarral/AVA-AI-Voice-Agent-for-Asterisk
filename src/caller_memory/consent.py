"""Which notes may be proposed and which spoken answers approve one."""

from __future__ import annotations

from enum import Enum
import re

NOTE_LIMIT = 280
_PROHIBITED = re.compile(r"(?:\d[ .-]?){9,}|\b(?:password|passcode|pin|cvv|cvc|security code)\b", re.IGNORECASE)
_YES = (
    r"(?:(?:ok|okay) )?(?:yes|yeah|yep|yup|sure|correct|absolutely|definitely|of course|go ahead|please do|that's (?:right|correct))"
    r"(?: (?:yes|please|sure|thanks|thank you|go ahead|please do|that's (?:right|correct|fine)|(?:save|remember) (?:it|that)|bye|goodbye))*"
)
_NO = r"(?:no|nope|don't|do not|please don't)\b.*"


class Answer(str, Enum):
    YES = "yes"
    NO = "no"
    UNCLEAR = "unclear"


def english_answer(text: str) -> Answer:
    # Only ordinary English statement punctuation is safe to discard.
    if len(text) > NOTE_LIMIT or re.search(r"[^a-zA-Z\s'’.,!]", text):
        return Answer.UNCLEAR
    words = " ".join(re.sub(r"[^\w' ]+", " ", text.lower().replace("\u2019", "'")).split())
    if re.fullmatch(_YES, words):
        return Answer.YES
    return Answer.NO if re.fullmatch(_NO, words) else Answer.UNCLEAR


def clean_note(text: str) -> str | None:
    text = " ".join(text.split())
    if not text or len(text) > NOTE_LIMIT or _PROHIBITED.search(text):
        return None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return text
