"""Prepare the exact proposed edits and apply them through the audited writers."""

from copy import deepcopy
import json

import yaml

from services.config_diff import MISSING, get_path


CREATE_ROUTING_PATHS = frozenset({"is_active", "is_default"})


def creation_routing(db):
    """Predict the ordinary active-agent creation without changing routing."""
    if db is None:
        return {"is_active": True, "is_default": True}
    active, defaults, active_defaults = db.execute(
        "SELECT COUNT(*) FILTER (WHERE is_active=1), COUNT(*) FILTER (WHERE is_default=1), "
        "COUNT(*) FILTER (WHERE is_active=1 AND is_default=1) FROM agents"
    ).fetchone()
    if defaults != active_defaults or active_defaults != int(active > 0):
        # Repairing a third agent would add a routing change outside this proposal.
        raise ValueError("agent_routing_needs_repair")
    return {"is_active": True, "is_default": active == 0}


def read_creation_routing():
    from services.agent_writes import _agent_reader

    with _agent_reader() as db:
        return creation_routing(db)


def reviewed_routing(changes):
    flags = {}
    for change in changes:
        path = change["path"]
        if path in CREATE_ROUTING_PATHS:
            before = change["before"]
            if (not isinstance(before, dict) or set(before) != {"missing"} or before["missing"] is not True
                    or type(change["after"]) is not bool or path in flags):
                raise ValueError("invalid_create_routing")
            flags[path] = change["after"]
    if flags.keys() != CREATE_ROUTING_PATHS or flags["is_active"] is not True:
        raise ValueError("invalid_create_routing")
    return flags


def prepare(kind, target, requested, *, validate_only=True):
    """Translate operator-facing keys into the journal's field names, without persisting."""
    if validate_only is not True:
        raise ValueError("session_approval_required")
    from api import config
    from services.agent_files import _inventory
    from services.agent_writes import agent_snapshot

    if not isinstance(requested, dict):
        raise ValueError("invalid_proposal")
    cfg = config._read_merged_config_dict()
    if kind == "setting_change" and target == "yaml":
        if len(requested) != 1 or not set(requested) <= {"barge_in", "vad"}:
            raise ValueError("not_proposable")
        section, fields = next(iter(requested.items()))
        if not isinstance(fields, dict):
            raise ValueError("invalid_proposal")
        from src.config import BargeInConfig, VADConfig

        model = VADConfig if section == "vad" else BargeInConfig
        if not set(fields) <= model.model_fields.keys() or any(
            "." in key for key in fields
        ):
            raise ValueError("not_proposable")
        document = cfg
        wanted = {f"{section}.{key}": value for key, value in fields.items()}
    elif kind in ("agent_create", "agent_update") and target.startswith("agent:"):
        document = agent_snapshot(target[6:])
        if (kind == "agent_create") == bool(document):
            raise ValueError("agent_target_changed")
        if set(requested) - {
            "display_name",
            "engine",
            "voice",
            "greeting",
            "prompt",
            "tools",
            "advanced",
        }:
            raise ValueError("not_proposable")
        if kind == "agent_create" and not all(
            requested.get(key) for key in ("display_name", "engine")
        ):
            raise ValueError("invalid_proposal")
        wanted = {
            k: v
            for k, v in requested.items()
            if k in ("display_name", "voice", "greeting", "prompt")
        }
        advanced = requested.get("advanced", {})
        if not isinstance(advanced, dict) or set(advanced) - {
            "role_label",
            "audio_profile",
        }:
            raise ValueError("not_proposable")
        wanted.update(advanced)
        if kind == "agent_create":
            wanted.update(read_creation_routing())
        if "engine" in requested or "tools" in requested:
            engines, tools = _inventory(cfg)
            if "engine" in requested:
                key = requested["engine"]
                kinds = [k for k, name in engines if name == key]
                if len(kinds) != 1:
                    raise ValueError("unknown_engine")
                wanted["provider"] = key if kinds == ["provider"] else ""
                extra = document.get("extra_json")
                if extra is not None and (
                    not isinstance(extra, dict) or "secret" in extra
                ):
                    raise ValueError("unreadable_engine")
                if kinds == ["pipeline"] or (extra and "pipeline" in extra):
                    wanted["extra_json.pipeline"] = (
                        key if kinds == ["pipeline"] else MISSING
                    )
            if "tools" in requested:
                names = requested["tools"]
                if not isinstance(names, list) or any(
                    not isinstance(name, str) or name not in tools for name in names
                ):
                    raise ValueError("unknown_tool")
                wanted["tools_json"] = names
    else:
        raise ValueError("not_proposable")
    changes = []
    for path, value in wanted.items():
        before = get_path(document, path)
        if before != value or type(before) is not type(value):
            changes.append(dict(path=path, before=before, after=value))
    if not changes:
        raise ValueError("no_changes")
    _validated(kind, target, changes, document, cfg)
    return changes


def _validated(kind, target, changes, document, cfg):
    """Return the validated write payload, preserving every field outside the diff."""
    from api import config
    from api.agents import AgentIn, AgentPatch
    from services.agent_files import _inventory
    from src.config import BargeInConfig, VADConfig

    if kind == "setting_change":
        if target != "yaml":
            raise ValueError("not_proposable")
        desired = deepcopy(cfg)
        for change in changes:
            section, sep, key = change["path"].partition(".")
            model = {"vad": VADConfig, "barge_in": BargeInConfig}.get(section)
            if not sep or model is None or key not in model.model_fields:
                raise ValueError("not_proposable")
            if get_path(cfg, change["path"]) != change["before"]:
                raise ValueError("target_changed")
            desired.setdefault(section, {})[key] = change["after"]
            model.model_validate(desired[section])
        content = yaml.safe_dump(desired, sort_keys=False)
        config._assert_tool_emails_valid(content)
        config._validate_ai_agent_config(content)
        return desired

    if kind == "agent_create":
        reviewed_routing(changes)
    fields = {}
    engines, tools = _inventory(cfg)
    for change in changes:
        key, value = change["path"], change["after"]
        if get_path(document, key) != change["before"]:
            raise ValueError("target_changed")
        if kind == "agent_create" and key in CREATE_ROUTING_PATHS:
            continue
        if key == "extra_json.pipeline":
            extra = deepcopy(document.get("extra_json") or {})
            if not isinstance(extra, dict) or "secret" in extra:
                raise ValueError("unreadable_engine")
            if value == MISSING:
                extra.pop("pipeline", None)
            elif ("pipeline", value) in engines:
                extra["pipeline"] = value
            else:
                raise ValueError("unknown_engine")
            fields["extra_json"] = json.dumps(extra) if extra else None
        elif key == "tools_json":
            if not isinstance(value, list) or any(
                not isinstance(n, str) or n not in tools for n in value
            ):
                raise ValueError("unknown_tool")
            fields[key] = json.dumps(value)
        elif key in {
            "display_name",
            "provider",
            "voice",
            "greeting",
            "prompt",
            "role_label",
            "audio_profile",
        }:
            if value is not None and not isinstance(value, str):
                raise ValueError("invalid_proposal")
            if key == "provider" and value and ("provider", value) not in engines:
                raise ValueError("unknown_engine")
            fields[key] = value
        else:
            raise ValueError("not_proposable")
    if kind == "agent_create":
        fields.setdefault("prompt", "")
        AgentIn.model_validate(fields)
    elif kind == "agent_update":
        AgentPatch.model_validate(fields)
    else:
        raise ValueError("not_proposable")
    if kind == "agent_create" or "provider" in fields or "extra_json" in fields:
        effective_extra = (
            json.loads(fields["extra_json"] or "{}")
            if "extra_json" in fields
            else document.get("extra_json") or {}
        )
        pipeline = effective_extra.get("pipeline")
        provider = fields.get("provider", document.get("provider"))
        if not (
            ("pipeline", pipeline) in engines
            if pipeline
            else ("provider", provider) in engines
        ):
            raise ValueError("unknown_engine")
    return fields


def apply_bound(item, principal):
    from fastapi import HTTPException
    from services.route_policy import SESSION_APPROVAL, permits

    from services.chat_approval import approved_person

    actor = (
        principal
        if principal and permits(SESSION_APPROVAL, principal, "")
        else approved_person(
            principal, item.get("id"), item.get("version"), item.get("content_hash")
        )
    )
    if actor is None:
        raise HTTPException(403, "Access denied")
    actor_name = actor.name if actor is principal else f"{actor.name} via {principal.channel}"
    from api import config
    from api.agents import _store_for_agent_write
    from migrations.m4_agent_text import mark_editor_fields
    from services.agent_writes import agent_snapshot, store_operation
    from services.config_writers import write_yaml
    from services.revisions import Actor
    from services.config_state import read_file
    import settings

    kind, target = item["kind"], item["target"]
    cfg = config._read_merged_config_dict()
    options = dict(
        actor=Actor(actor_name, "assistant-approved", actor.id),
        approved_by=actor.id,
        summary=item["summary"],
        group_id=item["id"],
        require_history=True,
    )
    if kind == "setting_change":
        # Base configuration may contain unrelated secrets. Write only the approved
        # keys in the existing local override, leaving every other override intact.
        original = read_file(settings.LOCAL_CONFIG_PATH)
        local = config._safe_load_no_duplicates(original.decode()) or {}
        _validated(kind, target, item["changes"], cfg, cfg)
        for change in item["changes"]:
            section, field = change["path"].split(".")
            local[section] = {**(local.get(section) or {}), field: change["after"]}
        from services.config_state import file_hash

        return write_yaml(
            yaml.safe_dump(local, sort_keys=False),
            expected_hash=file_hash(original),
            **options,
        )
    slug = target.removeprefix("agent:")
    with _store_for_agent_write() as store:
        existing = store.get_by_slug(slug)
        if (kind == "agent_create") == bool(existing):
            raise ValueError("agent_target_changed")
        fields = _validated(
            kind, target, item["changes"], agent_snapshot(slug, agent_store=store), cfg
        )
        submitted = {change["path"] for change in item["changes"]}
        modes = {
            field: "builtin"
            for field in ("greeting", "prompt")
            if field in submitted and fields.get(field) == ""
        }
        mark_editor_fields(fields, submitted, existing, modes=modes)
        operation = "create" if kind == "agent_create" else "update"
        if kind == "agent_create":
            expected = reviewed_routing(item["changes"])

            def routing_matches():
                try:
                    return creation_routing(store.conn) == expected
                except ValueError:
                    return False

            options["precondition"] = routing_matches
        return store_operation(store, operation, slug, fields, expected_rev=item["base_rev"], **options)[1]
