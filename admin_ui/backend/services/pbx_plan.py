"""Construct a PBX setup preview from a read-only observation. No host operations."""

from dataclasses import dataclass, field
from difflib import unified_diff
import hashlib
import re
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr, SecretStr

from pbx_helper import extensions
from pbx_helper.blocks import _span, apply_block, find_block, remove_block
from pbx_helper.ops import BODY_LIMIT, FILE_LIMIT

try:
    from pbx_contexts import context_name  # Packaged Admin image.
except ModuleNotFoundError:
    from src.pbx_contexts import context_name  # Source checkout.
from services import dialplan
from services.pbx_detect import Detection

_SECRET = re.compile(r"[A-Za-z0-9_-]{32}")
_USERNAME = re.compile(r"ava(?:-[a-f0-9]{4})?")
_SLUG = re.compile(r"[A-Za-z0-9_-]{1,64}")
_HASH = re.compile(r"[a-f0-9]{64}")
_SECTION = re.compile(rb"(?im)^[ \t]*\[([^\]\r\n]+)\]")
_FILES = {"ari": "ari_additional_custom.conf", "dialplan": "extensions_custom.conf"}
_SELFTEST = "[ava-selftest]\nexten => s,1,Answer()\n same => n,Echo()\n same => n,Hangup()\n"


class PlanError(ValueError):
    """Contains a fixed error code only."""


def generate_password() -> SecretStr:
    return SecretStr(secrets.token_urlsafe(24))


@dataclass(frozen=True)
class ExtensionCheck:
    number: str
    agent: str
    result: Literal["free", "occupied", "unknown"]


@dataclass(frozen=True, repr=False)
class PlanOptions:
    """Trusted backend inputs. Construct once per preview; never decode this from an API body."""

    preimages: dict[str, bytes]
    loaded_ari_users: tuple[str, ...] | list[str] | None
    password: SecretStr = field(default_factory=generate_password)
    recorded_body_hashes: dict[str, str] = field(default_factory=dict)
    recorded_username: str | None = None
    app: str = dialplan.DEFAULT_APP
    test_extension: str | None = None
    extension_check: ExtensionCheck | None = None
    phone_extension: ExtensionCheck | None = None


class Preview(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PlannedTarget(Preview):
    target: Literal["dialplan", "ari"]
    path: str
    current_sha256: str
    masked_preview: str
    masked_diff: str
    needs_decision: bool
    changed: bool
    warnings: tuple[str, ...] = ()
    _body: SecretStr = PrivateAttr()

    @property
    def block_body(self) -> str:
        """Private helper input. FastAPI and Pydantic serialize public fields only."""
        return self._body.get_secret_value()


class Plan(Preview):
    status: Literal["ready", "needs_decision", "already_up_to_date"]
    targets: tuple[PlannedTarget, ...]
    contexts: tuple[str, ...]
    ari_username: str | None


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def generated_dialplan(agents, app, *, test_extension=None, extension_check=None, phone_extension=None):
    if not isinstance(app, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", app):
        raise PlanError("invalid_application")
    active = set()
    for row in agents:
        if (
            not isinstance(row, dict)
            or type(row.get("is_active")) not in (bool, int)
            or row["is_active"] not in (0, 1)
        ):
            raise PlanError("invalid_agent")
        if row["is_active"]:
            slug = row.get("slug")
            if not isinstance(slug, str) or not _SLUG.fullmatch(slug) or slug in active:
                raise PlanError("invalid_agent")
            active.add(slug)
    routes = {context_name(slug): slug for slug in sorted(active)}
    if len({name.casefold() for name in routes}) != len(active):
        raise PlanError("context_collision")
    sections = [
        dialplan.agent_dialplan(slug, app, context=name) for name, slug in routes.items()
    ]
    contexts = [*routes, "ava-selftest"]
    sections.append(_SELFTEST)
    internal_routes = []
    if test_extension is not None:
        number, check = test_extension, extension_check
        if not isinstance(number, str) or not re.fullmatch(r"[0-9]{1,16}", number):
            raise PlanError("invalid_test_extension")
        if not check or check.number != number or check.agent not in active or check.result != "free":
            raise PlanError("extension_not_verified")
        internal_routes.append((number, context_name(check.agent)))
    if phone_extension is not None:
        if (phone_extension.agent != extensions.PHONE_CONTEXT or phone_extension.result != "free"
                or not extensions.NUMBER.fullmatch(phone_extension.number) or phone_extension.number == test_extension):
            raise PlanError("extension_not_verified")
        sections.append(extensions.phone_context(app))
        contexts.append(extensions.PHONE_CONTEXT)
        internal_routes.append((phone_extension.number, extensions.PHONE_CONTEXT))
    if internal_routes:
        contexts.append(extensions.CONTEXT)
        sections.append(f"[{extensions.CONTEXT}]\n" + "".join(
            f"exten => {number},1,Goto({dest},s,1)\n" for number, dest in internal_routes
        ))
    if len(contexts) > 32:
        raise PlanError("too_many_contexts")
    return "\n".join(sections), tuple(contexts)


def _sections(raw):
    return {s.decode("ascii").strip().casefold() for s in _SECTION.findall(raw) if s.isascii()}


def _ari(raw, current, options, detection):
    users = options.loaded_ari_users
    if (
        not isinstance(users, (tuple, list))
        or not all(isinstance(user, str) and user for user in users)
        or detection.ava_user_in_use is None
        or detection.ava_user_in_use != ("ava" in users)
    ):
        raise PlanError("ari_users_unverified")
    password = options.password.get_secret_value()
    if not _SECRET.fullmatch(password):
        raise PlanError("invalid_generated_credential")
    external = _sections(remove_block(raw)) if current.kind == "present" else _sections(raw)
    occupied = external | {u.casefold() for u in options.loaded_ari_users}
    previous = options.recorded_username
    if previous is not None and (not isinstance(previous, str) or not _USERNAME.fullmatch(previous)):
        raise PlanError("invalid_recorded_identity")
    # Only the recorded managed section can explain an already loaded instance.
    if (
        previous
        and options.recorded_body_hashes.get("ari")
        and previous in _sections(current.body)
        and previous not in external
    ):
        occupied.discard(previous)
    username = previous or "ava"
    if username in occupied:
        # Stable across previews with the same private material. Walk every four-hex suffix.
        offset = int(_hash(("ava-user:" + detection.config_dir).encode())[:4], 16)
        for n in range(65536):
            candidate = f"ava-{(offset + n) % 65536:04x}"
            if candidate not in occupied:
                username = candidate
                break
        else:
            raise PlanError("ari_username_unavailable")
    body = f"[{username}]\ntype=user\nread_only=no\npassword_format=plain\npassword={password}\n"
    return body, username


def _project(raw, safe_lines):
    # A marked block can contain arbitrary operator text, including secrets in comments.
    if len(raw) > BODY_LIMIT or raw.count(b"\n") > 4096:
        return ["; Operator content hidden"]
    result = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if line in safe_lines:
            result.append(line)
        elif re.match(r"^\s*password\s*=", line, re.I):
            result.append("password=********")
        else:
            result.append("; Operator content hidden")
    return result


def _target(row, directory, raw, current, body, recorded):
    encoded = body.encode()
    if len(encoded) > BODY_LIMIT:
        raise PlanError("plan_too_large")
    safe = (
        re.sub(r"^password=[^\n]*", "password=********", body, flags=re.MULTILINE)
        if row.target == "ari"
        else body
    )
    # Only known generated lines and fixed ARI settings may appear in the before view.
    allowed = set(safe.splitlines())
    if row.target == "ari":
        allowed.update({"read_only=yes", "read_only=no"})
    conflict = current.kind == "present" and current.body_sha256 != recorded
    changed = current.body_sha256 != _hash(encoded)
    before = _project(current.body, allowed) if current.kind == "present" else []
    diff = "\n".join(
        unified_diff(
            before,
            safe.splitlines(),
            fromfile="current AVA block",
            tofile="planned AVA block",
            lineterm="",
        )
    )
    if conflict and not diff:
        diff = "The current block differs from the recorded version. Its visible settings match the preview."
    rendered = apply_block(raw, safe.encode())
    if current.kind == "absent":
        preview = rendered[len(raw) :]
    else:
        span = _span(rendered)
        preview = rendered[span.start : span.end]
    warnings = []
    if row.include_evidence == "freepbx_managed":
        warnings.append(
            f"FreePBX manages {row.include_chain[0]}, so AVA could not read it. "
            f"AVA will add its block to {row.path} and check that Asterisk loads it. "
            "If Asterisk does not load it, AVA rolls back the change."
        )
        if row.loaded_custom_source:
            warnings.append("Asterisk currently lists a route from this custom dialplan file.")
    if row.target == "dialplan" and current.kind == "present":
        before_names = {name.decode("ascii") for name in _SECTION.findall(current.body) if name.isascii()}
        after_names = {name.decode("ascii") for name in _SECTION.findall(encoded) if name.isascii()}
        if not conflict:
            before_routes = extensions.routes(current.body.decode(errors="replace"))
            after_routes = extensions.routes(body)
            for number, (dest, _) in before_routes.items():
                if number not in after_routes or after_routes[number][0] != dest:
                    warnings.append(f"Remove the managed route from extension {number} to {dest}.")
        removed = sorted(before_names - after_names)
        if removed:
            if conflict:
                warnings.append("Calls entering removed contexts may no longer reach AVA.")
            else:
                for name in removed:
                    if re.fullmatch(r"from-ai-agent-[A-Za-z0-9_-]{1,50}", name):
                        warnings.append(
                            f"Calls entering {name} will no longer reach AVA through this block."
                        )
                    else:
                        warnings.append(
                            "Calls using a removed diagnostic route will no longer reach AVA through it."
                        )
    if warnings:
        diff = "\n".join([*warnings, diff]).rstrip()
    target = PlannedTarget(
        warnings=tuple(warnings),
        target=row.target,
        path=directory.rstrip("/") + "/" + row.path,
        current_sha256=row.sha256,
        masked_preview=preview.decode(),
        masked_diff=diff,
        needs_decision=conflict,
        changed=changed,
    )
    target._body = SecretStr(body)
    return target


def build_plan(detection: Detection, agents, options: PlanOptions) -> Plan:
    if detection.mode != "automatic" or detection.reason != "ready" or not detection.config_dir:
        raise PlanError("automatic_plan_unavailable")
    by_kind = {r.target: r for r in detection.targets}
    if len(detection.targets) != 2 or set(by_kind) != set(_FILES):
        raise PlanError("targets_unverified")
    targets = []
    ari_username = None
    if (
        not detection.config_dir.startswith("/")
        or not detection.config_dir.isprintable()
        or any(part in ("", ".", "..") for part in detection.config_dir[1:].split("/"))
    ):
        raise PlanError("targets_unverified")
    body, contexts = generated_dialplan(agents, options.app, test_extension=options.test_extension,
                                       extension_check=options.extension_check, phone_extension=options.phone_extension)
    for kind in ("dialplan", "ari"):
        if kind == "ari" and detection.already_connected:
            continue
        row = by_kind[kind]
        if not row.include_chain or row.include_chain[-1] != row.path:
            raise PlanError("targets_unverified")
        if row.path.split("/")[-1] != _FILES[kind] or any(
            not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", part) or part in (".", "..")
            for part in row.path.split("/")
        ):
            raise PlanError("targets_unverified")
        raw = options.preimages.get(kind)
        if not isinstance(raw, bytes) or len(raw) > FILE_LIMIT or _hash(raw) != row.sha256:
            raise PlanError("target_changed")
        current = find_block(raw)
        if current.kind == "damaged":
            raise PlanError("damaged_markers")
        if current.kind != row.block_state or current.body_sha256 != row.body_sha256:
            raise PlanError("target_changed")
        recorded = options.recorded_body_hashes.get(kind)
        if recorded is not None and (not isinstance(recorded, str) or not _HASH.fullmatch(recorded)):
            raise PlanError("invalid_recorded_hash")
        if kind == "ari":
            body, ari_username = _ari(raw, current, options, detection)
        else:
            private_contexts = {name.casefold() for name in contexts if name != "from-internal-custom"}
            if private_contexts.intersection(_sections(remove_block(raw))):
                raise PlanError("context_collision")
        targets.append(_target(row, detection.config_dir, raw, current, body, recorded))
    status = "ready"
    if any(t.needs_decision for t in targets):
        status = "needs_decision"
    elif all(not t.changed for t in targets):
        status = "already_up_to_date"
    return Plan(targets=tuple(targets), status=status, contexts=contexts, ari_username=ari_username)
