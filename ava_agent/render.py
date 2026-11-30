# SPDX-License-Identifier: Elastic-2.0
"""Plain-text replies, evidence ids, licence display and the unverified-claim rewrite."""

import re

from .budget import MODEL_CONTENT_CHARS

# Verbatim copy of `ava_bot.runtime.LAPSED`: the agent image does not ship the bot package.
# `tests/test_render.py` asserts the two stay identical.
LAPSED = "Your AVA Bot license has lapsed. Ask your administrator to extend it in AVA Bot settings."
UNVERIFIED = "I've requested it; it needs approval before anything changes"
EVIDENCE_KEYS = {
    "call_id": "call", "call_ids": "call", "revision": "revision", "revision_id": "revision",
    "alert_id": "alert", "alert_ids": "alert", "change_id": "change", "log_id": "log",
}
MAX_REFS = 20
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")

_CHANGED = (
    r"restarted|reloaded|rebooted|applied|changed|updated|enabled|disabled|switched|paused|unpaused|"
    r"resumed|hung up|placed|undone|reverted|fixed|deployed|qualified|turned (?:on|off)|set"
)
_CLAIM = re.compile(
    rf"\b(?:(?:I|we|AVA)(?:'ve| have)?\s+(?:now\s+|successfully\s+|just\s+)?(?:{_CHANGED})"
    rf"|(?:has|have|had)\s+(?:now\s+)?been\s+(?:successfully\s+)?(?:{_CHANGED})"
    rf"|(?:is|are)\s+now\s+(?:{_CHANGED}|on|off|live|running)"
    rf"|successfully\s+(?:{_CHANGED}))\b",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*|\n")
_NO_ACTIONS = re.compile(
    r"\b(?:I|AVA)(?:'m|\s+am|\s+is)?\s+(?:can(?:'|no)?t|cannot|not able to|unable to)\s+"
    r"(?:perform|make|take|carry out|do|run|apply)\s+(?:any\s+)?(?:changes|actions)\b"
    r"|\b(?:changes|actions)\s+(?:aren't|are not|isn't|is not)\s+available\b",
    re.IGNORECASE,
)


def plain(text):
    """Strip markdown formatting the chat channels would show literally."""
    if not isinstance(text, str):
        return ""
    text = re.sub(r"```[a-zA-Z0-9_-]*\n?", "", text)
    text = text.replace("`", "")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:MODEL_CONTENT_CHARS]


def rewrite_unverified(text):
    """Replace sentences that assert a change happened. Returns (text, rewritten)."""
    if not _CLAIM.search(text):
        return text, False
    out, replaced = [], False
    for piece in _SENTENCE.findall(text):
        if _CLAIM.search(piece):
            if not replaced:
                lead = piece[: len(piece) - len(piece.lstrip())]
                out.append(lead + UNVERIFIED + ".")
                replaced = True
            continue
        out.append(piece)
    return "".join(out).strip(), True


def rewrite_false_inability(text, authority):
    """Replace a claim that no action can be taken while the authority block lists actions.

    Returns (text, rewritten). The authority block, not the model, says what may be proposed.
    """
    authority = authority if isinstance(authority, dict) else {}
    actions = [a.get("title") or a.get("name") for a in authority.get("actions_available") or []
               if isinstance(a, dict) and isinstance(a.get("title") or a.get("name"), str)]
    if not actions or not _NO_ACTIONS.search(text):
        return text, False
    line = "I can propose these actions, and each one needs an approval card first: " + ", ".join(actions) + "."
    out, replaced = [], False
    for piece in _SENTENCE.findall(text):
        if _NO_ACTIONS.search(piece):
            if not replaced:
                out.append(piece[: len(piece) - len(piece.lstrip())] + line)
                replaced = True
            continue
        out.append(piece)
    return "".join(out).strip(), True


def collect_refs(value, refs, *, kind=None, depth=0):
    """Gather ids from a tool result: call ids, revisions, alerts, changes, log lines."""
    if len(refs) >= MAX_REFS or depth > 8:
        return refs
    if isinstance(value, dict):
        for key, item in value.items():
            mapped = EVIDENCE_KEYS.get(key)
            if mapped:
                collect_refs(item, refs, kind=mapped, depth=depth + 1)
            elif isinstance(item, (dict, list)):
                collect_refs(item, refs, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            collect_refs(item, refs, kind=kind, depth=depth + 1)
    elif kind and isinstance(value, (str, int)) and not isinstance(value, bool):
        ref = f"{kind}:{value}"
        if _ID.fullmatch(str(value)) and ref not in refs:
            refs.append(ref)
    return refs


def lapsed(entitlement):
    return isinstance(entitlement, dict) and entitlement.get("state") == "lapsed"
