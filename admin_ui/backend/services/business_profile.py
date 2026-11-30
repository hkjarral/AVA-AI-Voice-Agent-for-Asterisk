"""Operator-supplied business details for the web assistant and linked chats."""
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import Literal
import unicodedata

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

from services.config_state import file_hash, read_file
from services.yaml_secrets import credential_literals


LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*")
LANGUAGE_NAMES = {name: code for code, names in {
    "en": ("english",), "es": ("spanish", "español", "espanol", "castellano"), "fr": ("french", "français", "francais"),
    "de": ("german", "deutsch"), "it": ("italian", "italiano"), "pt": ("portuguese", "português", "portugues"),
    "nl": ("dutch", "nederlands"), "sv": ("swedish", "svenska"), "da": ("danish", "dansk"), "no": ("norwegian", "norsk"),
    "fi": ("finnish", "suomi"), "pl": ("polish", "polski"), "cs": ("czech", "čeština"), "ro": ("romanian", "română"),
    "hu": ("hungarian", "magyar"), "el": ("greek", "ελληνικά"), "tr": ("turkish", "türkçe"), "ru": ("russian", "русский"),
    "uk": ("ukrainian", "українська"), "ar": ("arabic", "العربية"), "he": ("hebrew", "עברית"), "fa": ("persian", "farsi", "فارسی"),
    "ur": ("urdu", "اردو"), "hi": ("hindi", "हिन्दी"), "bn": ("bengali", "bangla"), "pa": ("punjabi",),
    "zh": ("chinese", "mandarin", "中文"), "ja": ("japanese", "日本語"), "ko": ("korean", "한국어"), "vi": ("vietnamese", "tiếng việt"),
    "th": ("thai",), "id": ("indonesian", "bahasa indonesia"), "ms": ("malay",), "tl": ("tagalog", "filipino"),
}.items() for name in names}


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, frozen=True)
    bot_name: str = Field(default="", max_length=60)
    business_name: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=300)
    hours: str = Field(default="", max_length=160)
    time_zone: str = Field(default="", max_length=64)
    escalation_contact: str = Field(default="", max_length=100)
    escalation_method: str = Field(default="", max_length=180)
    tone: Literal["", "friendly", "neutral", "brief"] = ""
    language: str = Field(default="", max_length=60)
    language_mode: Literal["auto", "fixed"] = "auto"

    @field_validator("language")
    @classmethod
    def language_code(cls, value: str) -> str:
        """A recognised language name or code becomes its code; other text is kept as typed."""
        key = value.strip().casefold()
        if LANGUAGE_CODE.fullmatch(key):
            return key
        return LANGUAGE_NAMES.get(key, value)

    @field_validator("*")
    @classmethod
    def plain_text(cls, value: str, info: ValidationInfo) -> str:
        from services.chat_memory import contains_sensitive_text

        if info.field_name == "description" and value.count("\n") <= 1:
            checked = value.replace("\n", "")
        else:
            checked = value
        if (any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} and c not in "\u200c\u200d" for c in checked)
            or "${" in value or contains_sensitive_text(value)):
            raise ValueError("Enter plain business details without credentials.")
        return value

    def provided(self):
        return self.model_dump(exclude_defaults=True)


class Edit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    expected: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile: Profile


class Stale(Exception):
    pass


class InvalidProfile(ValueError):
    pass


# Both the chat greeting and the browser preview use these same plain-text templates.
TEMPLATES = {
    "neutral": ("Hello, I’m {name}, your phone-system assistant.",
                "Hello, I’m {name}, your phone-system assistant for {business}."),
    "friendly": ("Hi! I’m {name}, your phone-system assistant.",
                 "Hi! I’m {name}, your phone-system assistant for {business}."),
    "brief": ("{name} here.", "{name} here for {business}."),
}


# The greeting is shown both as browser text and in native DM/card text.
# Chat clients can interpret mentions, links and formatting even within a field.
_NATIVE_PUNCTUATION = str.maketrans("@<>*_~`[]", "＠‹›＊＿～｀［］")
_NATIVE_URI = re.compile(r"\b([a-z][a-z0-9+.-]{0,31}):(?=//)", re.I)


def _native_name(value):
    return _NATIVE_URI.sub(r"\1：", value.translate(_NATIVE_PUNCTUATION))


def greeting(profile, channel=None):
    template = TEMPLATES[profile.tone or "neutral"][bool(profile.business_name)]
    name, business = profile.bot_name or "AVA", profile.business_name
    if channel is not None:
        name, business = _native_name(name), _native_name(business)
    return template.format(name=name, business=business)


def default_language(profile=None):
    """The business default reply language: its code when recognised, otherwise English."""
    language = (profile or for_assistant()).language
    return language if LANGUAGE_CODE.fullmatch(language or "") else "en"


def effective_language(profile, *, override=None, detected=None, direct=True):
    """Direct chats: override, then (auto) the chat app's language, then the business default. Groups: the default."""
    if direct and override:
        return override
    if direct and detected and profile.language_mode == "auto":
        return detected
    return default_language(profile)


def first_name(username):
    """A friendly first name from an account name such as jane.doe or Jane Doe."""
    first = re.split(r"[\s._@-]+", username.strip())[0] if username else ""
    return first[:1].upper() + first[1:] if first.islower() else first


def welcome_greeting(profile, person, channel=None):
    """The first line a newly linked chat receives; the browser preview shows the same text."""
    name, business = profile.bot_name or "AVA", profile.business_name
    person = first_name(person)
    if channel is not None:
        name, business, person = _native_name(name), _native_name(business), _native_name(person)
    text = f"Hi {person}, I’m {name}." if person else f"Hi, I’m {name}."
    return text + (f" I look after the phones for {business}." if business else " I look after your phones.")


def _section(document):
    section = document.get("operator_assistant", {})
    if not isinstance(section, dict):
        raise InvalidProfile()
    return section


def _checked(profile, config):
    if values := tuple(profile.provided().values()):
        literals = credential_literals(config)
        if any((secret in value if len(secret) >= 4 else secret == value)
               for value in values for secret in literals):
            raise InvalidProfile()
    return profile


def _from_document(config):
    try:
        return _checked(Profile.model_validate(_section(config).get("business_profile", {})), config)
    except ValidationError:
        raise InvalidProfile() from None


_cache_lock = threading.Lock()
_cached_profile = None


def _file_version(path, *, optional=False):
    try:
        st = Path(path).stat()
    except FileNotFoundError:
        if optional:
            return path, None
        raise
    return path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _config_version():
    import settings

    return _file_version(settings.CONFIG_PATH), _file_version(settings.LOCAL_CONFIG_PATH, optional=True)


def read():
    from api.config import _read_merged_config_dict

    global _cached_profile
    with _cache_lock:
        for _ in range(2):
            version = _config_version()
            if _cached_profile is not None and version == _cached_profile[0]:
                return _cached_profile[1]
            # Validate against credentials in the entire merged configuration.
            # A change outside the profile can make a previously public name private.
            profile = _from_document(_read_merged_config_dict())
            if _config_version() == version:
                _cached_profile = version, profile
                return profile
    raise OSError("Configuration changed while reading the business profile.")


def for_assistant():
    """A missing or invalid optional profile must never disable the assistant."""
    try:
        return read()
    except (ValueError, OSError, HTTPException, yaml.YAMLError):
        return Profile()


def report_zone():
    """The time zone that defines "today": the business profile's, else the server's (never bare UTC).

    Returns (tzinfo, name, server_fallback); server_fallback is True when no valid business zone is set.
    """
    from zoneinfo import ZoneInfo
    from api.calls import _get_server_timezone

    name = (for_assistant().time_zone or "").strip()
    if name:
        try:
            return ZoneInfo(name), name, False
        except (ValueError, KeyError, OSError):
            pass
    server = _get_server_timezone()
    return server, getattr(server, "key", None) or "UTC", True


def current_greeting(channel=None):
    return greeting(for_assistant(), channel)


def _version(profile):
    value = json.dumps(profile.provided(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(value.encode()).hexdigest()


def view(profile):
    return {"profile": profile.model_dump(), "version": _version(profile),
            "greeting": greeting(profile), "templates": TEMPLATES}


def update(edit, *, actor):
    from api import config
    import settings
    from services.config_writers import configuration_lock, write_yaml

    with configuration_lock:
        if not Path(settings.CONFIG_PATH).is_file():
            raise OSError("Base configuration is unavailable.")
        base = config._read_base_config_dict()
        path = Path(settings.LOCAL_CONFIG_PATH)
        original = read_file(path)
        local = config._safe_load_no_duplicates(original.decode())
        if local is None:
            local = {}
        if not isinstance(local, dict):
            raise InvalidProfile()
        current = config._deep_merge_dicts(base, local)
        previous = _from_document(current)
        if _version(previous) != edit.expected:
            raise Stale()
        profile = _checked(edit.profile, current)
        if profile == previous:
            return view(profile)
        base_assistant = _section(base)
        base_profile = base_assistant.get("business_profile") or {}
        fields = config._compute_local_override(base_profile, profile.provided())
        # A tombstone on the entire assistant section suppresses inherited opt-in.
        # Preserve that deletion for each sibling when adding a profile here.
        if "operator_assistant" in local and local["operator_assistant"] is None:
            local_assistant = dict.fromkeys(base_assistant)
        else:
            local_assistant = dict(_section(local))
        if fields:
            local_assistant["business_profile"] = fields
        else:
            local_assistant.pop("business_profile", None)
        if local_assistant:
            local["operator_assistant"] = local_assistant
        else:
            local.pop("operator_assistant", None)
        try:
            revision = write_yaml(
                yaml.safe_dump(local, sort_keys=False, allow_unicode=True), actor=actor,
                summary="Updated the AVA Bot business profile", expected_hash=file_hash(original),
                apply_steps=[], require_history=True,
            )
        except ValueError:
            if read_file(path) != original:
                raise Stale() from None
            raise
        return {**view(profile), "revision": revision}
