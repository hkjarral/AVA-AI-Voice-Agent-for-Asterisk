"""Derive exact, read-only technical display forms from the local CLI help column."""

import re
from . import ctl

# Protect settings already governed by a separate switch and result shape.
# The aliases are routed to the corresponding curated read by catalog.py.
CURATED_ALIASES = {
    "pjsip list contacts": "contacts",
    "pjsip list endpoints": "endpoints",
    "pjsip list registrations": "registrations",
}
# These commands expose credentials, credential material, saved values,
# complete private configuration, or channel variables.
PRIVATE_COMMANDS = frozenset("""
ari show outbound-websocket
ari show outbound-websockets
ari show user
ari show users
cli check permissions
cli show permissions
core show settings
database show
database get
dialplan show globals
dialplan show chanvar
http show status
iax2 show peer
iax2 show users
iax2 show provisioning
keys show
manager show user
manager show users
manager show settings
odbc show
pjsip show auth
pjsip show auths
pjsip list auth
pjsip list auths
sip show peer
sip show peers
sip show user
sip show users
sip show settings
sip show registry
sip show history
pjsip show history
voicemail show users
voicemail show mailbox
dundi show peer
ooh323 show user
ooh323 show peer
""".strip().splitlines())
SECRET_HELP = re.compile(r"(?i)\b(?:passwords?|secrets?|keys?|tokens?|credentials?)\b")
CONTROL_WORDS = frozenset("""
abort add begin clear create debug delete disable enable exec execute flush force get kill
like load modify off on originate qualify recalc recalculate refresh reload remove reset restart
send set start stop test unload update write
""".split())
LITERAL = re.compile(r"[a-z][a-z0-9_-]{0,31}")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
CHANNEL = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,15}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SELECTORS = {"dialplan show": NAME, "pjsip show endpoint": NAME, "core show channel": CHANNEL}
# Stock Asterisk advertises these commands without a placeholder. Also support
# help that explicitly spells out the single operand.
PLACEHOLDERS = {"dialplan show": {"<context>", "<ctx>"}, "pjsip show endpoint": {"<name>", "<endpoint>"},
                "core show channel": {"<channel>", "<id>"}}
COUNT = re.compile(r"([0-9]{1,7}) custom functions installed\.")
VERSION = re.compile(r"(?:Version|VERSION|FAX Version):\s*([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})")


def private_form(form):
    words = form.split()
    return any(" ".join(words[:n]) in PRIVATE_COMMANDS for n in range(1, len(words) + 1))


def _selector(form):
    base, _, value = form.rpartition(" ")
    if base in SELECTORS and SELECTORS[base].fullmatch(value) and ".." not in value:
        return base
    return None


def eligible(form):
    from . import catalog
    if type(form) is not str or not 2 <= len(form) <= 128 or private_form(form.lower()):
        return False
    if _selector(form):
        return True
    if any(form == base or form.startswith(base + " ") for base in SELECTORS) or form in CURATED_ALIASES or form == "pjsip show registrations":
        return False
    # These families have their own bounded operand grammar and permissions.
    reserved = ("queue show", "module show", "core show codecs", "core show applications", "core show application",
                "pjsip show registrations", "pjsip show registration", "pjsip list registrations",
                "core show taskprocessor", "core show taskprocessors")
    if any(form == prefix or form.startswith(prefix + " ") for prefix in reserved):
        return False
    if any(command.value == form for command in catalog.COMMANDS.values()):
        return False
    words = form.split(" ")
    if form == "parkedcalls":
        return True
    if not 2 <= len(words) <= 7 or not all(LITERAL.fullmatch(word) for word in words):
        return False
    if CONTROL_WORDS.intersection(words) or SECRET_HELP.search(form):
        return False
    # Match the display verb in its native command position. Multiword families
    # ending in show/list occur in stock help (for example, dialplan locks show).
    return words[1] in {"show", "list"} or words[-1] in {"show", "list"}


def needs_call_read(form):
    if type(form) is not str:
        return False
    words = form.split()
    return bool(set(words) & {"channel", "channels", "channelstats", "calls", "parkedcalls",
                              "confbridge", "meetme", "bridge", "parking", "inuse", "agent"}
                or form.startswith(("pjsip show endpoint ", "cdr show active", "fax show session")))


def expansions(grammar):
    """Expand literal choices. Only the three reviewed operands take user input."""
    if len(grammar) > 128:
        return set()
    words = grammar.split()
    if not 1 <= len(words) <= 7:
        return set()
    for base, placeholders in PLACEHOLDERS.items():
        if grammar in {base, *(base + " " + item for item in placeholders)}:
            return {base}
    candidates = [()]
    for word in words:
        if word.startswith("[") and word.endswith("]"):
            options = ["", *word[1:-1].split("|")]
        elif word.startswith("{") and word.endswith("}"):
            options = word[1:-1].split("|")
        else:
            options = [word]
        if len(options) > 8 or len(options) * len(candidates) > 32:
            return set()
        if any(option and not LITERAL.fullmatch(option) for option in options):
            return set()
        candidates = [(*prefix, option) if option else prefix for prefix in candidates for option in options]
    return {text for words in candidates if eligible(text := " ".join(words))}


class NotAdvertised(ValueError):
    pass


def forms(help_text):
    if type(help_text) is not str or len(help_text) > 256_000:
        raise ctl.UnrecognisedOutput()
    lines = strip_terminal(help_text).splitlines()
    if len(lines) > 2048:
        raise ctl.UnrecognisedOutput()
    admitted, denied = set(), set()
    for line in lines:
        grammar, sep, description = line.partition(" -- ")
        if not sep:
            continue
        candidates = expansions(grammar.strip())
        denied.update(candidates & admitted)
        if SECRET_HELP.search(description):
            denied.update(candidates)
        admitted.update(candidates)
    return admitted - denied


class AdvertisedForm(str):
    """An exact command bound to this request's current help on the same socket."""
    def __new__(cls, form, help_text):
        if not eligible(form) or (_selector(form) or form) not in forms(help_text):
            raise NotAdvertised("display_not_advertised")
        return super().__new__(cls, form)


def authorize(form, help_text):
    return AdvertisedForm(form, help_text)



LOG_LEVEL = re.compile(r"PJPROJECT log level is ([0-6])[.]?(?: \(default\))?\.?", re.I | re.ASCII)
CIPHER = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,89}")


MAX_OUTPUT = 8192


def strip_terminal(text):
    """Remove terminal control strings, including 8-bit CSI/OSC, before parsing."""
    if not isinstance(text, str):
        raise ctl.UnrecognisedOutput()
    text = re.sub(r"(?:\x1b\]|\x9d).*?(?:\x07|\x1b\\|\x9c|$)", "", text, flags=re.S)
    text = re.sub(r"(?:\x1b[P^_X]|[\x90\x98\x9e\x9f]).*?(?:\x1b\\|\x9c|$)", "", text, flags=re.S)
    text = re.sub(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"\x1b[ -/]*[@-~]", "", text)
    return "".join(c for c in text if c in "\n\t" or ord(c) >= 32 and not 127 <= ord(c) <= 159)


def _mask_sets(line):
    """Hide the whole Set value, including nested/quoted parentheses and suffixes."""
    pattern = re.compile(r"\bSet\(\s*(?:[A-Za-z0-9_]+(?:\([^=\r\n]*?\))?|\$\{[^}=]*\})\s*=", re.I)
    result, offset = [], 0
    while match := pattern.search(line, offset):
        result.append(line[offset:match.end()])
        depth, quote, escaped, end = 1, None, False, len(line)
        for index in range(match.end(),len(line)):
            char = line[index]
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif quote:
                if char == quote:
                    quote = None
            elif char in ("'", '"'):
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        result.append("[hidden]")
        offset = end
        if end == len(line):
            break
        # Include this close; continue looking beyond it for additional Set calls.
        result.append(line[end])
        offset += 1
    result.append(line[offset:])
    return "".join(result)


def _sanitize(text, *, named_endpoint):
    text = strip_terminal(text)
    text = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", "[hidden private key]", text, flags=re.S)
    lines = text.splitlines()
    safe = []
    variables = False
    auth_block = False
    section = r"(?:InAuth|OutAuth)" if named_endpoint else r"(?:authentication|auth|InAuth|OutAuth)"
    for line in lines:
        # Channel variable values and endpoint authentication sections are never data.
        if re.match(r"\s*(?:--\s*)?(?:(?:channel|CDR)\s+)?variables\s*(?::|--|$)", line, re.I):
            variables = True
        if variables:
            continue
        # In the named endpoint's parameter table, auth and outbound_auth are
        # scalar references. InAuth/OutAuth are sections with continuation rows.
        if re.match(r"\s*" + section + r"\s*:", line, re.I):
            auth_block = True
        if auth_block:
            # A new labelled section terminates an authentication section.
            if re.match(r"\s*(?:Endpoint|Aor|Contact|Transport|Identify|Match)\s*:", line, re.I):
                auth_block = False
            else:
                continue
        if named_endpoint:
            match = re.match(r"(\s*(?:auth|authentication|inbound_auth|outbound_auth)\s*[:=]\s*).*", line, re.I)
            if match:
                safe.append(match.group(1) + "[hidden]")
                continue
        if re.search(r"(?:^|\s)(?:InAuth|OutAuth|inbound_auth|outbound_auth|auth_type|username)\s*[:=]", line, re.I):
            continue
        # Configuration objects may be printed as JSON with quoted property names.
        if re.search(r"""["'](?:[\w.-]*(?:password|passwd|secret|token|api[_-]?key|authorization|credential)[\w.-]*|key)["']\s*:""", line, re.I):
            safe.append("[private field hidden]")
            continue
        # The operational application and variable name remain useful; value is private.
        line = _mask_sets(line)
        line = re.sub(r"[a-z][a-z0-9+.-]*://[^\s/@]+(?::[^\s/@]*)?@[^\s]+", "[hidden URL]", line, flags=re.I)
        # A labelled credential consumes the rest of its line, including spaced/quoted values.
        parts = re.split(r"(\bSet\([^)]*\))", line, flags=re.I)
        for index in range(0,len(parts),2):
            parts[index] = re.sub(r"((?:[\w.-]*(?:password|passwd|secret|token|api_key|private_key|credential|authorization)[\w.-]*|key)\s*[:=]\s*).*", r"\1[hidden]", parts[index], flags=re.I)
        line = "".join(parts)
        line = re.sub(r"\b(?:sk|rk|pk)-(?:[A-Za-z0-9_-]{16,})\b", "[hidden]", line)
        line = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b", "[hidden]", line)
        line = re.sub(r"(?<![\w])[0-9a-f]{24,}(?![\w])", "[hidden]", line, flags=re.I)
        line = re.sub(r"(?<![\w])[A-Za-z0-9+/]{32,}={0,2}(?![\w])", "[hidden]", line)
        line = re.sub(r"(?<![\w])\+?[0-9](?:[ .()-]*[0-9]){6,}(?![\w])", "[hidden]", line)
        if line.strip():
            safe.append(line.rstrip())
    return safe


def _bounded_lines(lines):
    selected, size = [], 0
    for line in lines:
        addition = len(line.encode("utf-8")) + bool(selected)
        if size + addition > MAX_OUTPUT:
            return selected, True
        selected.append(line)
        size += addition
    return selected, False


def project(form, text):
    if not eligible(form) or not isinstance(text, str):
        raise ctl.UnrecognisedOutput()
    try:
        if len(text.encode("utf-8")) > 65536 or len(text.splitlines()) > 1024:
            raise ctl.UnrecognisedOutput()
        clean = _sanitize(text, named_endpoint=form.startswith("pjsip show endpoint "))
        lines, truncated = _bounded_lines(clean)
    except (UnicodeError, ValueError):
        raise ctl.UnrecognisedOutput()
    if not lines or any(line.strip().lower().startswith(("no such command", "usage:", "unable to ", "command '", "error:")) for line in lines):
        raise ctl.UnrecognisedOutput()
    stripped = [line.strip() for line in lines]
    measurement, value = "output_lines", len(lines)
    # Only fully retained recognized layouts support typed measurements.
    if not truncated:
        if stripped == ["No objects found."]:
            measurement, value = "empty", 0
        elif form in {"core show channels", "core show channels verbose"}:
            counts = [m for line in stripped if (m := re.fullmatch(r"([0-9]{1,6}) active channels?", line))]
            calls = [m for line in stripped if (m := re.fullmatch(r"([0-9]{1,6}) active calls?", line))]
            if len(counts) == len(calls) == 1 and int(calls[0][1]) <= int(counts[0][1]):
                measurement, value = "active_channels", int(counts[0][1])
        elif form == "core show functions" and stripped[0] == "Installed Custom Functions:" and COUNT.fullmatch(stripped[-1]):
            measurement, value = "functions", int(COUNT.fullmatch(stripped[-1])[1])
        elif form == "fax show stats" and stripped[0] == "FAX Statistics:":
            matches = [m for line in stripped if (m := re.fullmatch(r"Failed FAXes\s*:\s*([0-9]{1,7})",line))]
            if len(matches) == 1:
                measurement, value = "failed_faxes", int(matches[0][1])
        elif form == "pjproject show log level" and len(stripped) == 1 and (match := LOG_LEVEL.fullmatch(stripped[0])):
            measurement, value = "log_level", int(match[1])
        elif form.endswith(" version") and len(stripped) == 1 and (match := VERSION.fullmatch(stripped[0])):
            measurement, value = "version", match[1]
        elif form == "calendar show types" and re.fullmatch(r"Type\s+Description",stripped[0]) and len(stripped)<=513:
            rows = [re.fullmatch(r"([A-Za-z][A-Za-z0-9_-]{0,39})\s+[^\r\n]{1,200}",line) for line in stripped[1:]]
            if all(rows) and len({r[1] for r in rows}) == len(rows):
                measurement, value = "calendar_types", len(rows)
        elif form == "pjsip list ciphers" and len(stripped)==1 and stripped[0].lower().startswith("available ciphers:"):
            entries = [v.strip() for v in stripped[0][len("available ciphers:"):].split(",")]
            if len(entries)<=512 and len(entries)==len(set(entries)) and all(CIPHER.fullmatch(v) for v in entries):
                measurement, value = "listed_ciphers", len(entries)
    output = "\n".join(lines)
    return {"measurement":measurement,"value":value,"output":output,"detail":output,"truncated":truncated,"sanitized":True}


def validate(form, data, *, raw):
    if (type(data) is not dict or set(data)!={"measurement","value","output","detail","truncated","sanitized"}
            or type(raw) is not bool or type(data["truncated"]) is not bool or data["sanitized"] is not True
            or type(data["output"]) is not str or len(data["output"].encode("utf-8"))>MAX_OUTPUT):
        raise ctl.UnrecognisedOutput()
    expected = project(form,data["output"])
    if data["output"] != expected["output"] or data["detail"] not in (None,data["output"]):
        raise ctl.UnrecognisedOutput()
    if data["truncated"]:
        # Original withheld tail is unknowable to Admin; only the retained rows count.
        expected.update(measurement="output_lines",value=len(data["output"].splitlines()))
    if type(data["value"]) is not type(expected["value"]) or data["measurement"]!=expected["measurement"] or data["value"]!=expected["value"]:
        raise ctl.UnrecognisedOutput()
    return {**data,"detail":data["output"] if raw else None}
