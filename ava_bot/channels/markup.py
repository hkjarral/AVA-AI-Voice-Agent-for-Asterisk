# SPDX-License-Identifier: Elastic-2.0
"""One renderer for every chat app: the chat style's light markup in each app's native form.

The model and Core write `*bold*`, `- ` dash lists and blank lines. Telegram gets HTML bold, Slack gets mrkdwn
bold with `• ` bullets, WhatsApp gets plain text. `clean` and `plain` are verbatim copies of Admin's
`services/chat_style.py` (the bot image ships no Admin code); `tests/test_chat_style_parity.py` asserts they agree.
"""

import re

TELEGRAM_LIMIT = 4096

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



def plain(text):
    """The cleaned text with the bold markers removed (WhatsApp shows them literally)."""
    return _BOLD.sub(r"\1", clean(text))


def _escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_for_channel(text, channel):
    """The text as `channel` shows it: Telegram HTML, Slack mrkdwn, or plain text for every other app."""
    if channel == "telegram":
        return _BOLD.sub(r"<b>\1</b>", _escape(clean(text)))
    if channel == "slack":
        return re.sub(r"^(\s*)- ", r"\1• ", _escape(clean(text)), flags=re.MULTILINE)
    return plain(text)


def telegram_length(text):
    """Telegram counts UTF-16 code units of the text it shows (markup removed)."""
    return len(plain(text).encode("utf-16-le")) // 2


def split_for_telegram(text, limit=TELEGRAM_LIMIT):
    """Parts of at most `limit` shown characters, cut at line boundaries (a longer line is cut where it must be)."""
    parts, current = [], ""
    for line in clean(text).split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if telegram_length(candidate) <= limit:
            current = candidate
            continue
        if current:
            parts.append(current)
        while telegram_length(line) > limit:
            head, line = _cut_line(line, limit)
            parts.append(head)
        current = line
    if current.strip():
        parts.append(current)
    return [part.strip("\n") for part in parts if part.strip()]


def _cut_line(line, limit):
    """Cut one over-long line into (head, rest) without leaving a bold span open on either side.

    A span the cut would fall inside moves the cut to just before the span; a span longer than a part is
    closed at the cut and reopened in the rest, so both parts render.
    """
    cut = limit
    while telegram_length(line[:cut]) > limit:
        cut -= 1
    span = next((m for m in _BOLD.finditer(line) if m.start() < cut < m.end()), None)
    if span is None:
        return line[:cut], line[cut:]
    if span.start() > 0:
        return line[:span.start()], line[span.start():]
    # The span starts the line and is longer than a part: close it at a non-space cut, reopen after it.
    cut = min(cut, span.end() - 2)
    while cut > 2 and (line[cut - 1].isspace() or line[cut].isspace()):
        cut -= 1
    return line[:cut] + "*", "*" + line[cut:]
