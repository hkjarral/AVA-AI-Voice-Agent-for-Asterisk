# SPDX-License-Identifier: Elastic-2.0
"""Reply markup, evidence ids, licence display and the unverified-claim rewrite."""

import re

from .budget import MODEL_CONTENT_CHARS

# Verbatim copy of `ava_bot.runtime.LAPSED`: the agent image does not ship the bot package.
# `tests/test_render.py` asserts the two stay identical.
LAPSED = "Your AVA Bot license has lapsed. Ask your administrator to extend it in AVA Bot settings."
UNVERIFIED = "I couldn't verify that a change was made"
PENDING_UNVERIFIED = "The request is waiting for approval; no change is confirmed"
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


# -- markup: a verbatim copy of `services/chat_style.py` in Admin (clean); the agent image ships no Admin
# code. `tests/test_chat_style_parity.py` asserts the two agree on a fixture set.

_FENCE = re.compile(r"^\s*```[^\n]*$\n?", re.MULTILINE)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$", re.MULTILINE)
_RULE = re.compile(r"^\s{0,3}(?:[-*_]\s*){3,}$\n?", re.MULTILINE)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.MULTILINE)
_BULLET = re.compile(r"^(\s*)(?:[*+•·]|-(?!\s*-))\s+", re.MULTILINE)
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_LINK = re.compile(r"!?\[([^\]\n]+)\]\(([^)\s]+)\)")
_STRONG = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
_UNDER_STRONG = re.compile(r"__(?=\S)([^_\n]+?)(?<=\S)__")
_ITALIC = re.compile(r"(?<![\w*])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w*])")
_BOLD = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")


def _table_row(line):
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return ", ".join(cell for cell in cells if cell)


def clean(text):
    """Keep `*bold*`, `- ` lists and blank lines; turn every other markdown construct into plain text."""
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _FENCE.sub("", text).replace("`", "")
    text = _HEADING.sub(r"\1", text)
    text = _RULE.sub("", text)
    text = _QUOTE.sub("", text)
    lines = []
    for line in text.split("\n"):
        if line.strip().startswith("|") and line.strip().endswith("|") and line.count("|") >= 2:
            if _TABLE_RULE.match(line):
                continue
            line = _table_row(line)
        lines.append(line)
    text = "\n".join(lines)
    text = _LINK.sub(r"\1 (\2)", text)
    text = _BULLET.sub(r"\1- ", text)
    text = _STRONG.sub(r"*\1*", text)
    text = _UNDER_STRONG.sub(r"\1", text)
    text = _ITALIC.sub(r"\1", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()



MAX_BOLD = 2
MAX_LIST = 8
_LIST_ITEM = re.compile(r"^\s*- ")


def capped(text):
    """At most two bold spans (later markers removed) and eight items per dash list (the rest become "- …")."""
    count = 0

    def bold(match):
        nonlocal count
        count += 1
        return match.group(0) if count <= MAX_BOLD else match.group(1)

    text = _BOLD.sub(bold, text)
    out, run = [], 0
    for line in text.split("\n"):
        if _LIST_ITEM.match(line):
            run += 1
            if run == MAX_LIST + 1:
                out.append("- …")
            if run > MAX_LIST:
                continue
        else:
            run = 0
        out.append(line)
    return "\n".join(out)


def finish(text):
    """A model reply as sent: the light markup kept within its caps, everything else plain, within the content cap."""
    return capped(clean(text))[:MODEL_CONTENT_CHARS]


def rewrite_unverified(text, *, pending=False):
    """Replace sentences that assert a change happened. Returns (text, rewritten)."""
    if not _CLAIM.search(text):
        return text, False
    out, replaced = [], False
    for piece in _SENTENCE.findall(text):
        if _CLAIM.search(piece):
            if not replaced:
                lead = piece[: len(piece) - len(piece.lstrip())]
                out.append(lead + (PENDING_UNVERIFIED if pending else UNVERIFIED) + ".")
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


_PERMISSION = re.compile(
    r"\b(?:(?:do|does|did)\s*n[o']t\s+have|(?:have|has)\s+no|lack(?:s|ing)?|without)\s+(?:the\s+)?"
    r"(?:permission|access|rights?)\b|\bnot\s+(?:allowed|permitted|authori[sz]ed)\s+to\b|\bno\s+permission\b",
    re.IGNORECASE,
)
NOT_A_CALL_ID = "That doesn't look like a call id I can read."


def rewrite_false_permission(text):
    """Replace a permission claim made when no tool refused for permission this turn (Core said bad id, not forbidden).

    Returns (text, rewritten). Only the model's own wording is checked, never the person's.
    """
    if not _PERMISSION.search(text):
        return text, False
    out, replaced = [], False
    for piece in _SENTENCE.findall(text):
        if _PERMISSION.search(piece):
            if not replaced:
                out.append(piece[: len(piece) - len(piece.lstrip())] + NOT_A_CALL_ID)
                replaced = True
            continue
        out.append(piece)
    return "".join(out).strip(), True


SHORT_ROWS = 3
_OFFER = re.compile(r"^\s*want\b[^\n]*\?\s*$", re.IGNORECASE)


def offers_more(text):
    """The reply leaves something open by the kernel's own markers: a "Say continue" or budget line, the style's
    "Want …?" offer as its last line, or a question back to the person. Never checks the person's text."""
    from . import budget

    if any(marker in text for marker in ("Say continue", "Say new topic", budget.TOPIC_WARNING)):
        return True
    lines = [line for line in text.strip().splitlines() if line.strip()]
    last = lines[-1].rstrip(" \"')”»") if lines else ""
    return bool(_OFFER.match(last)) or last.endswith("?")


def _rows(value, depth=0):
    """The longest list of records in a tool result."""
    if depth > 6:
        return 0
    if isinstance(value, list):
        here = len(value) if value and all(isinstance(item, dict) for item in value) else 0
        return max([here, *(_rows(item, depth + 1) for item in value)])
    if isinstance(value, dict):
        return max([0, *(_rows(item, depth + 1) for item in value.values())])
    return 0


def more_read(text, results):
    """The reply is the short tier: a result held more records than the reply has lines (and more than a few)."""
    rows = max([0, *(_rows(result) for result in results)])
    lines = sum(1 for line in text.splitlines() if line.strip())
    return rows > SHORT_ROWS and lines < rows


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
