"""Versioned, credential-free Agent files. Imports only create inactive rows."""

from contextlib import ExitStack
from hashlib import sha256
import json
import math
import os
import re
import unicodedata
from typing import Annotated, Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

import settings
from agents_store import slugify
from migrations.m4_agent_text import mark_editor_fields, read_agent_text_state
from services.admin_state_migration import journal_path
from services.agent_secrets import public_agent_row
from services.agent_writes import _agent_reader, audit_mutation, write_agent
from services.config_writers import writer_lock
from services.credential_spans import credential_spans, private_name
from services.secret_keys import is_secret_env_value
from services.viewer_projection import display_id
from services.yaml_secrets import (
    credential_literals,
    field_classification,
    has_markers,
    _AGENT_ROWS,
)
from src import __version__
from src.core.agent_json import decode, INVALID
from src.core.agent_text_markers import owns_text
from src.core.transcription_languages import normalize_input_language_codes
from src.config.provider_instances import (
    is_full_agent_provider,
    is_modular_provider_key,
)
from src.utils.email_validator import EmailValidator
from src.tools.runtime_config import dump_agent_tool_configs
from src.tools.telephony.hangup_policy import dump_agent_hangup_policy

MAX_BYTES = 256 * 1024
Name = Annotated[str, Field(min_length=1, max_length=160)]
Text = Annotated[str, Field(max_length=65536)]
Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$")
]
Names = Annotated[list[Identifier], Field(max_length=50)]
_URL = re.compile(r"""\b(?:https?|wss?|ftp)://[^\s<>"']+""", re.I)
_BEARER = re.compile(r"(?<!\w)(?:ava|avs)_[A-Za-z0-9_-]{43}")
_DROP = object()


class FileError(ValueError):
    def __init__(self, reason, status=422):
        self.status = status
        super().__init__(reason)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Engine(Strict):
    kind: Literal["provider", "pipeline"]
    name: Identifier


class Tool(Strict):
    name: Identifier
    settings: dict[str, JsonValue] = Field(default_factory=dict)


class Advanced(Strict):
    role_label: Name | None = None
    extension: Name | None = None
    audio_profile: Name | None = None
    notes: Text | None = None
    email_from: Name | None = None
    email_recipient: Name | None = None
    email_enabled: bool | None = None
    avatar_preset: Literal["male", "female"] | None = None
    background_music: Name | None = None
    connection_audio: Name | None = None
    input_language_codes: list[str] | None = None
    pre_call_tools: Names | None = None
    post_call_tools: Names | None = None
    in_call_http_tools: Names | None = None
    disable_global_pre_call_tools: bool | None = None
    disable_global_post_call_tools: bool | None = None
    disable_global_in_call_tools: bool | None = None
    no_input: dict[str, JsonValue] | None = None
    tool_configs: dict[str, JsonValue] | None = None
    hangup_policy: dict[str, JsonValue] | None = None

    @field_validator("input_language_codes")
    @classmethod
    def valid_languages(cls, codes):
        return normalize_input_language_codes(codes) if codes is not None else None


class PortableAgent(Strict):
    display_name: Name
    slug: Name | None = None
    engine: Engine
    voice: Name | None = None
    greeting: Text | None
    prompt: Text | None
    tools: list[Tool] = Field(max_length=50)
    advanced: Advanced
    note: (
        Literal[
            "Greeting resolved from default route.",
            "Prompt resolved from default route.",
            "Greeting and prompt resolved from default route.",
            "Restricted Agent projection.",
        ]
        | None
    ) = None


class Document(Strict):
    format: Literal["ava-agent"]
    format_version: Literal[1]
    exported_from: Annotated[
        str, Field(max_length=64, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9.+-]*$")
    ]
    agent: PortableAgent


class ImportSettings(Strict):
    voice: str | None
    greeting: str | None
    prompt: str | None
    tools: list[Tool]
    advanced: dict[str, JsonValue]


class ImportPreview(Strict):
    display_name: str
    slug: str
    engine: Engine
    settings: ImportSettings
    missing_engine: bool
    missing_tools: list[str]
    is_active: Literal[False] = False

    def etag(self):
        public = json.dumps(
            self.model_dump(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return '"' + sha256(public.encode()).hexdigest() + '"'


class Imported(ImportPreview):
    revision: int


_SCALARS = (
    "extension",
    "role_label",
    "audio_profile",
    "notes",
    "email_recipient",
    "email_from",
    "email_enabled",
    "avatar_preset",
)
_PHASES = ("pre_call_tools", "post_call_tools", "in_call_http_tools")
_EXTRAS = (
    "background_music",
    "connection_audio",
    "input_language_codes",
    "disable_global_pre_call_tools",
    "disable_global_post_call_tools",
    "disable_global_in_call_tools",
    "no_input",
    *_PHASES,
)


def _context():
    from api.config import _credential_env_references, _read_merged_config_dict

    try:
        cfg = _read_merged_config_dict()
        aliases = _credential_env_references()
        values = {**dotenv_values(settings.ENV_PATH, interpolate=False)}
        hidden = credential_literals(cfg)
        for mapping in (os.environ, values):
            hidden.update(
                value
                for name, value in mapping.items()
                if value and is_secret_env_value(name, value, aliases)
            )
    except Exception:
        # A parser exception can include a private source line from YAML or dotenv.
        raise FileError(
            "Cannot verify the operator configuration for Agent files.", 503
        ) from None
    return cfg, hidden


_ESSENTIAL_PROSE = ("display_name", "greeting", "prompt")
_PROSE_PATHS = {("agent", key) for key in _ESSENTIAL_PROSE} | {
    ("agent", "advanced", "notes"), ("agent", "advanced", "role_label"),
}
_OPAQUE_URL_TOKEN = re.compile(r"(?:^|/)[0-9a-fA-F]{32,}(?=/|$)")


def _has_environment_reference(value):
    """Find a nonempty ${...} reference with one forward scan, including nesting."""
    start = 0
    while True:
        close = value.find("}", start)
        if close < 0:
            return False
        opening = value.find("${", start, close)
        if opening >= 0 and opening + 2 < close:
            return True
        start = close + 1


def _unsafe_string(value, hidden, *, portable=False, prose=False):
    from urllib.parse import parse_qsl, unquote, urlsplit

    if (
        has_markers(value)
        or "«secret:" in value
        or _BEARER.search(value)
        or credential_spans(value, template=True)
        or any(
            (secret in value if len(secret) >= 4 or not portable else secret == value)
            for secret in hidden
        )
    ):
        return True
    # Prose may link to ordinary pages. Settings may carry webhook destinations.
    # Preserve the existing refusal of long opaque hex tokens in URL path segments.
    for match in _URL.finditer(value):
        try:
            url = urlsplit(match.group())
            if url.username is not None:
                return True
            if not prose:
                if url.path.strip("/") or url.query or url.fragment:
                    return True
                continue
            if _OPAQUE_URL_TOKEN.search(unquote(url.path)):
                return True
            for params in (url.query, url.fragment):
                for name, item in parse_qsl(params):
                    if (
                        private_name(name)
                        or name.lower() in {"sig", "signature", "x-amz-signature", "x-goog-signature"}
                        or item in hidden
                    ):
                        return True
        except ValueError:
            return True
    return not prose and _has_environment_reference(value)


def _clean(value, hidden, path=(), depth=0):
    if depth > 16:
        raise FileError("Agent file nesting exceeds the supported limit.")
    if isinstance(value, dict):
        if (
            set(value) in ({"set"}, {"set", "origin"}, {"secret"}, {"missing"})
            or len(value) > 200
        ):
            return _DROP
        result = {}
        for key, child in value.items():
            sub = (*path, key)
            if (
                not isinstance(key, str)
                or len(key) > 160
                or _unsafe_string(key, hidden, portable=True)
                or key in {"__ava_stored_json__", "headers", "query_params"}
                or field_classification(sub) in {"credential", "stored URL"}
            ):
                continue
            item = _clean(child, hidden, sub, depth + 1)
            if item is not _DROP:
                result[key] = item
        return result
    if isinstance(value, list):
        if len(value) > 250:
            return _DROP
        items = [_clean(v, hidden, (*path, i), depth + 1) for i, v in enumerate(value)]
        return [item for item in items if item is not _DROP]
    if isinstance(value, str):
        if _unsafe_string(value, hidden, portable=True, prose=path in _PROSE_PATHS):
            return _DROP
    if isinstance(value, float) and not math.isfinite(value):
        return _DROP
    return value


def _validate(doc):
    try:
        raw = json.dumps(
            doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        if len(raw) > MAX_BYTES:
            raise FileError("Agent file exceeds 256 KiB.", 413)
        if type(doc.get("format_version")) is not int:
            raise ValueError
        result = Document.model_validate(doc)
        agent = result.agent
        if any(
            len((value or "").encode()) > 65536
            for value in (agent.prompt, agent.greeting)
        ):
            raise FileError("Agent text exceeds 64 KiB.")
        if len({t.name for t in agent.tools}) != len(agent.tools):
            raise FileError("Tool names must be unique.")
        advanced = agent.advanced
        for email in (advanced.email_recipient, advanced.email_from):
            if email and not EmailValidator.validate_email(email):
                raise FileError("An Agent email address is invalid.")
        tool_names = {tool.name for tool in agent.tools}
        for choices in (getattr(advanced, key) or [] for key in _PHASES):
            if len(set(choices)) != len(choices):
                raise FileError("Tool names must be unique in each assignment.")
            tool_names.update(choices)
        if len(tool_names) > 50:
            raise FileError("An Agent file may contain at most 50 tools.")
        if advanced.tool_configs is not None:
            for scope in advanced.tool_configs.values():
                if not isinstance(scope, dict) or any(
                    key.endswith("_policy") and not isinstance(value, str)
                    for key, value in scope.items()
                ):
                    raise ValueError
            dump_agent_tool_configs(advanced.tool_configs)
        if advanced.hangup_policy is not None:
            policy = advanced.hangup_policy
            if "strategy" in policy and not isinstance(policy["strategy"], str):
                raise ValueError
            dump_agent_hangup_policy(policy)
        if advanced.no_input is not None:
            from src.config import NoInputConfig

            if set(advanced.no_input) - NoInputConfig.model_fields.keys():
                raise ValueError
            NoInputConfig.model_validate(advanced.no_input, strict=True)
        return result
    except FileError:
        raise
    except (
        ValidationError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        raise FileError("Invalid Agent file format, field type or value.") from None


def parse_body(raw):
    if len(raw) > MAX_BYTES:
        raise FileError("Agent file exceeds 256 KiB.", 413)
    try:
        doc = decode(raw.decode("utf-8"))
    except UnicodeDecodeError:
        doc = INVALID
    if not isinstance(doc, dict):
        raise FileError("Expected a UTF-8 JSON object with unique fields.")
    return doc


def _read(slug):
    with _agent_reader(wait_for_schema=True) as db:
        row = (
            db.execute("SELECT * FROM agents WHERE slug=?", (slug,)).fetchone()
            if db
            else None
        )
    if row is None:
        raise FileError("Agent not found.", 404)
    return dict(row)


def _decoded(row, key, default):
    value = decode(row[key]) if row.get(key) else default
    return value if isinstance(value, type(default)) else default


def _route(row, cfg, extra):
    pipeline = extra.get("pipeline")
    if pipeline:
        return {"kind": "pipeline", "name": pipeline}
    provider = row.get("provider") or cfg.get("default_provider")
    return {"kind": "provider", "name": provider}


def _default_route_text(routes, engine, cfg):
    # A saved provider can be removed or disabled after assigning the Agent.
    # The engine tries the configured default provider, then its pipeline fallback.
    from src.pipelines.orchestrator import selected_pipeline_name

    providers = {
        r["name"]: r
        for r in routes
        if r["kind"] == "provider"
        and (cfg.get("providers", {}).get(r["name"]) or {}).get("enabled", True)
    }
    pipelines = {r["name"]: r for r in routes if r["kind"] == "pipeline"}
    if engine["kind"] == "pipeline":
        return pipelines.get(engine["name"])
    provider = providers.get(engine["name"]) or providers.get(
        cfg.get("default_provider")
    )
    if provider:
        return provider
    return pipelines.get(
        selected_pipeline_name(None, cfg.get("active_pipeline"), pipelines)
    )


def export_agent(slug, *, administrator=True):
    row = _read(slug)
    cfg, private = _context()
    slug_label = display_id(row["slug"])
    if not administrator:
        agent = dict(
            display_name=slug_label,
            slug=slug_label,
            engine={"kind": "provider", "name": display_id(row["provider"])},
            greeting=None,
            prompt=None,
            tools=[],
            advanced={},
            note="Restricted Agent projection.",
        )
    else:
        raw_settings = {
            key: decode(row[key])
            for key in ("tools_json", "tool_configs_json", "extra_json", "mcp_json")
            if row.get(key)
        }
        private.update(credential_literals({_AGENT_ROWS: {row["id"]: raw_settings}}))
        public = public_agent_row(row)
        extra = _decoded(public, "extra_json", {})
        eng = _route(row, cfg, extra)
        raw_tools = decode(public["tools_json"]) if public.get("tools_json") else []
        tools = []
        if isinstance(raw_tools, (list, dict)):
            for name in raw_tools:
                if not isinstance(name, str):
                    continue
                options = raw_tools[name] if isinstance(raw_tools, dict) else {}
                if options is False:
                    continue
                cleaned = _clean(
                    options, private, (_AGENT_ROWS, row["id"], "tools_json", name)
                )
                if isinstance(cleaned, dict) or options is True:
                    tools.append(
                        {
                            "name": name,
                            "settings": cleaned if isinstance(cleaned, dict) else {},
                        }
                    )
        advanced = {key: public[key] for key in _SCALARS if public.get(key) is not None}
        if "email_enabled" in advanced:
            advanced["email_enabled"] = bool(advanced["email_enabled"])
        advanced.update({key: extra[key] for key in _EXTRAS if key in extra})
        if "input_language_codes" in advanced:
            # Normalize before sanitizing. Never silently drop an oversized restored list.
            try:
                advanced["input_language_codes"] = normalize_input_language_codes(advanced["input_language_codes"])
            except ValueError:
                raise FileError("Repair Caller languages before exporting this Agent.") from None
        for name, column in (
            ("tool_configs", "tool_configs_json"),
            ("hangup_policy", "hangup_policy_json"),
        ):
            value = _decoded(public, column, {})
            if value:
                advanced[name] = value
        agent = dict(
            display_name=public["display_name"],
            slug=row["slug"],
            engine=eng,
            voice=public.get("voice"),
            tools=tools,
            advanced=advanced,
        )
        report = None
        inherited = []
        for field in ("greeting", "prompt"):
            value = public.get(field)
            if value is None and owns_text(row, field):
                value = ""
            if not row.get(field) and not owns_text(row, field):
                if report is None:
                    report = read_agent_text_state()
                    if slug not in report.get("agent_text", {}):
                        raise FileError(
                            "Cannot resolve the Agent's inherited text.", 503
                        )
                routes = report["agent_text"][slug][field]["routes"]
                route = _default_route_text(routes, eng, cfg)
                if route:
                    value = route["value"]
                    inherited.append(field)
                else:
                    value = None
            agent[field] = value
        if inherited:
            agent["note"] = (
                " and ".join(inherited).capitalize() + " resolved from default route."
            )
    clean = _clean(agent, private, ("agent",))
    for field in _ESSENTIAL_PROSE:
        if not isinstance(clean, dict) or field not in clean:
            raise FileError(
                f"Cannot export {field} because it contains a credential or stored-value marker."
            )
    if (
        not isinstance(clean, dict)
        or "engine" not in clean
        or "name" not in clean["engine"]
    ):
        raise FileError("Cannot export private routing identifiers.")
    if not clean.get("display_name") or not clean.get("slug"):
        raise FileError("Cannot export a private Agent identifier.")
    doc = {
        "format": "ava-agent",
        "format_version": 1,
        "exported_from": __version__,
        "agent": clean,
    }
    _validate(doc)
    return doc


def _inventory(cfg):
    from api.tools import _iter_managed_tools, _reserved_builtin_names

    providers = cfg.get("providers") or {}
    engines = {
        ("provider", k)
        for k, v in providers.items()
        if isinstance(v, dict)
        and v.get("enabled", True)
        and not is_modular_provider_key(k)
        and is_full_agent_provider(k, v)
    }
    engines.update(("pipeline", k) for k in (cfg.get("pipelines") or {}))
    configured = cfg.get("tools") or {}
    available = set()
    for name in _reserved_builtin_names():
        block = configured.get(name, {})
        if isinstance(block, dict) and block.get("enabled", True):
            available.add(name)
    available.update(
        name
        for _, name, block in _iter_managed_tools(cfg)
        if block.get("enabled", True)
    )
    return engines, available


def _identity(agent, used_slugs, used_names):
    name = " ".join(
        "".join(
            " " if c in "/\\" or unicodedata.category(c).startswith("C") else c
            for c in agent.display_name
        ).split()
    )
    if not name:
        raise FileError("A display name is required.")
    base = slugify(agent.slug or name) or "agent"
    for index in range(len(used_names) + len(used_slugs) + 2):
        suffix = (
            ""
            if index == 0
            else " (imported)"
            if index == 1
            else f" (imported {index})"
        )
        slug_suffix = slugify(suffix)
        slug = (
            base
            if not suffix
            else base[: 63 - len(slug_suffix)].rstrip("_") + "_" + slug_suffix
        )
        display = name[: 160 - len(suffix)] + suffix
        if slug.casefold() not in used_slugs and display.casefold() not in used_names:
            return display, slug
    raise FileError("Could not assign an available Agent name.", 409)


def _prepare(doc):
    agent = _validate(doc).agent
    cfg, hidden = _context()
    if _clean(doc, hidden) != doc:
        raise FileError(
            "Agent file contains a private field, credential or stored-value marker."
        )
    engines, available = _inventory(cfg)
    names = {tool.name for tool in agent.tools}
    for key in _PHASES:
        names.update(getattr(agent.advanced, key) or [])
    missing = names - available
    advanced = agent.advanced.model_dump(exclude_none=True)
    for key in _PHASES:
        if key in advanced:
            advanced[key] = [name for name in advanced[key] if name not in missing]
    for key, dump in (
        ("tool_configs", dump_agent_tool_configs),
        ("hangup_policy", dump_agent_hangup_policy),
    ):
        if key in advanced:
            stored = dump(advanced[key])
            if stored:
                advanced[key] = json.loads(stored)
            else:
                del advanced[key]
    settings_to_write = ImportSettings(
        greeting=agent.greeting,
        prompt=agent.prompt,
        voice=agent.voice,
        tools=[tool for tool in agent.tools if tool.name not in missing],
        advanced=advanced,
    )
    if _clean(advanced, hidden, ("agent", "advanced")) != advanced:
        raise FileError("Normalized Agent settings contain private data.")
    missing_engine = (agent.engine.kind, agent.engine.name) not in engines
    return agent, settings_to_write, missing_engine, sorted(missing)


def _preview(agent, settings_to_write, missing_engine, missing_tools, db):
    rows = db.execute("SELECT slug,display_name FROM agents") if db else ()
    slugs, names = set(), set()
    for row in rows:
        slugs.add(row[0].casefold())
        names.add(row[1].casefold())
    name, slug = _identity(agent, slugs, names)
    return ImportPreview(
        display_name=name,
        slug=slug,
        engine=agent.engine,
        settings=settings_to_write,
        missing_engine=missing_engine,
        missing_tools=missing_tools,
    )


def inspect_import(doc):
    prepared = _prepare(doc)
    with _agent_reader(wait_for_schema=True) as db:
        return _preview(*prepared, db)


def _check_review(preview, if_match):
    if if_match != preview.etag():
        raise FileError("The import preview changed. Inspect the file again.", 412)


def import_agent(doc, *, actor, if_match=None):
    from api.agents import _store_for_agent_write

    if if_match is None:
        raise FileError("Inspect the Agent file and supply its ETag in If-Match.", 428)
    summary = "Agent imported from file"
    with writer_lock(journal_path()), ExitStack() as resources:
        prepared = _prepare(doc)
        # A stale precondition must leave an empty installation untouched.
        with _agent_reader(wait_for_schema=True) as db:
            _check_review(_preview(*prepared, db), if_match)
        store = resources.enter_context(_store_for_agent_write())

        def create():
            preview = _preview(*prepared, store.conn)
            _check_review(preview, if_match)
            review = preview.settings
            advanced = review.advanced
            fields = {key: advanced[key] for key in _SCALARS if key in advanced}
            fields.update(
                display_name=preview.display_name,
                voice=review.voice,
                greeting=review.greeting,
                prompt=review.prompt or "",
                provider=preview.engine.name if preview.engine.kind == "provider" else "",
                is_active=0,
            )
            supplied_text = {key for key in ("greeting", "prompt") if getattr(review, key) is not None}
            mark_editor_fields(
                fields,
                supplied_text,
                modes={key: "builtin" for key in supplied_text if getattr(review, key) == ""},
            )
            tools = {t.name: t.settings for t in review.tools}
            fields["tools_json"] = json.dumps(
                tools if any(tools.values()) else list(tools)
            )
            extra = {key: advanced[key] for key in _EXTRAS if key in advanced}
            if preview.engine.kind == "pipeline":
                extra["pipeline"] = preview.engine.name
            if extra:
                fields["extra_json"] = json.dumps(extra)
            for policy in ("tool_configs", "hangup_policy"):
                if policy in advanced:
                    fields[policy + "_json"] = json.dumps(
                        advanced[policy], sort_keys=True, separators=(",", ":")
                    )
            write_agent(
                "create",
                preview.slug,
                fields,
                actor=actor,
                summary=summary,
                agent_store=store,
            )
            return preview

        preview, revs = audit_mutation(
            store, create, actor=actor, summary=summary, require_history=True
        )
    return {**preview.model_dump(), "revision": revs["agent:" + preview.slug]}
