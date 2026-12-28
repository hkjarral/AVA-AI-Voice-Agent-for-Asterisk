"""Caller transcription hints shared by Agent storage, import and Google Live."""
import re

# Supported BCP-47 subset: language, optional script, optional region.
_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z]{4})?(?:-(?:[A-Za-z]{2}|[0-9]{3}))?")
_ERROR = "input_language_codes must be a list of language tags such as uk-UA or zh-Hant-TW."


def normalize_input_language_codes(value: object) -> list[str]:
    """Preserve order and the first spelling. Missing hints mean auto-detect."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(_ERROR)
    codes = {}
    for item in value:
        if not isinstance(item, str) or not _TAG.fullmatch(item.strip()):
            raise ValueError(_ERROR)
        code = item.strip()
        codes.setdefault(code.lower(), code)
    return list(codes.values())
