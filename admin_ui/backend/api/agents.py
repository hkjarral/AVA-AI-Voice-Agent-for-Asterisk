"""Agents CRUD + stats + dialplan generator (A2) + templates (A3) + migration status."""
from services.route_policy import cap, policy
import json, os, sqlite3, sys
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from services.principal import Principal, get_principal
from services.viewer_projection import display_id
from services.save_receipt import attach_receipt, collect_receipt
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Literal
from agent_appearance import normalize_avatar
from agents_store import AgentsStore, has_agent_routing as _engine_ok, slugify
from services.agent_writes import audit_mutation, store_operation
from services.agent_references import AgentReferenceError, assert_agent_references
from services.config_writers import configuration_lock
from services.config_actor import current_actor
from starter_agents import seed_starter_agents
from agents_migration import current_drift, acknowledge_drift, run_migration, \
    merged_effective_contexts, disambiguate_slug
import settings  # for YAML paths

from api import agent_files

router = APIRouter()
router.include_router(agent_files.router)

# MED-E1: reuse the engine's canonical email validator so the admin UI rejects the
# same addresses the call path would. Empty/None means "unset/inherit" and is allowed;
# only non-empty values are validated. A pydantic field_validator raises ValueError,
# which FastAPI surfaces as HTTP 422.
if settings.PROJECT_ROOT not in sys.path:
    sys.path.insert(0, settings.PROJECT_ROOT)
from src.core.call_history import ordinary_call_predicate
from src.core.transcription_languages import normalize_input_language_codes
from src.utils.email_validator import EmailValidator
from services.agent_secrets import is_opaque_marker, public_agent_row, restore_agent_fields
from services.private_inputs import PrivateInputRoute
from src.tools.runtime_config import (
    ToolConfigPolicyError,
    dump_agent_tool_configs,
    merge_legacy_tool_overrides,
)
from src.tools.telephony.hangup_policy import (
    HangupPolicyConfigError,
    dump_agent_hangup_policy,
)


def _validate_patch_email(v):
    # Restoration verifies the row and original value before a legacy field
    # can retain a signed URL fragment that is not a valid email literal.
    from services.yaml_secrets import has_markers
    return v if isinstance(v, str) and has_markers(v) else _validate_optional_email(v)


def _validate_optional_email(v):
    if v is None or str(v).strip() == "":
        return None
    v = str(v).strip()
    if not EmailValidator.validate_email(v):
        raise ValueError(f"invalid email address: {v!r}")
    return v
CALL_HISTORY_DB = os.environ.get("CALL_HISTORY_DB_PATH", "/app/data/call_history.db")
# Keep immutable application assets under the API package.  The container's
# /app/data directory is a writable Compose volume, so storing this file there
# makes the packaged copy disappear at runtime when that volume is mounted.
TEMPLATES_PATH = os.path.join(os.path.dirname(__file__), "data", "agent_templates.json")
# CORRECTION vs plan: the real default Stasis app is "asterisk-ai-voice-agent"
# (confirmed from engine StasisStart logs + golden baselines), NOT "ai-voice-agent".
STASIS_APP = os.environ.get("ASTERISK_APP_NAME", "asterisk-ai-voice-agent")

def _store() -> AgentsStore:
    return AgentsStore()

def _yaml_path() -> str:
    return settings.CONFIG_PATH

def _contexts_dir() -> str:
    return os.path.join(os.path.dirname(settings.CONFIG_PATH), "contexts")


def _store_for_agent_write() -> AgentsStore:
    """Reject writes that could shadow a pending atomic Context import."""
    store = _store()
    if (
        not store.list_all()
        and not store.has_schema_migration(1)
        and merged_effective_contexts(_yaml_path(), _contexts_dir())
    ):
        raise HTTPException(
            409,
            "Legacy Context import is pending. Start the AI Engine to complete the "
            "one-time Agent migration before changing Agents.",
        )
    return store

class AgentAppearance(BaseModel):
    avatar_preset: Literal["male", "female"] | None = None
    avatar_image: str | None = None

    _check_avatar = field_validator("avatar_image")(normalize_avatar)


class AgentTextInput(AgentAppearance):
    # Request intent only. Storage and journal rows use the existing ownership columns.
    text_modes: dict[Literal["greeting", "prompt"], Literal["builtin", "inherit"]] = Field(default_factory=dict, exclude=True)

    @model_validator(mode="after")
    def validate_blank_text_modes(self):
        if any((getattr(self, field) or "").strip() for field in self.text_modes):
            raise ValueError("Choose inherited or built-in text only for a blank field.")
        return self


class AgentIn(AgentTextInput):
    display_name: str
    provider: str | None = None
    prompt: str
    slug: str | None = None
    extension: str | None = None
    role_label: str | None = None
    voice: str | None = None
    greeting: str | None = None
    audio_profile: str | None = None
    tools_json: str | None = None
    tool_configs_json: str | None = None
    hangup_policy_json: str | None = None
    # NOTE: not read at runtime — MCP is configured globally, not per-agent (audit LOW-T2). Stored/round-tripped only.
    mcp_json: str | None = None
    extra_json: str | None = None
    notes: str | None = None
    email_recipient: str | None = None
    email_from: str | None = None
    email_enabled: bool | None = None

    _check_emails = field_validator("email_recipient", "email_from")(
        _validate_optional_email)

    @field_validator("tool_configs_json")
    @classmethod
    def _check_tool_configs(cls, value):
        try:
            return dump_agent_tool_configs(value)
        except ToolConfigPolicyError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("hangup_policy_json")
    @classmethod
    def _check_hangup_policy(cls, value):
        try:
            return dump_agent_hangup_policy(value)
        except HangupPolicyConfigError as exc:
            raise ValueError(str(exc)) from exc

class AgentPatch(AgentTextInput):
    model_config = ConfigDict(extra="forbid")
    display_name: str | None = None
    provider: str | None = None
    prompt: str | None = None
    extension: str | None = None
    role_label: str | None = None
    voice: str | None = None
    greeting: str | None = None
    audio_profile: str | None = None
    tools_json: str | None = None
    tool_configs_json: str | None = None
    hangup_policy_json: str | None = None
    # NOTE: not read at runtime — MCP is configured globally, not per-agent (audit LOW-T2). Stored/round-tripped only.
    mcp_json: str | None = None
    extra_json: str | None = None
    notes: str | None = None
    email_recipient: str | None = None
    email_from: str | None = None
    email_enabled: bool | None = None
    is_active: bool | None = None

    _check_emails = field_validator("email_recipient", "email_from")(
        _validate_patch_email)

    @field_validator("display_name", "prompt")
    @classmethod
    def _reject_null_required(cls, value, info):
        """Reject an explicit null for a NOT NULL column, since omitting the field leaves it unchanged."""
        if value is None:
            raise ValueError(f"{info.field_name} cannot be null. Omit the field to leave it unchanged.")
        return value

    @field_validator("tool_configs_json")
    @classmethod
    def _check_tool_configs(cls, value):
        if is_opaque_marker(value):
            return value  # The writer verifies this marker against the existing row.
        try:
            return dump_agent_tool_configs(value)
        except ToolConfigPolicyError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("hangup_policy_json")
    @classmethod
    def _check_hangup_policy(cls, value):
        if is_opaque_marker(value):
            return value
        try:
            return dump_agent_hangup_policy(value)
        except HangupPolicyConfigError as exc:
            raise ValueError(str(exc)) from exc

class AgentOut(BaseModel):
    """Full agent row as stored in agents.db. Declares every column so attaching this
    as a response_model never drops a field (wire-compatible with the raw rows we
    returned before). The is_* flags stay int 0/1 — existing consumers depend on that
    shape, so they are NOT coerced to bool."""
    @model_validator(mode="before")
    @classmethod
    def _public_settings(cls, value):
        if not isinstance(value, dict):
            return value
        from src.core.agent_text_markers import owns_text
        row = public_agent_row(value)
        for field in ("greeting", "prompt"):
            if not owns_text(value, field):
                row[field + "_owned_at"] = None
        return row

    avatar_preset: str | None = None
    avatar_image: str | None = None
    id: str
    slug: str
    display_name: str
    extension: str | None = None
    role_label: str | None = None
    provider: str
    voice: str | None = None
    greeting: str | None = None
    prompt: str
    greeting_owned_at: str | None = None
    prompt_owned_at: str | None = None
    tools_json: str | None = None
    tool_configs_json: str | None = None
    hangup_policy_json: str | None = None
    # NOTE: not read at runtime — MCP is configured globally, not per-agent (audit LOW-T2). Stored/round-tripped only.
    mcp_json: str | None = None
    audio_profile: str | None = None
    extra_json: str | None = None
    is_operator_managed: int
    is_active: int
    is_default: int
    source_file: str | None = None
    created_at: str
    updated_at: str
    notes: str | None = None
    email_recipient: str | None = None
    email_from: str | None = None
    email_enabled: bool | None = None

class AgentSaveResponse(AgentOut):
    save_receipt: dict | None = Field(default=None, exclude_if=lambda value: value is None)


class AgentSummaryResponse(BaseModel):
    active_agents: int
    active_calls: int
    total_routed: int
    total_transfers: int

class AgentStatsBatchItem(BaseModel):
    slug: str
    calls: int
    transfers: int
    avg_duration_seconds: float
    last_call: str | None = None

class DistributionItem(BaseModel):
    context_name: str
    count: int

class RoutingMethodsResponse(BaseModel):
    ai_agent: int
    ai_context: int
    default: int
    unknown: int

class AgentStatsResponse(BaseModel):
    calls_30d: int
    last_call: str | None = None

class DialplanResponse(BaseModel):
    dialplan: str
    extension: str
    stasis_app: str


class StarterSetIn(BaseModel):
    provider: str | None = None
    pipeline: str | None = None
    assistant_name: str = "AVA"
    assistant_role: str = "voice assistant"
    receptionist_greeting: str | None = None


def _starter_target_from_config(config: dict) -> tuple[str, str | None]:
    """Choose the configured full-agent provider or pipeline for starter rows."""
    active_pipeline = str(config.get("active_pipeline") or "").strip()
    pipelines = config.get("pipelines") or {}
    providers = config.get("providers") or {}
    default_target = str(config.get("default_provider") or "").strip()

    from src.config.provider_instances import is_full_agent_provider

    def pipeline_profile_provider(pipeline_name: str) -> str:
        """Find a compatible full-agent provider for early profile resolution."""
        entry = pipelines.get(pipeline_name) or {}
        if not isinstance(entry, dict):
            return ""
        for role in ("tts", "stt", "llm"):
            component = str(entry.get(role) or "").strip()
            suffix = f"_{role}"
            candidate = component[:-len(suffix)] if component.endswith(suffix) else ""
            if candidate and is_full_agent_provider(candidate, providers.get(candidate)):
                return candidate
        return ""

    if default_target and is_full_agent_provider(
        default_target, providers.get(default_target)
    ):
        return default_target, None
    if default_target in pipelines:
        return pipeline_profile_provider(default_target), default_target
    if active_pipeline and active_pipeline in pipelines:
        return pipeline_profile_provider(active_pipeline), active_pipeline
    return default_target, None

def _viewer_agents(slug=None):
    from assistant.tools.agents import _rows
    rows = _rows(slug=slug, limit=-1)
    # The editor's display name and descriptions are unrestricted operator text.
    # Only routing identifiers and operational flags belong in this view.
    return [{"slug": display_id(row["slug"]), "display_name": display_id(row["slug"]),
             "provider": display_id(row["provider"]) if row["provider"] else None,
             "is_active": bool(row["is_active"]), "is_default": bool(row["is_default"])} for row in rows]


@router.get("/agents", response_model=list[AgentOut])
@policy(cap("config.read"))
def list_agents(principal: Principal = Depends(get_principal)):
    if not principal.is_admin:
        return JSONResponse(_viewer_agents())
    return _store().list_all()

@router.get("/agents/templates")
def templates():
    with open(TEMPLATES_PATH) as f:
        return json.load(f)


@router.post("/agents/starter-set")
def create_starter_set(body: StarterSetIn):
    provider = (body.provider or "").strip()
    pipeline = (body.pipeline or "").strip() or None
    if not provider and not pipeline:
        try:
            from api.config import _read_merged_config_dict
            config = _read_merged_config_dict() or {}
        except Exception:
            config = {}
        provider, pipeline = _starter_target_from_config(config)
    if not provider and not pipeline:
        raise HTTPException(422, "configure a provider or pipeline before creating starter agents")
    return seed_starter_agents(
        _store(),
        provider=provider,
        pipeline=pipeline,
        assistant_name=body.assistant_name,
        assistant_role=body.assistant_role,
        receptionist_greeting=body.receptionist_greeting,
        legacy_contexts=merged_effective_contexts(_yaml_path(), _contexts_dir()),
    )

@router.get("/agents/summary", response_model=AgentSummaryResponse)
async def summary():
    """KPI summary: active agents, active calls (from engine), total routed, total transfers."""
    store = _store()
    active_agents = store.count_active()

    total_routed = 0
    total_transfers = 0
    if os.path.exists(CALL_HISTORY_DB):
        try:
            with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
                total_routed = c.execute(f"SELECT COUNT(*) FROM call_records WHERE {ordinary_call_predicate(c)}").fetchone()[0]
                total_transfers = c.execute(
                    f"SELECT COUNT(*) FROM call_records WHERE {ordinary_call_predicate(c)} AND outcome='transferred'"
                ).fetchone()[0]
        except sqlite3.OperationalError:
            pass

    active_calls = 0
    try:
        import aiohttp
        ai_engine_url = os.getenv("AI_ENGINE_HEALTH_URL", "http://localhost:15000")
        headers = {}
        health_token = (os.getenv("HEALTH_API_TOKEN") or "").strip()
        if health_token:
            headers["Authorization"] = f"Bearer {health_token}"
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{ai_engine_url}/sessions/stats",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=2),
            ) as resp:
                if resp.status == 200:
                    session_stats = await resp.json()
                    active_calls = session_stats.get("active_agent_calls", session_stats.get("active_calls", 0))
    except Exception:
        active_calls = 0

    return {
        "active_agents": active_agents,
        "active_calls": active_calls,
        "total_routed": total_routed,
        "total_transfers": total_transfers,
    }

@router.get("/agents/stats-batch", response_model=list[AgentStatsBatchItem])
def stats_batch():
    """Per-agent call stats for all agents in the store."""
    store = _store()
    agents = store.list_all()

    call_data: dict = {}
    if os.path.exists(CALL_HISTORY_DB):
        try:
            with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
                rows = c.execute(
                    "SELECT context_name, COUNT(*) c, "
                    "SUM(CASE WHEN outcome='transferred' THEN 1 ELSE 0 END) t, "
                    "AVG(duration_seconds) d, MAX(start_time) m "
                    f"FROM call_records WHERE {ordinary_call_predicate(c)} GROUP BY context_name"
                ).fetchall()
            # MED-A3: call_records.context_name holds the raw dialplan name (e.g.
            # "Tool_Example"), while agents are keyed by slug ("tool_example"). Fold
            # the per-context aggregates into slug buckets so per-agent stats match
            # the agent rows instead of silently under-counting legacy/non-slug-safe
            # names. Multiple raw names that map to one slug are merged (duration is a
            # call-weighted mean).
            acc: dict = {}  # slug -> [calls, transfers, dur_sum, dur_cnt, last]
            for ctx, cnt, transfers, avg_dur, last in rows:
                key = slugify(ctx) if ctx else ctx
                a = acc.setdefault(key, [0, 0, 0.0, 0, None])
                a[0] += cnt
                a[1] += (transfers or 0)
                if avg_dur is not None:
                    a[2] += avg_dur * cnt
                    a[3] += cnt
                if last and (a[4] is None or last > a[4]):
                    a[4] = last
            for key, (calls, transfers, dur_sum, dur_cnt, last) in acc.items():
                avg = (dur_sum / dur_cnt) if dur_cnt else None
                call_data[key] = (calls, transfers, avg, last)
        except sqlite3.OperationalError:
            pass

    result = []
    for agent in agents:
        slug = agent["slug"]
        if slug in call_data:
            cnt, transfers, avg_dur, last = call_data[slug]
            result.append({
                "slug": slug,
                "calls": cnt,
                "transfers": transfers,
                "avg_duration_seconds": round(avg_dur, 1) if avg_dur is not None else 0.0,
                "last_call": last,
            })
        else:
            result.append({
                "slug": slug,
                "calls": 0,
                "transfers": 0,
                "avg_duration_seconds": 0.0,
                "last_call": None,
            })
    return result

@router.get("/agents/distribution", response_model=list[DistributionItem])
def distribution():
    """Call distribution by context_name, ordered by count desc. Excludes NULL/empty names."""
    if not os.path.exists(CALL_HISTORY_DB):
        return []
    try:
        with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
            rows = c.execute(
                "SELECT context_name, COUNT(*) c FROM call_records "
                f"WHERE {ordinary_call_predicate(c)} AND context_name IS NOT NULL AND context_name != '' "
                "GROUP BY context_name ORDER BY c DESC"
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"context_name": ctx, "count": cnt} for ctx, cnt in rows]

@router.get("/agents/routing-methods", response_model=RoutingMethodsResponse)
def routing_methods():
    """Routing method breakdown: ai_agent, ai_context, default, unknown (NULL/other)."""
    result = {"ai_agent": 0, "ai_context": 0, "default": 0, "unknown": 0}
    if not os.path.exists(CALL_HISTORY_DB):
        return result
    try:
        with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
            rows = c.execute(
                f"SELECT routing_method, COUNT(*) FROM call_records WHERE {ordinary_call_predicate(c)} GROUP BY routing_method"
            ).fetchall()
    except sqlite3.OperationalError:
        # The routing_method column may not exist yet on a freshly-upgraded install
        # (the engine/CallHistoryStore migration adds it on first use). Count existing
        # rows as 'unknown' so the panel agrees with the other dashboards instead of
        # hiding historical calls. If even the table is absent, fall through to zeros.
        try:
            with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
                result["unknown"] = c.execute(f"SELECT COUNT(*) FROM call_records WHERE {ordinary_call_predicate(c)}").fetchone()[0]
        except sqlite3.OperationalError:
            pass
        return result
    for method, cnt in rows:
        if method in ("ai_agent", "ai_context", "default"):
            result[method] += cnt
        else:
            result["unknown"] += cnt
    return result


def _normalize_caller_languages(data: dict, previous: dict | None = None) -> None:
    try:
        extra = json.loads(data.get("extra_json") or "{}")
    except (ValueError, TypeError):
        return  # Preserve the existing handling of opaque legacy configuration.
    if isinstance(extra, dict) and "input_language_codes" in extra:
        try:
            extra["input_language_codes"] = normalize_input_language_codes(extra["input_language_codes"])
        except ValueError as exc:
            # Restored invalid hints already fall back to automatic detection.
            # Allow unrelated edits, but never introduce or change an invalid value.
            if previous:
                try:
                    old = json.loads(previous.get("extra_json") or "{}")
                except (ValueError, TypeError):
                    old = None
                if (isinstance(old, dict) and "input_language_codes" in old
                        and json.dumps(old["input_language_codes"]) == json.dumps(extra["input_language_codes"])):
                    return
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        data["extra_json"] = json.dumps(extra, ensure_ascii=False)


def _validate_agent_inactivity(data: dict) -> None:
    """Validate restored values and the same resource scope used by new calls."""
    from src.core.no_input_fallback import validate_fallback_policy, fallback_destination
    from src.tools.runtime_config import resolve_agent_tool_config
    from services.onboarding import effective_config
    try:
        extra = json.loads(data.get("extra_json") or "{}")
    except (ValueError, TypeError):
        return  # Preserve existing opaque/legacy JSON behavior.
    raw = extra.get("no_input") if isinstance(extra, dict) else None
    if not isinstance(raw, dict) or not {"timeout_action", "fallback_destination", "transfer_message"}.intersection(raw):
        return
    try:
        validate_fallback_policy(raw)
        if raw.get("timeout_action") == "transfer":
            config = resolve_agent_tool_config(effective_config(), data.get("tool_configs_json")).config
            fallback_destination(config, raw["fallback_destination"].strip())
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, "Invalid inactivity fallback: choose an available destination within this Agent's transfer scope and a valid message") from None

def _validate_agent_completion(data: dict, previous: dict | None = None) -> None:
    from src.tools.runtime_config import normalize_agent_tool_configs, resolve_agent_tool_config
    from services.onboarding import effective_config
    try:
        raw = json.loads(data.get("tool_configs_json") or "{}")
    except (ValueError, TypeError):
        return  # Already-restored opaque historical policies must round-trip.
    if not isinstance(raw, dict) or "hangup_call" not in raw:
        return
    if previous is not None:
        try:
            old = json.loads(previous.get("tool_configs_json") or "{}")
            if isinstance(old, dict) and old.get("hangup_call") == raw["hangup_call"]:
                return  # Preserve unchanged stale selections; runtime remains fail closed.
        except (ValueError, TypeError):
            pass
    try:
        policies = normalize_agent_tool_configs(raw)
        policy = policies.get("hangup_call") or {}
        if not policy:
            return
        config = resolve_agent_tool_config(effective_config(), data.get("tool_configs_json")).config
        effective = config["tools"]["hangup_call"]["completion"]
        requested = policy.get("default_next_step", "hangup")
        if requested != "hangup" and requested != effective["default_next_step"]:
            raise ValueError("Default must be an approved, scoped destination without an opt-in requirement")
        if set(policy.get("destination_keys", [])) - set(effective["destination_keys"]):
            raise ValueError("Completion destinations must be globally approved and inside the Agent transfer scope")
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(422, str(exc)) from None

@router.post("/agents", status_code=201, response_model=AgentOut)
def create_agent(body: AgentIn, request: Request):
    try:
        data = restore_agent_fields(body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not _engine_ok(data.get("provider"), data.get("extra_json")):
        raise HTTPException(422, "agent must have a provider or a pipeline")
    _normalize_caller_languages(data)
    _validate_agent_inactivity(data)
    from migrations.m4_agent_text import mark_editor_fields
    mark_editor_fields(data, body.model_fields_set, modes=body.text_modes)
    _validate_agent_completion(data)
    data["provider"] = (data.get("provider") or "").strip()
    try:
        # Check references and commit under the lock that YAML deletes take.
        with configuration_lock:
            assert_agent_references(data.get("provider"), data.get("extra_json"))
            return store_operation(_store_for_agent_write(), "create", data.pop("slug", None), data)[0]
    except AgentReferenceError as exc:
        return exc.response()
    except ValueError as e:
        raise HTTPException(422, str(e)) from e

def patch_agent(slug: str, body: AgentPatch):
    store = _store_for_agent_write()
    try:
        with collect_receipt() as receipt:
            result, _ = audit_mutation(store, lambda: _patch_agent(store, slug, body), slug=slug,
                                       actor=current_actor(), summary="Agent updated")
    except AgentReferenceError as exc:
        return exc.response()
    return attach_receipt(result, receipt)


# Registered with PrivateInputRoute so a request validation error keeps the field
# location and error type but does not echo the submitted value back to the client.
router.add_api_route(
    "/agents/{slug}", patch_agent, methods=["PATCH"], response_model=AgentSaveResponse,
    route_class_override=PrivateInputRoute,
)


def _patch_agent(store, slug, body):
    existing = store.get_by_slug(slug)
    if not existing:
        raise HTTPException(404, "agent not found")
    # Apply exactly the fields the client sent (exclude_unset), INCLUDING explicit
    # nulls — sending tools_json/extra_json/mcp_json=null must clear the column, so
    # the engine doesn't keep serving stale config (e.g. an old pipeline after the
    # agent is switched to a provider). Unsent fields are left untouched.
    try:
        fields = restore_agent_fields(body.model_dump(exclude_unset=True), existing)
        for key in ("email_recipient", "email_from"):
            if key in fields and fields[key] != existing.get(key):
                try:
                    _validate_optional_email(fields[key])
                except ValueError:
                    raise ValueError("Invalid agent email address") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if "provider" in fields or "extra_json" in fields:
        eff_provider = fields.get("provider", existing.get("provider"))
        eff_extra = fields.get("extra_json", existing.get("extra_json"))
        if not _engine_ok(eff_provider, eff_extra):
            raise HTTPException(422, "agent must have a provider or a pipeline")
        # audit_mutation holds the shared writer lock here.
        assert_agent_references(eff_provider, eff_extra, existing)
    if "provider" in fields:
        fields["provider"] = (fields["provider"] or "").strip()
    if "extra_json" in fields or "tool_configs_json" in fields:
        _normalize_caller_languages(fields, existing)
        _validate_agent_inactivity({**existing, **fields})
        _validate_agent_completion({**existing, **fields}, existing)
    from migrations.m4_agent_text import mark_editor_fields
    mark_editor_fields(fields, body.model_fields_set, existing, modes=body.text_modes)
    # Greeting is nullable on the public PATCH contract. Ownership hashes treat
    # NULL and blank alike, so retain explicit NULL without releasing the
    # deliberate clear that protects this field from legacy text reconciliation.
    if "greeting" in body.model_fields_set and body.greeting is None and not body.text_modes.get("greeting"):
        fields["greeting"] = None
    return store_operation(store, "update", slug, fields)[0]


@router.post("/agents/{slug}/default", response_model=AgentOut)
def set_default(slug: str):
    store = _store_for_agent_write()
    if not store.get_by_slug(slug):
        raise HTTPException(404)
    store_operation(store, "set_default", slug, {})
    return store.get_by_slug(slug)

@router.delete("/agents/{slug}", status_code=204)
def delete_agent(slug: str, request: Request):
    store = _store_for_agent_write()
    row = store.get_by_slug(slug)
    if not row:
        raise HTTPException(404)
    if row["is_default"] and store.count_active() > 1:
        promoted, _ = store_operation(store, "delete", slug, {})
        request.app.state.last_default_promotion = promoted   # A4 banner source
    else:
        store_operation(store, "delete", slug, {})

# NOTE: declared AFTER all literal /agents/... GET routes (templates, summary,
# stats-batch, distribution, routing-methods) so the {slug} path param does not
# shadow them. FastAPI matches in declaration order.
@router.get("/agents/{slug}", response_model=AgentOut)
@policy(cap("config.read"))
def get_agent(slug: str, principal: Principal = Depends(get_principal)):
    if not principal.is_admin:
        rows = _viewer_agents(slug)
        if not rows:
            raise HTTPException(404, "agent not found")
        return JSONResponse(rows[0])
    row = _store().get_by_slug(slug)
    if not row:
        raise HTTPException(404, "agent not found")
    return row

@router.get("/agents/{slug}/stats", response_model=AgentStatsResponse)
def stats(slug: str):
    row = _store().get_by_slug(slug)
    if not row:
        raise HTTPException(404)
    if not os.path.exists(CALL_HISTORY_DB):
        return {"calls_30d": 0, "last_call": None}
    # Match the slug, the original name, AND any raw context_name that slugifies to
    # this slug (call_records store the raw context_name, e.g. "Tool_Example" /
    # "TOOL-EXAMPLE"). Fold via a SQLite custom function so we mirror stats-batch's
    # slug bucketing instead of under-counting legacy/non-slug-safe names (CodeRabbit
    # Major; cf. MED-A3). Parameterized only — no value interpolation into SQL.
    names = tuple({slug, row.get("display_name")} - {None})
    placeholders = ",".join("?" * len(names))
    # LOW-CH2: guard like the sibling endpoints so a missing call_records table
    # (file exists but engine never ran) degrades to zeros instead of a 500.
    try:
        with sqlite3.connect(f"file:{CALL_HISTORY_DB}?mode=ro", uri=True) as c:
            c.create_function("agent_slug", 1, lambda v: slugify(v) if v else None)
            calls = c.execute(
                f"SELECT COUNT(*) FROM call_records "
                f"WHERE {ordinary_call_predicate(c)} AND (context_name IN ({placeholders}) OR agent_slug(context_name)=?) "
                "AND start_time >= datetime('now','-30 days')", (*names, slug)).fetchone()[0]
            last = c.execute(
                f"SELECT MAX(start_time) FROM call_records "
                f"WHERE {ordinary_call_predicate(c)} AND (context_name IN ({placeholders}) OR agent_slug(context_name)=?)",
                (*names, slug)).fetchone()[0]
    except sqlite3.OperationalError:
        return {"calls_30d": 0, "last_call": None}
    return {"calls_30d": calls, "last_call": last}

@router.get("/agents/{slug}/dialplan", response_model=DialplanResponse)
def dialplan(slug: str):
    row = _store().get_by_slug(slug)
    if not row:
        raise HTTPException(404)
    if not row.get("is_active"):
        raise HTTPException(409, "Activate this Agent before routing calls to it")
    from services.onboarding import effective_config
    from services.dialplan import agent_dialplan, stasis_app
    ext = row["extension"] or "s"
    context = "from-internal-custom" if row["extension"] else f"from-ai-agent-{slug}"
    try:
        app = stasis_app(effective_config())
        text = agent_dialplan(slug, app, context=context, extension=ext)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"dialplan": text, "extension": ext, "stasis_app": app}


@router.get("/agents-migration/status")
def migration_status(request: Request):
    store = _store()
    drift = current_drift(store, _yaml_path(), _contexts_dir())
    return {
        "migration": getattr(request.app.state, "agents_migration_result", None),
        "drift": drift,
        "last_default_promotion": getattr(request.app.state, "last_default_promotion", None),
    }

@router.post("/agents-migration/acknowledge")
def migration_ack():
    acknowledge_drift(_store(), _yaml_path(), _contexts_dir())
    return {"ok": True}

# First-class store columns a context maps onto directly. Everything else in the
# context (e.g. pipeline, background_music, disable flags) goes into extra_json — the
# same split run_migration() uses, kept symmetric with export_agents_yaml.export_yaml.
_RECONCILE_FIRST_CLASS = {
    "provider", "prompt", "voice", "greeting", "extension", "role_label", "notes",
    "email_recipient", "email_from", "email_enabled", "tools", "audio_profile",
    "profile", "tool_configs", "tool_overrides", "hangup_policy",
}


def _context_to_agent_fields(ctx: dict) -> dict:
    """Map a merged YAML context dict to AgentsStore create/update kwargs, mirroring
    run_migration()'s field handling (tools->tools_json, profile/audio_profile,
    leftover keys->extra_json) plus the per-context operator/email fields that
    export_agents_yaml emits. Inverse of export_yaml so a round-trip is lossless."""
    extra = {k: v for k, v in ctx.items() if k not in _RECONCILE_FIRST_CLASS}
    fields = {
        "provider": ctx.get("provider") or "",
        "prompt": ctx.get("prompt"),
        "voice": ctx.get("voice"),
        "greeting": ctx.get("greeting"),
        "extension": ctx.get("extension"),
        "role_label": ctx.get("role_label"),
        "notes": ctx.get("notes"),
        "email_recipient": ctx.get("email_recipient"),
        "email_from": ctx.get("email_from"),
        "email_enabled": ctx.get("email_enabled"),
        "tools_json": json.dumps(ctx["tools"]) if ctx.get("tools") else None,
        "tool_configs_json": dump_agent_tool_configs(
            merge_legacy_tool_overrides(
                ctx.get("tool_configs"), ctx.get("tool_overrides")
            )
        ),
        "hangup_policy_json": dump_agent_hangup_policy(ctx.get("hangup_policy")),
        "audio_profile": ctx.get("profile") or ctx.get("audio_profile"),
        "extra_json": json.dumps(extra) if extra else None,
    }
    return fields


@router.post("/agents-migration/reconcile")
def migration_reconcile():
    """Re-import YAML contexts: upsert by slug (spec §11 'Import YAML changes').

    MED-A2: runs the same _engine_ok validation create/patch use (an unroutable
    context — neither provider nor pipeline — is skipped, not silently created) and
    imports the full field set, not just prompt. Upsert keeps the slug stable, so an
    update is never a destructive recreate."""
    # This endpoint is the explicit operator-controlled import path and imports
    # the complete merged Context set; unlike ordinary CRUD it cannot shadow a
    # pending migration with an unrelated manual Agent.
    store = _store()
    from migrations.m4_agent_text import run_pending
    with store:
        result = audit_mutation(store, lambda: _reconcile_agents(store), actor=current_actor(),
                                summary="Reconcile agents with legacy contexts")[0]
    run_pending(db_path=store.db_path)
    return result


def _reconcile_agents(store):
    from src.core.agent_text_markers import owns_text, text_hash
    merged = merged_effective_contexts(_yaml_path(), _contexts_dir())
    changed = []
    skipped = []
    # Finding 2: reconcile must be collision-safe like the one-time migration.
    # Two contexts can slugify to the same value (e.g. "Sales-East" and "sales_east"
    # -> "sales_east"); matching only on slugify(key) would make the second context
    # overwrite the first agent and orphan the migration-created "sales_east_2" row.
    # Map each context to ITS OWN agent by original name (display_name == key, what the
    # migration stored), and mint new slugs with the SAME disambiguation helper the
    # migration uses (DRY), seeded with the slugs already in the DB.
    existing_by_name = {a["display_name"]: a for a in store.list_all()}
    seen_slugs = {a["slug"] for a in store.list_all()}
    for key, ctx in merged.items():
        src = ctx.pop("_source_file", None)
        existing = existing_by_name.get(key)
        slug_key = existing["slug"] if existing else slugify(key)
        try:
            fields = _context_to_agent_fields(ctx)
            _normalize_caller_languages(fields)
        except HTTPException as exc:
            skipped.append((slug_key, exc.detail))
            continue
        except (ToolConfigPolicyError, HangupPolicyConfigError) as exc:
            skipped.append((slug_key, f"invalid tool configuration: {exc}"))
            continue
        if existing:
            for field in ("greeting", "prompt"):
                released = (not existing.get(field + "_owned_at") and not existing.get(field)
                            and existing.get(field + "_owned_hash") == text_hash(None))
                if owns_text(existing, field) or released:
                    fields[field] = existing[field]
        if not fields["prompt"] and not (existing and (owns_text(existing, "prompt")
                                                      or existing.get("prompt_owned_hash") == text_hash(None))):
            skipped.append((slug_key, "missing prompt"))
            continue
        if not _engine_ok(fields["provider"], fields["extra_json"]):
            skipped.append((slug_key, "no provider or pipeline"))
            continue
        # CodeRabbit Minor: reconcile bypasses the AgentIn/AgentPatch pydantic email
        # validation, so validate email_recipient/email_from here with the same
        # EmailValidator (MED-E1/H3) before persisting; skip invalid rather than
        # writing a bad address the call path would later reject.
        try:
            fields["email_recipient"] = _validate_optional_email(fields["email_recipient"])
            fields["email_from"] = _validate_optional_email(fields["email_from"])
        except ValueError:
            skipped.append((slug_key, "invalid email"))
            continue
        if existing is None:
            new_slug = disambiguate_slug(key, seen_slugs)
            store_operation(store, "create", new_slug, dict(display_name=key, is_operator_managed=0,
                                                            source_file=src, **fields))
            changed.append(("added", new_slug))
        elif any(existing.get(k) != v for k, v in fields.items()):
            store_operation(store, "update", slug_key, fields)
            changed.append(("updated", slug_key))
    acknowledge_drift(store, _yaml_path(), _contexts_dir())
    return {"changed": changed, "skipped": skipped}
