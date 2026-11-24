"""Content-free receipts for engine-owned changes to the agents database."""

import hashlib
import json
import os
import re
import stat
import time

from src import __version__
from src.core.revision_privacy import installation_key, private_digest, receipt_digest

IMPORT = "legacy context import"
POLICIES = "legacy calendar policies"


def canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def row_document(row):
    """Decode structured fields for field-level auditing with opaque legacy data protected."""
    doc = dict(row or {})
    for key, value in tuple(doc.items()):
        if isinstance(value, bytes):
            doc[key] = {"secret": hashlib.sha256(value).hexdigest()}
        elif key.endswith("_json") and isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                parsed = None
            doc[key] = parsed if isinstance(parsed, (dict, list)) else {"secret": value}
    return doc


def digest(document):
    return hashlib.sha256(canonical(document).encode()).hexdigest()


def change_pair(before, after):
    try:
        return digest(row_document(before)), digest(row_document(after))
    except (ValueError, TypeError, RecursionError):
        # A malformed legacy field can make attribution inconclusive. The
        # underlying engine migration still follows its own validation rules.
        return None


def scrub_legacy_receipts(db_path):
    """Retire pre-HMAC checksums in place without replacing an active append file."""
    name = str(db_path) + ".engine-migrations.jsonl"
    try:
        fd = os.open(name, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        regex = re.compile(rb'"checksum"\s*:\s*"([a-f0-9]{64})"')
        offset = 0
        key = None
        for line in stream:
            match = regex.search(line)
            if match:
                key = key or installation_key(db_path)
                fixed = "v0:" + private_digest(key, "retired-engine-receipt", match[1].decode())[:61]
                os.pwrite(fd, fixed.encode(), offset + match.start(1))
            offset += len(line)
        if key is not None:
            os.fsync(fd)


def append_receipt(db_path, operation, pairs):
    if not pairs or None in pairs:
        return
    version = os.getenv("AAVA_PROJECT_VERSION") or __version__
    if not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]{1,40})?", version):
        version = __version__
    name = str(db_path) + ".engine-migrations.jsonl"
    try:
        scrub_legacy_receipts(db_path)
        record = dict(time=time.time(), version=version, operation=operation, count=len(pairs),
                      checksum=receipt_digest(installation_key(db_path), pairs))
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
                    and isinstance(item.get("checksum"), str)):
                records.append(item)
        except (ValueError, UnicodeError):
            continue
    return records
