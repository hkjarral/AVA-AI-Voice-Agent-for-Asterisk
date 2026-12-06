"""Interpret nullable ownership columns shared by the engine and the Admin writer."""
from hashlib import sha256


def text_hash(value: str | None) -> str:
    """Old writers use either NULL or the empty string to mean no field value."""
    return sha256((value or "").encode("utf-8")).hexdigest()


def owns_text(row, field: str) -> bool:
    stamp = field + "_owned_at"
    fingerprint = field + "_owned_hash"
    # sqlite3.Row has indexed access and keys(), but no get().
    columns = row.keys()
    return bool(stamp in columns and row[stamp] and fingerprint in columns
                and row[fingerprint] == text_hash(row[field]))
