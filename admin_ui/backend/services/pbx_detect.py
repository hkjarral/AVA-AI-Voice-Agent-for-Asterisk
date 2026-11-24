"""Read-only PBX setup detection. All host operations use the fixed helper launcher."""

import asyncio
import ipaddress
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, computed_field

from services import pbx_engine_probe as engine_probe


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def _safe_path(value, *, absolute):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 4096
        or value.startswith("/") != absolute
    ):
        return False
    parts = (value[1:] if absolute else value).split("/")
    if absolute:
        return all(part not in ("", ".", "..") and part.isprintable() for part in parts)
    return all(
        part not in (".", "..") and re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", part)
        for part in parts
    )


class Paths(Strict):
    socket: str = "/run/asterisk/asterisk.ctl"

    @field_validator("socket")
    @classmethod
    def socket_path(cls, value):
        if not _safe_path(value, absolute=True):
            raise ValueError("invalid_socket_path")
        return value


_FILES = {
    "dialplan": ("extensions.conf", "extensions_custom.conf"),
    "ari": ("ari.conf", "ari_additional_custom.conf"),
}
_HASH = r"^[0-9a-f]{64}$"


class Target(Strict):
    target: Literal["dialplan", "ari"]
    path: str
    include_chain: list[str] = Field(min_length=2, max_length=32)
    block_state: Literal["absent", "present", "damaged"]
    body_sha256: str | None = Field(default=None, pattern=_HASH)
    sha256: str = Field(pattern=_HASH)
    expected_writable: bool
    uid: int = Field(ge=0, lt=2**32 - 1)
    gid: int = Field(ge=0, lt=2**32 - 1)
    mode: int = Field(ge=0, le=0o7777)


class Detection(Strict):
    mode: Literal["automatic", "guided_same_host", "guided_remote", "unavailable"] = (
        "unavailable"
    )
    reason: str = "helper_unavailable"
    guidance: str = ""
    flavour: Literal["unknown", "freepbx"] = "unknown"
    version: str | None = None
    targets: list[Target] = Field(default_factory=list)
    connection_status: engine_probe.ConnectionStatus = "unavailable"
    missing: list[Literal["dialplan", "ari"]] = Field(default_factory=list)
    socket: str
    socket_uid: int | None = None
    socket_gid: int | None = None
    socket_mode: int | None = None
    config_dir: str | None = None
    directory_uid: int | None = None
    directory_gid: int | None = None
    directory_mode: int | None = None
    ava_user_in_use: bool | None = None
    http_enabled: bool | None = None
    ari_enabled: bool | None = None

    @computed_field
    @property
    def already_connected(self) -> bool:
        return self.connection_status == "connected"


_GUIDANCE = {
    "ready": "Both managed files are expected to be writable. Apply checks effective access before writing.",
    "remote_host": "Use guided setup on the configured Asterisk host.",
    "admin_image_unavailable": "The running Admin image could not be identified.",
    "helper_package_missing": "The running Admin image does not contain the PBX helper.",
    "helper_unavailable": "The local PBX helper is unavailable.",
    "socket_unavailable": "Check the path to the Asterisk control socket.",
    "socket_unverified": "The control socket did not return a recognized Asterisk response.",
    "unsafe_socket_identity": "The socket owner and group must identify an unprivileged helper account.",
    "config_directory_unverified": "Asterisk did not report a usable configuration directory.",
    "config_directory_unavailable": "The helper could not read Asterisk’s reported configuration directory.",
    "socket_identity_changed": "Asterisk's reported version changed during detection. Run detection again.",
    "target_unverified": "The helper could not verify both managed files through Asterisk's include chains.",
    "target_not_writable": "Check the socket owner's permissions on the managed files and their directories.",
    "block_damaged": "Repair the damaged AVA block in the affected file before continuing.",
    "freepbx_unverified": "A FreePBX configuration and its custom-file include chains could not be confirmed.",
    "http_settings_unverified": "Review Asterisk's HTTP and ARI status before continuing.",
    "http_disabled": "In FreePBX Advanced Settings, open Asterisk Builtin mini-HTTP server and enable the mini-HTTP Server.",
    "ari_disabled": "In FreePBX Advanced Settings, open Asterisk REST Interface and enable the Asterisk REST Interface.",
    "ari_users_unverified": "The existing ARI users could not be verified.",
    "saved_login_unverified": "The engine could not verify the saved ARI connection. Review the existing credentials.",
}


def _result(report, reason, mode="guided_same_host"):
    return report.model_copy(
        update={"reason": reason, "mode": mode, "guidance": _GUIDANCE.get(reason, "")}
    )


def _local_ari_host():
    from api.system import _ari_env_settings
    import psutil

    host = _ari_env_settings()["host"].lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host.removeprefix("[").removesuffix("]"))
    except ValueError:
        # A hostname supplied by an operator is not proof of a local PBX.
        return False
    if addr.is_loopback:
        return True
    if addr.is_unspecified or addr.is_multicast:
        return False
    return any(
        it.address.split("%")[0] == str(addr)
        for items in psutil.net_if_addrs().values()
        for it in items
    )


async def _helper(op, *, config, socket, uid, gid):
    from services.pbx_launcher import HostIds, HostPaths, run_helper

    return await run_helper(
        {"op": op},
        paths=HostPaths(config=config, socket=socket),
        ids=HostIds(uid=uid, gid=gid),
        read_only=True,
    )


async def _read(op, report, config, uid, gid, failure):
    try:
        reply = await _helper(op, config=config, socket=report.socket, uid=uid, gid=gid)
    except Exception:
        return None, _result(report, "helper_unavailable", "unavailable")
    if (
        not isinstance(reply, dict)
        or reply.get("ok") is not True
        or not isinstance(reply.get("result"), dict)
    ):
        code = reply.get("error") if isinstance(reply, dict) else None
        if code in ("admin_image_unavailable", "helper_package_missing"):
            return None, _result(report, code, "unavailable")
        if code in (
            "docker_unavailable",
            "helper_unavailable",
            "invalid_helper_response",
            "helper_timeout",
        ):
            return None, _result(report, "helper_unavailable", "unavailable")
        return None, _result(report, failure)
    return reply["result"], None


def _int(value, low, high):
    return type(value) is int and low <= value <= high


def _version(value):
    return isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9.+_~-]{0,63}", value
    )


def _targets(raw):
    if not isinstance(raw, list) or len(raw) != 2:
        return []
    targets = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        try:
            target = Target.model_validate(
                {k: row[k] for k in Target.model_fields if k in row}
                | {"expected_writable": row.get("mode_allows_write")}
            )
        except ValueError:
            continue
        first, last = _FILES[target.target]
        chain = target.include_chain
        if (
            not all(_safe_path(name, absolute=False) for name in chain)
            or chain[0] != first
            or chain[-1] != target.path
            or target.path.split("/")[-1] != last
            or len(set(chain)) != len(chain)
            or (target.block_state == "present" and not target.body_sha256)
        ):
            continue
        targets.append(target)
    return targets


def _classify(report, facts):
    if (
        facts.get("version") != report.version
        or facts.get("config_dir") != report.config_dir
    ):
        return _result(report, "socket_identity_changed")
    report.flavour = "freepbx" if facts.get("flavour") == "freepbx" else "unknown"
    for field, maximum in (
        ("directory_uid", 2**32 - 2),
        ("directory_gid", 2**32 - 2),
        ("directory_mode", 0o7777),
    ):
        if not _int(facts.get(field), 0, maximum):
            return _result(report, "config_directory_unavailable")
        setattr(report, field, facts[field])
    report.targets = _targets(facts.get("targets"))
    http = facts.get("http")
    if isinstance(http, dict):
        if type(http.get("enabled")) is bool:
            report.http_enabled = http["enabled"]
        if type(http.get("ari_enabled")) is bool:
            report.ari_enabled = http["ari_enabled"]
    users = facts.get("ari_users")
    if isinstance(users, list) and all(isinstance(u, str) for u in users):
        report.ava_user_in_use = "ava" in users
    if any(t.target == "dialplan" and t.block_state == "absent" for t in report.targets):
        report.missing.append("dialplan")
    if {t.target for t in report.targets} != set(_FILES):
        return _result(report, "target_unverified")
    if report.flavour != "freepbx":
        return _result(report, "freepbx_unverified")
    if any(t.block_state == "damaged" for t in report.targets):
        return _result(report, "block_damaged")
    if any(not t.expected_writable for t in report.targets):
        return _result(report, "target_not_writable")
    if report.http_enabled is None or report.ari_enabled is None:
        return _result(report, "http_settings_unverified")
    if not report.http_enabled:
        return _result(report, "http_disabled")
    if not report.ari_enabled:
        return _result(report, "ari_disabled")
    if report.connection_status == "unavailable":
        return _result(report, "saved_login_unverified")
    if not report.already_connected:
        if report.ava_user_in_use is None:
            return _result(report, "ari_users_unverified")
        report.missing.append("ari")
    return _result(report, "ready", "automatic")


async def detect(overrides: Paths | None = None) -> Detection:
    report = Detection(socket=(overrides or Paths()).socket)
    try:
        local = await asyncio.to_thread(_local_ari_host)
    except Exception:
        return _result(report, "helper_unavailable", "unavailable")
    try:
        async with asyncio.timeout(6):
            status = await engine_probe.probe_saved_ari()
            if status in ("connected", "rejected", "absent", "unavailable"):
                report.connection_status = status
    except Exception:
        pass
    if not local:
        return _result(report, "remote_host", "guided_remote")
    stat, error = await _read(
        "probe_socket", report, None, 65534, 65534, "socket_unavailable"
    )
    if error:
        return error
    uid, gid, mode = (stat.get(k) for k in ("socket_uid", "socket_gid", "socket_mode"))
    if not (
        _int(uid, 1, 2**32 - 2) and _int(gid, 1, 2**32 - 2) and _int(mode, 0, 0o7777)
    ):
        return _result(report, "unsafe_socket_identity")
    report.socket_uid, report.socket_gid, report.socket_mode = uid, gid, mode
    identity, error = await _read(
        "socket_settings", report, None, uid, gid, "socket_unverified"
    )
    if error:
        return error
    if not _version(identity.get("version")):
        return _result(report, "socket_unverified")
    report.version = identity["version"]
    if not _safe_path(identity.get("config_dir"), absolute=True):
        return _result(report, "config_directory_unverified")
    report.config_dir = identity["config_dir"]
    facts, error = await _read(
        "detect", report, report.config_dir, uid, gid, "config_directory_unavailable"
    )
    return error or _classify(report, facts)
