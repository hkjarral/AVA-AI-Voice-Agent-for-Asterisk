"""Derive exact, read-only technical display forms from the local CLI help column."""

import re
from . import ctl

# These are stock technical display families. An untrusted module cannot add
# a new verb, a caller-selected argument, or a new family through its help.
FAMILIES = frozenset("""
calendar cdr cel core digium_phones fax g729 geoloc iax2 indication pjproject pjsip
prometheus rtp siren7 siren14 stun transcoder udptl
""".split())
# Keep curated operations on their own opt-ins and permission paths. Never
# reinterpret a named/filtered form as a help-derived technical display.
CURATED_PREFIXES = (
    "core show application", "core show applications", "core show calls", "core show channels", "core show channeltype",
    "core show codecs", "core show codec", "core show channeltypes", "core show taskprocessors", "core show file formats", "core show image formats", "core show taskprocessor",
    "core show uptime", "core show version", "pjsip show version",
)
PRIVATE_FAMILIES = frozenset("ari cli database dialplan http keys logger manager odbc sip voicemail".split())
PRIVATE_WORDS = frozenset("""
acl active aor aors app apps auth auths authentication buddies buildopts cache calendar calendars
channel channels channelstats callnumber client clients config connected connections contact contacts
device devices domain domains endpoint endpoints entityid eprofile eprofiles eventq globals
function firmware hanguphandlers help hint hints history hostid identifies identify licenses line lines location
locations log_mappings mailbox mappings metrics monitors netstats outbound_websockets peer peers
permissions precache profile profiles provisioning registry registration registrations requests
scheduled_tasks secret secrets session sessions settings sounds sound subscriptions subscription
sysinfo thread threads tn tns topic topics transport transports unidentified_requests user users
""".split())
CONTROL_WORDS = frozenset("""
abort add begin clear create debug delete disable enable exec execute flush force get kill
like load modify off on originate qualify recalc recalculate refresh reload remove reset restart
send set start stop test unload update write
""".split())
FORM = re.compile(r"[a-z][a-z0-9_]*(?: [a-z][a-z0-9_]*){2,4}")
COUNT = re.compile(r"([0-9]{1,7}) custom functions installed\.")
VERSION = re.compile(r"(?:Version|VERSION|FAX Version):\s*([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})")


def eligible(form):
    if type(form) is not str or len(form) > 90 or not FORM.fullmatch(form):
        return False
    family, verb, *subject = form.split()
    if family in PRIVATE_FAMILIES or PRIVATE_WORDS.intersection(subject):
        return False
    if form in {"stun show status", "prometheus show status", "cdr show status", "cel show status"}:
        return False  # These status listings can describe local hosts, accounts or storage.
    if any(form == prefix or form.startswith(prefix + " ") for prefix in CURATED_PREFIXES):
        return False
    return family in FAMILIES and verb in {"show", "list"} and not CONTROL_WORDS.intersection(subject)


def expansions(grammar):
    """Expand only literal words and bounded installed choices; never take a selector."""
    if len(grammar) > 128:
        return ()
    words = grammar.split()
    if not 3 <= len(words) <= 6:
        return ()
    candidates = [()]
    for word in words:
        if word.startswith("[") and word.endswith("]"):
            options = ["", *word[1:-1].split("|")]
        elif word.startswith("{") and word.endswith("}"):
            options = word[1:-1].split("|")
        else:
            options = [word]
        if len(options) > 8 or len(options) * len(candidates) > 32:
            return ()
        if any(option and not re.fullmatch(r"[a-z][a-z0-9_]{0,28}", option) for option in options):
            return ()
        candidates = [(*prefix, option) if option else prefix for prefix in candidates for option in options]
    return {" ".join(words) for words in candidates if eligible(" ".join(words))}


class NotAdvertised(ValueError):
    pass


def forms(help_text):
    if not isinstance(help_text, str) or len(help_text) > 256_000:
        raise ctl.UnrecognisedOutput()
    lines = help_text.splitlines()
    if len(lines) > 2048:
        raise ctl.UnrecognisedOutput()
    admitted, repeated = set(), set()
    for line in lines:
        grammar, sep, _ = line.partition(" -- ")
        if not sep:
            continue
        for command in expansions(grammar.strip()):
            if command in admitted:
                repeated.add(command)
            admitted.add(command)
    return admitted - repeated


class AdvertisedForm(str):
    """A literal resolved against the current helper invocation's own help response."""
    def __new__(cls, form, help_text):
        if not eligible(form) or form not in forms(help_text):
            raise NotAdvertised("display_not_advertised")
        return super().__new__(cls, form)


def authorize(form, help_text):
    return AdvertisedForm(form, help_text)


# Only complete, public formatter lines may leave the socket helper. Never
# export a substring of an unrecognised line; it may contain a secret or caller.
PUBLIC_HEADERS = {
    "core show translation": "Translation times between formats (in microseconds) for one second of data",
    "core show switches": "-= Registered Asterisk Alternative Switches =-",
    "core show warranty": "NO WARRANTY",
    "core show license": "it under the terms of the GNU General Public License version 2 as",
}


MEASUREMENT_FORMS = {
    "functions": "core show functions",
    "failed_faxes": "fax show stats",
    "log_level": "pjproject show log level",
    "listed_ciphers": "pjsip list ciphers",
    "calendar_types": "calendar show types",
}
LOG_LEVEL = re.compile(r"PJPROJECT log level is ([0-6])[.]?(?: \(default\))?\.?", re.I | re.ASCII)
CIPHER = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,89}")


def evidence(measurement, value):
    if measurement == "version":
        if type(value) is str and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}", value):
            return "Version: " + value
    if type(value) is int and 0 <= value <= 9_999_999:
        if measurement == "functions":
            return f"{value} custom functions installed."
        if measurement == "failed_faxes":
            return f"Failed FAXes: {value}"
        if measurement == "log_level" and value <= 6:
            return f"PJPROJECT log level is {value}"
        if measurement in {"calendar_types", "listed_ciphers"} and value <= 512:
            return None
        if measurement == "empty" and value == 0:
            return "No objects found."
        if measurement == "output_lines" and 1 <= value <= 1024:
            return None
    raise ctl.UnrecognisedOutput()


def project(form, text):
    if not eligible(form) or not isinstance(text, str) or len(text.encode()) > 65536:
        raise ctl.UnrecognisedOutput()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > 1024 or any(ord(ch)<32 and ch not in "\r\n\t" or ord(ch)==127 for ch in text):
        raise ctl.UnrecognisedOutput()
    if any(line.lower().startswith(("no such command", "usage:", "unable to ", "command '", "error:")) for line in lines):
        raise ctl.UnrecognisedOutput()
    measurement = "output_lines"
    value = len(lines)
    if lines == ["No objects found."]:
        measurement, value = "empty", 0
    elif form == "core show functions":
        matches = [match for line in lines if (match := COUNT.fullmatch(line))]
        if len(matches) != 1 or not COUNT.fullmatch(lines[-1]) or lines[0] != "Installed Custom Functions:":
            raise ctl.UnrecognisedOutput()
        measurement, value = "functions", int(matches[0][1])
    elif form == "fax show stats":
        matches = [m for line in lines if (m := re.fullmatch(r"Failed FAXes\s*:\s*([0-9]{1,7})", line))]
        if lines[0] != "FAX Statistics:" or len(matches) != 1:
            raise ctl.UnrecognisedOutput()
        measurement, value = "failed_faxes", int(matches[0][1])
    elif form == "pjproject show log level":
        match = LOG_LEVEL.fullmatch(lines[0]) if len(lines) == 1 else None
        if not match:
            raise ctl.UnrecognisedOutput()
        measurement, value = "log_level", int(match[1])
    elif form == "calendar show types":
        if not re.fullmatch(r"Type\s+Description", lines[0]) or len(lines)>513:
            raise ctl.UnrecognisedOutput()
        rows = [re.fullmatch(r"([A-Za-z][A-Za-z0-9_-]{0,39})\s+[^\r\n]{1,200}", line) for line in lines[1:]]
        if any(row is None for row in rows) or len({row[1] for row in rows}) != len(rows):
            raise ctl.UnrecognisedOutput()
        measurement, value = "calendar_types", len(rows)
    elif form == "pjsip list ciphers":
        prefix = "available ciphers:"
        if len(lines) != 1 or not lines[0].lower().startswith(prefix):
            raise ctl.UnrecognisedOutput()
        entries = [v.strip() for v in lines[0][len(prefix):].split(",")]
        if len(entries)>512 or len(entries)!=len(set(entries)) or not all(CIPHER.fullmatch(v) for v in entries):
            raise ctl.UnrecognisedOutput()
        measurement, value = "listed_ciphers", len(entries)
    elif form.endswith(" version") and len(lines) == 1 and (match := VERSION.fullmatch(lines[0])):
        measurement, value = "version", match[1]
    detail = evidence(measurement, value)
    if measurement == "output_lines":
        header = PUBLIC_HEADERS.get(form)
        detail = header if header in lines else None
    elif measurement == "failed_faxes":
        detail = matches[0][0]
    elif measurement in {"version", "log_level"}:
        detail = lines[0]
    return {"measurement": measurement, "value": value, "detail": detail}


def validate(form, data, *, raw):
    if type(data) is not dict or set(data) != {"measurement", "value", "detail"} or type(raw) is not bool or not eligible(form):
        raise ctl.UnrecognisedOutput()
    measurement = data["measurement"]
    if type(measurement) is not str or MEASUREMENT_FORMS.get(measurement, form) != form:
        raise ctl.UnrecognisedOutput()
    if measurement == "version" and not form.endswith(" version"):
        raise ctl.UnrecognisedOutput()
    detail = evidence(measurement, data["value"])
    excerpt = data["detail"]
    if excerpt is not None and (type(excerpt) is not str or len(excerpt) > 100):
        raise ctl.UnrecognisedOutput()
    if measurement == "output_lines":
        valid = excerpt is None or excerpt == PUBLIC_HEADERS.get(form)
    elif measurement == "failed_faxes":
        valid = bool(excerpt and re.fullmatch(r"Failed FAXes[ ]*:[ ]*" + str(data["value"]), excerpt))
    elif measurement == "log_level":
        match = LOG_LEVEL.fullmatch(excerpt) if excerpt else None
        valid = match is not None and int(match[1]) == data["value"]
    elif measurement == "version":
        match = VERSION.fullmatch(excerpt) if excerpt else None
        valid = match is not None and match[1] == data["value"]
    else:
        valid = excerpt == detail
    if not valid:
        raise ctl.UnrecognisedOutput()
    return {**data, "detail": excerpt if raw else None}
