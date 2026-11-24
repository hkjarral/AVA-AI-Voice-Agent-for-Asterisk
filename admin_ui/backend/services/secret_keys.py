"""Classify credential names at the Admin API boundary."""

from services.credential_spans import credential_spans


_PATH_SETTINGS = {"GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CALENDAR_CREDENTIALS", "CALENDLY_TOKEN_PATH"}
SECRET_SET = {"set": True}
_SECRET_SEGMENTS = frozenset({"KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS"})
EXTRA_SECRET_NAMES = frozenset({"VICIDIAL_API_PASS", "AAVA_EXPORT_DB_URL"})


def is_secret_key(name: str) -> bool:
    name = name.upper()
    if name in _PATH_SETTINGS:
        return False
    return (
        name in EXTRA_SECRET_NAMES
        or name.endswith("_WEBHOOK_URL")
        or not _SECRET_SEGMENTS.isdisjoint(name.split("_"))
    )


def redact_mapping(values: dict[str, str], secret_names: set[str] | frozenset[str] = frozenset()) -> dict[str, str | dict[str, bool]]:
    return {key: {"set": bool(value)} if key in secret_names or is_secret_key(key) or credential_spans(value) else value for key, value in values.items()}
