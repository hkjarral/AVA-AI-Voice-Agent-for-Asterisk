"""Seven pinned passive tools. No remote-selected names, descriptions or calls."""

import asyncio
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
import time
import httpx
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from services import (
    frogman as connector,
    frogman_groups as groups,
    frogman_settings as settings,
)


class Refused(ValueError):
    pass


class ConnectionRefused(Refused):
    """Fixed connector outcome, never an upstream diagnostic or error body."""

    def __init__(self, reason, version=None):
        super().__init__("The phone system check could not finish.")
        self.reason = (
            reason
            if reason
            in {"untested_version", "authentication_failed", "certificate_untrusted"}
            else "unavailable"
        )
        self.version = (
            version
            if isinstance(version, str)
            and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}", version)
            else None
        )


def failure_notice(error):
    reason = error.reason if isinstance(error, ConnectionRefused) else "unavailable"
    if reason == "untested_version":
        version = (
            ("the installed Frogman is version " + error.version)
            if error.version
            else "the installed Frogman version could not be verified"
        )
        return (
            "FreePBX control is paused because "
            + version
            + "; AVA was tested with 2.9.2. Ask an administrator to open AVA Bot → Operations → Unlock full FreePBX control (optional) and use the tested version or wait for a reviewed AVA update. No PBX change was requested."
        )
    if reason == "authentication_failed":
        return "Frogman rejected AVA's access token. An administrator needs to create a new token, then save it in AVA Bot → Operations → Unlock full FreePBX control (optional) and run Test connection. Use a dedicated read-level credential. Never paste it into chat. No PBX change was requested."
    if reason == "certificate_untrusted":
        return "The phone system's HTTPS certificate is not trusted. Frogman access is paused. Ask an administrator to open AVA Bot → Operations → Unlock full FreePBX control (optional), check the address and certificate, and save the administrator-reviewed CA certificate if needed. Then run Test connection. Certificate verification stays on. No PBX change was requested."
    return "AVA could not read the phone system. Ask an administrator to open AVA Bot → Operations → Unlock full FreePBX control (optional) and run Test connection, then ask again. No PBX change was requested."


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ExtensionFilter(Empty):
    tech: Literal["pjsip", "sip", "dahdi", "iax2"] | None = None
    search: str | None = Field(default=None, max_length=80)


class Ring(Empty):
    id: str = Field(pattern=r"^[0-9]{1,15}$")


class ExtensionID(Empty):
    ext: str = Field(pattern=r"^[0-9]{1,15}$")


class Module(Empty):
    name: str = Field(pattern=r"^[a-zA-Z0-9_]{1,64}$")


# Names, schemas, local search descriptions and groups are reviewed source-owned
# constants. A remote catalog description never changes any of these.
TOOLS = {
    "fm_count_extensions": (
        "inventory_counts",
        Empty,
        "Count configured extensions by technology",
    ),
    "fm_count_trunks": (
        "inventory_counts",
        Empty,
        "Count configured trunks phone lines by technology and disabled state",
    ),
    "fm_list_extensions": (
        "extension_directory",
        ExtensionFilter,
        "Find configured extension phones by name or number",
    ),
    "fm_list_trunks": (
        "trunk_directory",
        Empty,
        "Find configured trunks phone lines by name and ID",
    ),
    "fm_list_ringgroups": (
        "ring_groups",
        Empty,
        "Find configured ring groups by number and description",
    ),
    "fm_get_ringgroup": (
        "ring_groups",
        Ring,
        "Read current ring group members and show manual steps to add or remove a member in FreePBX; grupo de timbrado, miembros",
    ),
    "fm_module_status": (
        "modules",
        Module,
        "Read installed FreePBX module version and status",
    ),
}

CONTEXT_NAME = "frogman_extension_context"
ASSISTANT_NAMES = frozenset(TOOLS) | {CONTEXT_NAME}


def person(principal):
    if (
        getattr(principal, "kind", None) == "user"
        and getattr(principal, "on_behalf_of", None) is None
        and not getattr(principal, "audience", None)
    ):
        return principal
    from services.chat_authority import ChatPrincipal, current

    if (
        isinstance(principal, ChatPrincipal)
        and principal.audience == "direct"
        and principal.group_id is None
        and principal.kind == "service"
        and principal.id == "gateway"
        and principal.on_behalf_of is not None
        and current(principal)
    ):
        return principal.on_behalf_of
    raise Refused("Current named human administrator permission is required.")


def _authority(principal):
    if not principal.has("config.read"):
        raise Refused("Current configuration-read permission is required.")
    actor = person(principal)
    if (
        actor.kind != "user"
        or not actor.is_admin
        or not actor.has("config.read")
        or actor.id.startswith("legacy:")
    ):
        raise Refused("Current named human administrator permission is required.")
    path = settings._path()
    if not path.is_file():
        raise Refused("Current named administrator storage is unavailable.")
    from services.accounts import _account

    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        db.row_factory = sqlite3.Row
        row = _account(
            db.execute("SELECT * FROM accounts WHERE id=?", (actor.id,)).fetchone()
        )
    if (
        not row
        or row.disabled
        or row.role != "admin"
        or not row.capabilities >= actor.capabilities
    ):
        raise Refused("Current named human administrator permission is required.")
    return actor, (
        row.id,
        row.token_version,
        row.session_generation,
        row.role,
        tuple(sorted(row.capabilities)),
    )


def _snapshot(principal, name):
    if name not in TOOLS:
        raise Refused("This Frogman tool is not reviewed for passive reads.")
    actor, stamp = _authority(principal)
    if name == "fm_get_ringgroup" and not principal.has("calls.content"):
        raise Refused(
            "Private ring-group member details require current content permission."
        )
    state = groups.public()
    group = TOOLS[name][0]
    if not any(r["id"] == group and r["enabled"] for r in state["groups"]):
        raise Refused("This passive Frogman group is disabled.")
    config = connector._configuration()
    if (
        not config.valid
        or not config.enabled
        or not config.origin
        or not config.token
        or state["connection_version"] != config.version
    ):
        raise Refused("The reviewed Frogman connection is unavailable.")
    return actor, stamp, state, config


def available_names(principal):
    try:
        _authority(principal)
        state = groups.public()
        enabled = {row["id"] for row in state["groups"] if row["enabled"]}
        config = connector._configuration()
        if (
            not enabled
            or not config.valid
            or not config.enabled
            or not config.origin
            or not config.token
            or state["connection_version"] != config.version
        ):
            return frozenset()
        names = {name for name, (group, _, _) in TOOLS.items() if group in enabled}
        if not principal.has("calls.content"):
            names.discard("fm_get_ringgroup")
        if "extension_directory" in enabled:
            names.add(CONTEXT_NAME)
        return frozenset(names)
    except (ValueError, OSError, sqlite3.Error):
        return frozenset()


def offered(principal, query, *, available=None):
    available = available_names(principal) if available is None else available
    words = set(re.findall(r"[a-z0-9]+", query.lower()))
    ranked = []
    search_specs = {
        **TOOLS,
        CONTEXT_NAME: (
            "extension_directory",
            ExtensionID,
            "Passive context for why extension phone cannot dial out outgoing calls",
        ),
    }
    for name in available:
        if name not in search_specs:
            continue
        description = search_specs[name][2]
        score = len(
            words & set(re.findall(r"[a-z0-9]+", (name + " " + description).lower()))
        )
        if score:
            ranked.append((-score, name))
    return [name for _, name in sorted(ranked)[:3]]


def can_offer(principal, name):
    return name in available_names(principal)


def _integer(value):
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,6}", value):
        value = int(value)
    if type(value) is not int or not 0 <= value <= 1000000:
        raise Refused("The passive result shape is unrecognized.")
    return value


def _text(value, limit=120):
    if (
        not isinstance(value, str)
        or len(value) > limit
        or any(unicodedata.category(c).startswith("C") for c in value)
    ):
        raise Refused("The passive result shape is unrecognized.")
    return value


def _numeric(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}", value):
        raise Refused("The passive result identity is unrecognized.")
    return value


def _tech(value):
    if value not in {"pjsip", "sip", "dahdi", "iax2", "custom"}:
        raise Refused("The passive technology is unrecognized.")
    return value


def _rows(data, key):
    rows = data.get(key)
    if (
        not isinstance(rows, list)
        or len(rows) > 100
        or any(type(r) is not dict for r in rows)
    ):
        raise Refused("The passive result exceeds its reviewed row limit.")
    return rows


def project(name, args, data):
    if type(data) is not dict:
        raise Refused("The passive result shape is unrecognized.")
    if name == "fm_count_extensions":
        rows = [
            {"tech": _tech(r.get("tech")), "count": _integer(r.get("count"))}
            for r in _rows(data, "by_tech")
        ]
        if _integer(data.get("total")) != sum(r["count"] for r in rows):
            raise Refused("The configured totals do not reconcile.")
        if len({r["tech"] for r in rows}) != len(rows):
            raise Refused("Configured technology counts are ambiguous.")
        return {"total": _integer(data["total"]), "by_tech": rows}
    if name == "fm_count_trunks":
        rows = []
        for r in _rows(data, "trunks"):
            if r.get("disabled") not in {"on", "off"}:
                raise Refused("The configured trunk state is unrecognized.")
            rows.append(
                {
                    "tech": _tech(r.get("tech")),
                    "disabled": r["disabled"],
                    "count": _integer(r.get("count")),
                }
            )
        if len({(r["tech"], r["disabled"]) for r in rows}) != len(rows):
            raise Refused("Configured trunk counts are ambiguous.")
        return {"trunks": rows}
    if name in {"fm_list_extensions", "fm_list_trunks", "fm_list_ringgroups"}:
        key = {
            "fm_list_extensions": "extensions",
            "fm_list_trunks": "trunks",
            "fm_list_ringgroups": "ringgroups",
        }[name]
        rows = _rows(data, key)
        if _integer(data.get("count")) != len(rows):
            raise Refused("The configured totals do not reconcile.")
        if key == "extensions" and set(data) != {"count", "extensions"}:
            raise Refused(
                "Extension directory completeness is unrecognized. Use FreePBX to verify this extension."
            )
        output = []
        for r in rows:
            if key == "extensions":
                output.append(
                    {
                        "extension": _numeric(r.get("extension")),
                        "name": _text(r.get("name")),
                        "tech": _tech(r.get("tech")),
                    }
                )
            elif key == "ringgroups":
                output.append(
                    {
                        "grpnum": _numeric(r.get("grpnum")),
                        "description": _text(r.get("description")),
                    }
                )
            else:
                identity = r.get("trunkid")
                identity = str(identity) if type(identity) is int else identity
                if r.get("disabled") not in {"on", "off"}:
                    raise Refused("The configured trunk state is unrecognized.")
                output.append(
                    {
                        "trunkid": _numeric(identity),
                        "name": _text(r.get("name")),
                        "tech": _tech(r.get("tech")),
                        "disabled": r["disabled"],
                    }
                )
        identity = {
            "extensions": "extension",
            "ringgroups": "grpnum",
            "trunks": "trunkid",
        }[key]
        if len({r[identity] for r in output}) != len(output):
            raise Refused("Configured directory identities are ambiguous.")
        return {"count": len(output), key: output}
    if name == "fm_get_ringgroup":
        if data.get("grpnum") != args["id"]:
            raise Refused("The returned ring group does not match the request.")
        members = data.get("members")
        strategy = data.get("strategy")
        # Numeric routing values require full private-content authority. They are
        # not asserted to be internal extensions; feature codes/raw fields refuse.
        if (
            not isinstance(members, list)
            or len(members) > 100
            or any(
                not isinstance(m, str) or not re.fullmatch(r"[0-9]{1,15}", m)
                for m in members
            )
        ):
            raise Refused(
                "This ring group has routing details outside the reviewed private projection. Use FreePBX."
            )
        if len(members) != len(set(members)) or _integer(
            data.get("member_count")
        ) != len(members):
            raise Refused("The member list is ambiguous.")
        if strategy not in {
            "ringall",
            "ringall-prim",
            "hunt",
            "hunt-prim",
            "memoryhunt",
            "memoryhunt-prim",
            "firstavailable",
            "firstnotonphone",
        }:
            raise Refused("This ring strategy is unrecognized.")
        return {
            "grpnum": args["id"],
            "description": _text(data.get("description")),
            "members": members,
            "member_count": len(members),
            "strategy": strategy,
        }
    if name == "fm_module_status":
        if (
            data.get("name") != args["name"].lower()
            or data.get("status")
            not in {"enabled", "disabled", "not_installed", "broken"}
            or type(data.get("directory_exists")) is not bool
        ):
            raise Refused("The returned module identity or state is unrecognized.")
        version = data.get("version")
        if not isinstance(version, str) or not re.fullmatch(
            r"[0-9A-Za-z_.+-]{1,64}", version
        ):
            raise Refused("The module version is unrecognized.")
        return {
            "name": data["name"],
            "version": version,
            "status": data["status"],
            "directory_exists": data["directory_exists"],
        }
    raise Refused("This tool is not a reviewed passive read.")


MANUAL_MEMBER_STEPS = (
    "In FreePBX, open Applications → Ring Groups and choose the ring group number.",
    "Compare the Extension List with the members you want. Edit the list there and select Submit.",
    "Select Apply Config. Reopen the ring group and verify the saved members.",
)


def membership_instructions(result):
    data = result["data"]
    members = ", ".join(data["members"]) or "none"
    return "\n".join((
        f"Ring group {data['grpnum']}. Current members: {members}. AVA made no change.",
        "AVA can’t make this change safely in this version, because Frogman can’t confirm the list wasn’t changed by someone else in the meantime.",
        *(f"{index}. {step}" for index, step in enumerate(MANUAL_MEMBER_STEPS, 1)),
    ))


def member_binding(principal):
    """Pin the named account, its permissions and the selected connection/group revisions."""
    try:
        _, stamp, state, config = _snapshot(principal, "fm_get_ringgroup")
        return stamp, state["version"], config.version
    except (ValueError, OSError, sqlite3.Error):
        return None


async def read(principal, name, params, *, transport=None, expected_versions=None):
    acquired = False
    try:
        async with asyncio.timeout(connector.TIMEOUT):
            actor, stamp, state, config = await asyncio.to_thread(
                _snapshot, principal, name
            )
            if expected_versions is not None and expected_versions != (state["version"], config.version):
                raise Refused("The selected phone system or ring group settings changed. Reload and try again.")
            args = TOOLS[name][1].model_validate(params).model_dump(exclude_none=True)
            if not connector._slots.acquire(blocking=False):
                raise Refused("Phone system checks are busy. Try again shortly.")
            acquired = True

            async def recheck():
                if await asyncio.to_thread(_snapshot, principal, name) != (
                    actor,
                    stamp,
                    state,
                    config,
                ):
                    raise Refused(
                        "Your access or the selected phone system changed during the check."
                    )

            try:
                payload = await connector.passive_read(
                    config, name, args, recheck=recheck, transport=transport
                )
            except connector.CatalogFailure as error:
                # A failed response still cannot disclose after access/target changes.
                await recheck()
                raise ConnectionRefused(str(error), error.version) from None
            result = project(name, args, payload.get("data"))
            from assistant.redaction import redact_for

            result = redact_for(actor, result, source=payload.get("data"))
            await recheck()
            return {
                "tool": name,
                "observed_at": int(time.time()),
                "data": result,
                "limitations": "Saved phone system settings or previously recorded module information only. This does not show whether calls can connect, phones can be reached or routes work. Source: Frogman 2.9.2.",
            }
    except Refused:
        raise
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        sqlite3.Error,
        TimeoutError,
        httpx.HTTPError,
        httpx.StreamError,
        RecursionError,
    ):
        raise Refused(
            "The passive check is unavailable; no PBX change was requested."
        ) from None
    finally:
        if acquired:
            connector._slots.release()


def missing_operator_operand(name, args, question):
    # Named selectors/filter values must be verbatim operator operands, never
    # invented from a remote result. This is literal grounding, not a verb gate.
    if name not in ASSISTANT_NAMES or not isinstance(args, dict):
        return False
    return any(
        isinstance(value, str)
        and value
        and not re.search(
            r"(?<![\w./@:+;-])" + re.escape(value) + r"(?![\w/@:+;-]|\.(?=[\w.]))",
            question,
        )
        for value in args.values()
    )


async def extension_context(principal, ext, *, transport=None):
    args = ExtensionID(ext=ext)
    result = await read(
        principal, "fm_list_extensions", {"search": args.ext}, transport=transport
    )
    matches = [row for row in result["data"]["extensions"] if row["extension"] == ext]
    if len(matches) > 1:
        raise Refused("The exact extension directory identity is ambiguous.")
    next_step = None
    # An active request is a separate existing action, never part of this read.
    # Only a currently eligible private linked administrator gets this hint.
    if matches and matches[0]["tech"] == "pjsip":

        def eligible_hint():
            person(principal)
            if not principal.has("config.approve") or not principal.has(
                "calls.content"
            ):
                return None
            from services import chat_actions

            if any(
                action.name == "pbx.qualify_endpoint"
                for action in chat_actions.offered(principal)
            ):
                return (
                    "Ask 'Qualify "
                    + ext
                    + "' for a separate approval card that sends a test request to the phone."
                )
            return None

        try:
            async with asyncio.timeout(1):
                next_step = await asyncio.to_thread(eligible_hint)
        except (TimeoutError, ValueError, OSError, sqlite3.Error):
            pass  # An unavailable optional action must not become an active offer.
    return {
        "observed_at": result["observed_at"],
        "source": "Frogman 2.9.2 configured extension directory",
        "data": {
            "extension": ext,
            "configured": bool(matches),
            "technology": matches[0]["tech"] if matches else None,
        },
        "next_step": next_step,
        "limitations": "This checks whether the exact extension is listed in the saved phone system settings. It does not explain why an outgoing call failed: outgoing routes, permissions, phone reachability and phone line health were not checked. Missing or incomplete information cannot show that the extension is absent. No test request was sent.",
    }
