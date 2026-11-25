"""Apply call-content grants and the Admin secret/support policies to tool results."""
import json
import re
from uuid import uuid4

from api import support
from services.credential_spans import credential_spans, private_name
from services.yaml_secrets import credential_literals, field_classification, url_origin

from assistant.registry import Principal


_REDACTED = '[REDACTED]'
_IDENTITY = '[IDENTITY_REDACTED]'
_TRANSCRIPTS = {'transcript', 'transcripts', 'conversation_history', 'conversation_transcript'}
_PHONE_KEYS = {'phone', 'telephone', 'caller_number', 'called_number', 'phone_number', 'contact_number',
              'caller_phone', 'caller_phone_number', 'destination_number', 'callee_number', 'caller', 'callee',
              'phone_number_e164', 'dialed_number', 'dialled_number', 'from_number', 'to_number', 'ani', 'dnis', 'transfer_number', 'transfer_destination', 'destination_phone', 'callback_number'}
_PERSON_KEYS = {'caller_name', 'customer_name', 'contact_name', 'patient_name', 'first_name', 'last_name',
                'caller_id_name', 'callee_name', 'recipient_name', 'full_name', 'street_address', 'home_address', 'postal_address', 'email', 'email_address'}
_AUTH = re.compile(r'\b(?:Bearer|Basic|ApiKey|Token)[ \t]+([^\s"\'<>;,}]+)', re.I)
_PEM = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)', re.S)
_URL = re.compile(r'\b[a-z][a-z0-9+.-]*://[^\s<>"\']+', re.I)
_PHONE = r'\+?(?:\(\d{1,4}\)|\d)[\d() .-]{3,}\d'
_UUID = r'(?<![0-9a-fA-F])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F])'
_NUMBERS = re.compile('|'.join('(?P<'+tag+'>'+pattern+')' for tag, pattern in (
    ('date', support._DATETIME_RE.pattern), ('uuid', _UUID), ('id', support._CALL_ID_RE.pattern),
    ('ip', support._IPV4_RE.pattern), ('phone', _PHONE))))
_PHONE_FIELD = re.compile(r'\+?[\d ().-]+')
_SNAKE = re.compile(r'(?<=[a-z0-9])(?=[A-Z])')


def _name(key):
    return _SNAKE.sub('_', key).lower().replace('-', '_')


_IDENTIFIER_KEYS = {
    "id", "rev", "slug", "agent_slug", "reference", "next_after", "next_before",
    "provider", "provider_name", "pipeline", "pipeline_name", "context", "context_name",
    "routing_method", "audio_profile", "voice", "stack", "section", "failing_stage",
}
_NUMERIC_KEYS = {
    "duration_seconds", "total_turns", "avg_turn_latency_ms", "window_hours", "total", "completed",
    "failed", "transferred", "avg_duration_seconds", "active_calls", "at_ms", "samples", "median_ms",
    "p95_ms", "turns_from", "turns_total", "next_turn", "omitted", "original_length",
}
_FLAG_KEYS = {
    "found", "available", "legacy", "revisions_available", "ready", "is_default", "is_active",
    "has_secret_change", "truncated", "sanitized",
}


def field_kind(path):
    """Classify the actual field. Unstructured log/diff content stays free text."""
    key = _name(str(path[-1])) if path else ""
    if (key in _PHONE_KEYS or key.endswith(("_phone", "_phone_number"))
            or key == "destination" and any(part in ("transfer", "transfers") for part in path)):
        return "phone"
    if path and path[0] == "passages":
        return "text"  # Note headings, paths and source labels are operator-authored prose.
    if path == ("content_hash",):
        return "identifier"
    if path in {("version",), ("count",), ("answered",), ("answer_unknown",)}:
        return "value"
    if key == "subject" and path[0] == "alerts":
        return "identifier"
    if path and path[0] == "data" and key in {"extension", "trunkid", "grpnum", "tech", "disabled", "strategy", "members"}:
        return "identifier"
    if path and path[0] == "data" and key in {"count", "member_count", "directory_exists", "configured"}:
        return "value"
    if key in _IDENTIFIER_KEYS or key.endswith("_id"):
        return "identifier"
    if key == "name" and any(part in ("components", "providers", "stages") for part in path):
        return "identifier"
    if len(path) == 2 and path[0] == "data" and key in {
        "uptime_seconds", "reload_seconds", "active_channels", "calls_processed", "use_count",
        "observed_queues", "queued_callers", "observed_members", "observed_endpoints",
        "unavailable_endpoints", "observed_contacts", "available_contacts", "inventory_complete",
        "schema_version", "in_use_endpoints", "not_in_use_endpoints", "listed_contacts", "nonqualified_contacts", "unavailable_contacts", "max_active_calls",
        "observed_bridges", "observed_bridge_member_channels", "observed_bridge_technologies", "observed_suspended_technologies", "reported_taskprocessors", "queued_tasks", "nonempty_queues", "largest_current_queue", "historical_max_depth", "processed_tasks", "reported_alerted_subsystems", "observed_registrations", "registered_registrations", "unregistered_registrations", "rejected_registrations", "stopped_registrations", "observed_modules", "registered_applications", "running_modules", "not_running_modules", "observed_codecs", "audio_codecs", "video_codecs", "image_codecs", "text_codecs", "registered_channeltypes", "registered_file_formats", "registered_image_formats"
    }:
        return "value"
    if key in _NUMERIC_KEYS or key in _FLAG_KEYS:
        return "value"
    return "text"


def _private_field(path):
    key = _name(str(path[-1])) if path else ''
    return (private_name(key) or key in {'pin', 'passcode', 'pin_code', 'otp'} or
            field_classification(path) in {'credential', 'stored URL'} or support._sensitive_key(key))


def _mask_number(value, allow):
    digits = ''.join(c for c in str(value) if c.isdecimal())
    if not digits or not _PHONE_FIELD.fullmatch(str(value)):
        return _IDENTITY
    if allow:
        return value
    return '••••' + (digits[-4:] if len(digits) > 4 else '')


def _identity_field(path):
    key = _name(str(path[-1])) if path else ''
    return key in _PERSON_KEYS or (key == 'name' and any(
        isinstance(part, str) and _name(part) in {'caller', 'customer', 'contact', 'contacts', 'patient', 'recipient'}
        for part in path[:-1]
    ))


def _private_binding(record):
    for key in ('name', 'key', 'field', 'path', 'env_name', 'setting'):
        label = record.get(key)
        if isinstance(label, str) and private_name(_name(label.rsplit('.', 1)[-1])):
            return True
    return False


def _embedded(text):
    if isinstance(text, str) and text.lstrip().startswith(('{', '[')):
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if isinstance(parsed, (dict, list)):
            return parsed
    return None


def _collect_literals(value, path, private, out):
    hidden = private or _private_field(path) or _identity_field(path)
    if isinstance(value, dict):
        binding = _private_binding(value)
        for name, child in value.items():
            private_value = binding and name in {'value', 'before', 'after', 'current', 'expected'}
            _collect_literals(child, (*path, name), hidden or private_value, out)
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _collect_literals(child, (*path, index), hidden, out)
    elif hidden and type(value) is int:
        out.add(str(value))
    elif isinstance(value, str):
        if hidden and value.strip():
            out.add(value)
        for start, end in credential_spans(value, template=True):
            out.add(value[start:end])
        out.update(m.group(1) for m in _AUTH.finditer(value))
        embedded = _embedded(value)
        if embedded is not None:
            _collect_literals(embedded, path, hidden, out)


def redact_for(principal: Principal, value, *, source=None, field_prefix=()):
    """Sanitize field names and values, including reflected values from private fields."""
    allow = principal.has('calls.content')
    source = value if source is None else source
    literals = credential_literals(value)
    _collect_literals(value, (), False, literals)
    if source is not value:
        literals.update(credential_literals(source))
        _collect_literals(source, (), False, literals)
    # Escape literals so a user-supplied value cannot introduce a regex. Longer
    # matches win when one credential (or a caller's first name) prefixes another.
    needles = sorted((item for item in literals if item), key=len, reverse=True)
    # Single-character values match whole words; e.g. a one-letter name cannot
    # blank unrelated words throughout an otherwise public diagnostic.
    alternatives = [re.escape(item) if len(item) >= 4 else r'(?<!\w)' + re.escape(item) + r'(?!\w)' for item in needles]
    reflected = re.compile('|'.join(alternatives), re.I) if alternatives else None

    def scrub_text(text, *, identifier=False):
        if reflected:
            text = reflected.sub(_REDACTED, text)
        text = _PEM.sub(_REDACTED, text)
        text = _URL.sub(lambda m: url_origin(m.group()) or _REDACTED, text)
        text = _AUTH.sub(lambda m: m.group().replace(m[1], _REDACTED), text)
        for start, end in reversed(credential_spans(text, template=True)):
            text = text[:start] + _REDACTED + text[end:]
        if identifier and re.fullmatch(r"[\w.:/+-]{1,256}", text):
            # Credential, identity, URL and email rules still apply to identifiers.
            return support.sanitize_text(text, mask_phones=False)
        protected = {}
        prefix = '__' + uuid4().hex + '_'

        def number(match):
            raw = match.group()
            if match.lastgroup == 'phone' and sum(c.isdecimal() for c in raw) >= 7:
                safe = _mask_number(raw, allow)
            else:
                safe = raw
            marker = prefix + str(len(protected)) + '__'
            protected[marker] = safe
            return marker

        safe = support.sanitize_value(_NUMBERS.sub(number, text))
        for marker, replacement in protected.items():
            safe = safe.replace(marker, replacement)
        return safe

    def visit(item, path):
        key = _name(str(path[-1])) if path else ''
        if item is None:
            return None
        if key == 'has_secret_change' and type(item) is bool:
            return item
        if isinstance(item, dict) and len(item) == 1 and item.get('secret') is True:
            return {'secret': True}
        if _private_field(path) or (type(item) is int and str(item) in literals):
            return _REDACTED
        if field_kind(path) == 'phone' and not isinstance(item, (dict,list,tuple)):
            if reflected and reflected.search(str(item)):
                return _REDACTED
            return _mask_number(item, allow)
        if _identity_field(path) or support._identity_key(key):
            return _IDENTITY
        if isinstance(item, dict):
            result = {}
            binding = _private_binding(item)
            for name, child in item.items():
                if not allow and _name(name) in _TRANSCRIPTS:
                    continue
                safe_name = scrub_text(name)
                if binding and name in {'value', 'before', 'after', 'current', 'expected'}:
                    result[safe_name] = _REDACTED
                else:
                    result[safe_name] = visit(child, (*path, name))
            return result
        if isinstance(item, (list, tuple)):
            return [visit(child, (*path, i)) for i, child in enumerate(item)]
        if isinstance(item, str):
            # Embedded JSON in log messages needs the same nested key/value
            # policy, including lists and the caller's transcript grant.
            embedded = _embedded(item)
            if embedded is not None:
                return json.dumps(visit(embedded, path), ensure_ascii=False)
            return scrub_text(item, identifier=field_kind((*field_prefix, *path)) == 'identifier')
        if isinstance(item, int) and not isinstance(item, bool) and path and isinstance(path[-1], int) and 10**9 <= item < 10**15:
            return _mask_number(item, allow)
        return support.sanitize_value(item, key)

    return visit(value, ())
