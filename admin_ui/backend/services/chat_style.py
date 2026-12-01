"""One chat style for AVA Bot and Ask AVA: the rules a model follows, the number formatters and the markup.

The allowed markup is light and native: `*bold*` for the one key label or figure, `- ` dash lists and blank
lines between topics. `clean` keeps that markup and turns everything else into plain text; `plain` also
removes the bold markers (WhatsApp). `ava_agent/render.py` and `ava_bot/channels/markup.py` carry verbatim
copies of `clean`/`plain`; `tests/test_chat_style_parity.py` asserts they agree.
"""
from datetime import datetime, timedelta, timezone
import math
import re

STYLE = """Chat style. Write in the first person and give the answer first: no preamble, no apologies, no "Note:" footers and no emoji. Offer at most one next step.
Match the length to the question. A status, a count or a yes/no question gets one to three lines. When the person asks you to explain, to go step by step, for everything about something, or why, give the full detail. When the person says more, continue your last answer with the rest of the detail instead of repeating it.
Formatting is plain text with three light marks. Put *bold* (one asterisk on each side) around the one key label or figure, at most two bold spans in a message. Use "- " dashes for a short list of up to 8 items. Leave a blank line between topics. Number lines only for steps whose order matters. Never use tables, code blocks, headings, markdown links, italics or quotes.
Use the *_display values in tool results verbatim for phone numbers, times and durations; never reformat them. Write counts as digits. Times are in the business time zone; when a tool result carries times_in, name that zone once in the message, like (CST)."""

MARKUP = {
    "bold": "*text* around one key label or figure, at most 2 spans per message",
    "list": "lines that start with '- ', at most 8 items",
    "break": "a blank line between topics",
}
MAX_BOLD = 2
MAX_LIST = 8

_EXTENSION = re.compile(r"\s*(?:;\s*ext=|,?\s*(?:ext\.?|extension|x)\s*)(\d{1,6})\s*$", re.IGNORECASE)
_TWO_DIGIT_CODES = frozenset({
    "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46", "47", "48", "49",
    "51", "52", "53", "54", "55", "56", "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84",
    "86", "90", "91", "92", "93", "94", "95", "98",
})
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _groups(digits):
    """Digits in threes; a trailing single digit joins the group before it (3, 3, 4)."""
    parts = [digits[i:i + 3] for i in range(0, len(digits), 3)]
    if len(parts) > 1 and len(parts[-1]) == 1:
        parts[-2:] = [parts[-2] + parts[-1]]
    return " ".join(parts)


def format_phone(number, *, full):
    """`+1 555 010 1234` in full, `…1234` (last four) otherwise; '' when there is no number."""
    if number is None or isinstance(number, bool):
        return ""
    text = str(number).strip()
    extension = ""
    match = _EXTENSION.search(text)
    if match:
        extension, text = match.group(1), text[:match.start()]
    digits = "".join(c for c in text if c.isdecimal())
    if not digits:
        return ""
    if not full:
        return "…" + digits[-4:]
    international = text.lstrip().startswith(("+", "00"))
    if text.lstrip().startswith("00"):
        digits = digits[2:]
    if not international and len(digits) == 10:
        digits = "1" + digits
        international = True
    if not international and len(digits) == 11 and digits.startswith("1"):
        international = True
    if not international:
        shown = text.strip()  # An extension, short code or local number: shown as dialled.
    elif digits.startswith("1") and len(digits) == 11:
        shown = f"+1 {digits[1:4]} {digits[4:7]} {digits[7:]}"
    else:
        size = 1 if digits[0] in "17" else 2 if digits[:2] in _TWO_DIGIT_CODES else 3
        shown = f"+{digits[:size]} {_groups(digits[size:])}".rstrip()
    return f"{shown} ext {extension}" if extension else shown


def _moment(value):
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        stamp = datetime.fromtimestamp(value, tz=timezone.utc)
    elif isinstance(value, str) and value.strip():
        stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError("no time")
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def format_time(dt, zone, *, now):
    """`14:32` today, `Mon 14:32` in the last week, `12 Nov 14:32` before that; '' when unusable."""
    try:
        local = _moment(dt).astimezone(zone)
        today = _moment(now).astimezone(zone).date()
    except (ValueError, TypeError, OverflowError, OSError):
        return ""
    clock = f"{local.hour:02d}:{local.minute:02d}"
    day = local.date()
    if day == today:
        return clock
    if today - timedelta(days=6) <= day < today:
        return f"{_WEEKDAYS[local.weekday()]} {clock}"
    year = "" if day.year == today.year else f" {day.year}"
    return f"{day.day} {_MONTHS[day.month - 1]}{year} {clock}"


def format_duration(seconds):
    """`45 s`, `2 min 10 s`, `1 h 05 min`; '' when the value is not a usable duration."""
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        return ""
    total = int(seconds + 0.5)
    if total < 60:
        return f"{total} s"
    if total < 3600:
        minutes, rest = divmod(total, 60)
        return f"{minutes} min {rest} s" if rest else f"{minutes} min"
    hours, rest = divmod(total, 3600)
    return f"{hours} h {rest // 60:02d} min"


def format_offset(ms):
    """A stage offset in milliseconds: `3.9 s` under a minute, then as a duration."""
    if type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0:
        return ""
    seconds = ms / 1000
    return f"{seconds:.1f} s" if seconds < 60 else format_duration(seconds)


def zone_label(zone, now=None):
    """The short name of a zone at `now` (CST, CET), or its key when it has none."""
    try:
        name = _moment(now or datetime.now(timezone.utc)).astimezone(zone).tzname()
    except (ValueError, TypeError, OverflowError, OSError):
        name = None
    return name or getattr(zone, "key", None) or "UTC"


# -- markup ---------------------------------------------------------------------------------
# Verbatim copies live in ava_agent/render.py and ava_bot/channels/markup.py (parity test).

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
