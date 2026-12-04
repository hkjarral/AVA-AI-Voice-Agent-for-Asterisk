"""Typed collection pages: complete items, source-field counts and opaque offsets."""
import hashlib
import json

from pydantic import BaseModel


class PageInfo(BaseModel):
    field: str
    start: int
    returned: int
    total: int
    totals: dict[str, int]
    source_version: str


PAGE_FIELDS = {f'page_info.{name}': 'business' for name in ('field', 'start', 'returned', 'total', 'source_version')}
PAGE_FIELDS.update({'page_info.totals{}': 'business', 'next_cursor': 'business'})


def encode_offset(offset):
    # Letters avoid treating an otherwise opaque cursor as a telephone number
    # during the existing output redaction pass. The numeric start is in PageInfo.
    if type(offset) is not int or offset < 0:
        raise ValueError('Invalid page offset')
    value = ''
    while True:
        offset, digit = divmod(offset, 26)
        value = chr(ord('a') + digit) + value
        if not offset:
            return value


def decode_offset(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 7 or any(not 'a' <= char <= 'z' for char in value):
        raise ValueError('Invalid page cursor')
    offset = 0
    for char in value:
        offset = offset * 26 + ord(char) - ord('a')
    if offset > 50 * (10**7 - 1):
        raise ValueError('Invalid page cursor')
    return offset


class SourceChanged(Exception):
    """The continuation no longer identifies this authorized source and query."""


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    # A non-secret 96-bit change detector. Letters keep redaction from treating
    # this opaque continuation as a telephone number or a credential value.
    return hashlib.sha256(encoded.encode()).hexdigest()[:24].translate(str.maketrans('0123456789', 'ghijklmnop'))


def cursor_for(field, offset, source_version=None):
    value = field + ':' + encode_offset(offset)
    return value + ':' + _digest([source_version, offset]) if source_version is not None else value


def position(cursor, field, fields):
    if cursor is None:
        return field, 0
    parts = cursor.split(':')
    if (len(parts) != 3 or parts[0] not in fields or field is not None and parts[0] != field
            or len(parts[2]) != 24 or any(not 'a' <= char <= 'p' for char in parts[2])):
        raise ValueError('Use this field\'s next_cursor')
    return parts[0], decode_offset(parts[1])


def field_page(data, fields, *, actor, resource, query, field=None, cursor=None, limit=50, force=False, context_fields=()):
    """Retain the original small shape, otherwise page one explicitly named field.

    With no field selection, next_cursor traverses all collections in their
    declared order. Counts describe the complete source, never only this page.
    """
    name, start = position(cursor, field, fields)
    totals = {key: len(data[key]) for key in fields}
    if not force and name is None and sum(totals.values()) <= limit:
        return data
    if name is None:
        name = next((key for key in fields if totals[key]), fields[0])
    from assistant.redaction import redact_for
    envelope = {'data': {key: data[key] for key in (*fields, *context_fields)}}
    safe = redact_for(actor, envelope, source=envelope)['data']
    source = _digest([resource, query, {key: list(value.items()) if isinstance(value, dict) else value
                                      for key, value in safe.items()}])
    def version(key):
        return _digest([source, key])
    current_version = version(name)
    if cursor is not None and cursor != cursor_for(name, start, current_version):
        raise SourceChanged()
    collection = data[name]
    rows = (dict(list(collection.items())[start:start + limit]) if isinstance(collection, dict)
            else collection[start:start + limit])
    end = start + len(rows)
    if end < totals[name]:
        following = cursor_for(name, end, current_version)
    elif field is None:
        rest = fields[fields.index(name) + 1:]
        following = next((cursor_for(key, 0, version(key)) for key in rest if totals[key]), None)
    else:
        following = None
    return {**data, **{key: rows if key == name else ({} if isinstance(data[key], dict) else []) for key in fields},
            'page_info': {'field': name, 'start': start, 'returned': len(rows),
                          'total': totals[name], 'totals': totals, 'source_version': current_version}, 'next_cursor': following}
