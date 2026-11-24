"""Content-free receipts for engine-owned changes to the agents database."""

import hashlib
import json
import os
import re
import stat
import time

from src import __version__
from src.core.agent_json import decode, is_opaque

IMPORT = "legacy context import"
POLICIES = "legacy calendar policies"


def canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def row_document(row):
    """Decode structured fields for field-level auditing with opaque legacy data protected."""
    doc = dict(row or {})
    for key, value in tuple(doc.items()):
        if key in ("greeting_owned_hash", "prompt_owned_hash"):
            # Journal semantics, not guessable unkeyed fingerprints of operator text.
            from src.core.agent_text_markers import text_hash
            if value is None:
                doc.pop(key)
            else:
                doc[key] = value == text_hash(doc.get(key.split("_", 1)[0]))
        elif value is None and key in ("greeting_owned_at", "prompt_owned_at"):
            # Old snapshots predate these nullable columns. Their absence means inheritance.
            doc.pop(key)
        elif isinstance(value, bytes):
            doc[key] = {"secret": hashlib.sha256(value).hexdigest()}
        elif key.endswith("_json") and isinstance(value, str):
            parsed = decode(value)
            doc[key] = {"secret": value} if is_opaque(parsed, key) else parsed
    return doc


def digest(document):
    return hashlib.sha256(canonical(document).encode()).hexdigest()


def append_receipt(db_path, operation, count):
    if operation not in (IMPORT, POLICIES) or type(count) is not int or count < 1:
        return
    version = os.getenv("AAVA_PROJECT_VERSION") or __version__
    if not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,40})?", version):
        version = __version__
    name = str(db_path) + ".engine-migrations.jsonl"
    try:
        record = dict(time=time.time(), version=version, operation=operation, count=count)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(name, flags, 0o600), "ab", buffering=0) as stream:
            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                stream.write((json.dumps(record) + "\n").encode("ascii"))
    except (OSError, ValueError):
        # An advisory receipt failure must never change the engine's import result.
        pass


def recent_receipts(db_path, since, until):
    """Bound reads and ignore incomplete, expired and unrecognized records."""
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        with os.fdopen(os.open(str(db_path) + ".engine-migrations.jsonl", flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return []
            stream.seek(max(0, info.st_size - 65536))
            lines = stream.read(65536).splitlines()
    except OSError:
        return []
    records = []
    for line in lines:
        try:
            item = json.loads(line)
            if (isinstance(item, dict) and item.get("operation") in (IMPORT, POLICIES)
                    and type(item.get("time")) in (int, float) and since < item["time"] <= until
                    and type(item.get("count")) is int and item["count"] > 0
                    and isinstance(item.get("version"), str)
                    and re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,40})?", item["version"])
                    and (set(item) == {"time", "version", "operation", "count"}
                         or (set(item) == {"time", "version", "operation", "count", "checksum"}
                             and isinstance(item["checksum"], str) and re.fullmatch(r"h1:[a-f0-9]{64}", item["checksum"])))):
                records.append(item)
        except (ValueError, UnicodeError):
            continue
    return records
