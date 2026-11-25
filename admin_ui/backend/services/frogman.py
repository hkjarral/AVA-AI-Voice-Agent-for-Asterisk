"""Core-only HTTPS discovery and seven pinned passive Frogman reads.

No changing tool, chat, download, shell or generic dispatch interface. A remote
catalog's legacy permission/description cannot establish safety or authority.
"""

import asyncio
from dataclasses import dataclass, field
import ipaddress
import json
import re
import threading
from urllib.parse import urlsplit, urlunsplit

import httpx
from services import frogman_settings as connection_settings

TESTED_VERSION = "2.9.2"
UPSTREAM_COMMIT = "c0360c7727229fc8fa9399fca8ebf9abec09e850"
MAX_BYTES = 1024 * 1024
MAX_TOOLS = 500
TIMEOUT = 5
_slots = threading.BoundedSemaphore(2)


class InvalidConfiguration(ValueError):
    pass


class Forbidden(ValueError):
    pass


class CatalogFailure(ValueError):
    """Only a fixed reason and optional bounded version, never remote text."""

    def __init__(self, reason, version=None):
        super().__init__(reason)
        self.version = version if isinstance(version, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}", version) else None


@dataclass(frozen=True)
class Configuration:
    enabled: bool
    origin: str
    token: str = field(repr=False)
    valid: bool = True
    version: int = 1
    problem: str | None = None


def validate_origin(value):
    """Accept one operator-configured HTTPS origin, never a supplied API path."""
    if not isinstance(value, str) or len(value) > 512 or not value.isascii():
        raise InvalidConfiguration()
    if any(ord(char) <= 32 or ord(char) == 127 for char in value) or "\\" in value:
        raise InvalidConfiguration()
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        if (
            parts.scheme != "https" or not host or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or parts.path not in {"", "/"} or "%" in host
            or port is not None and not 1 <= port <= 65535
        ):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError() from None
        else:
            if address.is_link_local or address.is_multicast or address.is_unspecified:
                raise ValueError()
        authority = "[" + host + "]" if ":" in host else host
        if port is not None and port != 443:
            authority += ":" + str(port)
        return urlunsplit(("https", authority, "", "", ""))
    except ValueError:
        raise InvalidConfiguration() from None


def _configuration():
    """The only secret source is validated Admin-private storage."""
    try:
        row = connection_settings.read_private()
        origin, token = row["origin"], row["token"] or ""
        if origin:
            origin = validate_origin(origin)
        if token and (len(token) > 4096 or any(not 33 <= ord(char) <= 126 for char in token)):
            raise InvalidConfiguration()
        return Configuration(row["enabled"], origin, token, version=row["version"])
    except connection_settings.Unavailable:
        return Configuration(False, "", "", valid=False, problem="private_storage_required")
    except (OSError, ValueError):
        return Configuration(False, "", "", valid=False, problem="invalid_configuration")


def _result(state, *, config=None, version=None, count=None, reviewed=None):
    try:
        from services.frogman_groups import public

        approved = public()["groups"]
    except (ValueError, OSError):
        approved = []
    from services.frogman_reads import TOOLS

    enabled_groups = {group["id"] for group in approved if group["enabled"]}
    enabled_count = (
        sum(TOOLS[name][0] in enabled_groups for name in reviewed or ())
        if state == "catalog_verified"
        else 0
    )
    return {
        "state": state,
        "enabled": bool(config and config.enabled),
        "settings_version": config.version if config and config.valid else None,
        "configured": bool(config and config.origin and config.token),
        "token_set": bool(config and config.token),
        "tested_version": TESTED_VERSION,
        "version": version,
        "catalog_tool_count": count,
        "reviewed_tool_count": len(reviewed) if reviewed is not None else None,
        "unreviewed_tool_count": (
            count - len(reviewed)
            if count is not None and reviewed is not None
            else None
        ),
        "enabled_tool_count": enabled_count,
        "groups": approved,
        "tool_offering": "passive_only" if enabled_count else "unavailable",
        "guidance": guidance(state),
    }


def guidance(state):
    if state == "catalog_verified":
        return "Frogman reports the tested version and its catalog was checked. Only explicitly approved passive groups can be read; every read checks this version and current authority again. Unreviewed catalog entries remain unavailable. No changing tool is offered."
    if state == "untested_version":
        return "This Frogman version has not been tested. Use the tested version or wait for a reviewed connector update. No tools are offered."
    if state == "configuration_changed":
        return "The Core connection settings changed during the check. Review them and check again."
    if state == "authentication_failed":
        return "Frogman refused the token. Check that the saved read-level token is active; never paste it into chat."
    return (
        "1. Ask the PBX administrator to install Frogman separately on FreePBX 17; AVA never installs it. "
        "2. Use the administrator-only Frogman connection settings to save the PBX HTTPS origin and a dedicated read-level token in Core's private Admin storage. Never use shared Environment settings for this credential. Use a certificate trusted by Core. "
        "3. Explicitly enable this connection and run the check. Redirects, HTTP and API paths in the origin are refused. Other AVA features are unaffected."
    )


def status():
    """Local presence only. A GET never starts discovery or assumes connectivity."""
    config = _configuration()
    state = config.problem if not config.valid else (
        "disabled" if not config.enabled else "not_configured" if not config.origin or not config.token else "not_checked"
    )
    return _result(state, config=config)


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise CatalogFailure("invalid_catalog")
        value[key] = item
    return value


def _catalog(raw):
    try:
        document = json.loads(raw, object_pairs_hook=_object)
    except (ValueError, UnicodeError, RecursionError):
        raise CatalogFailure("invalid_catalog") from None
    if not isinstance(document, dict):
        raise CatalogFailure("invalid_catalog")
    if document.get("status") == "error":
        raise CatalogFailure("remote_refused")
    if document.get("status") != "success" or document.get("module") != "frogman":
        raise CatalogFailure("invalid_catalog")
    version = document.get("version")
    if version != TESTED_VERSION:
        raise CatalogFailure("untested_version", version)
    tools, count = document.get("tools"), document.get("tool_count")
    if type(count) is not int or not 1 <= count <= MAX_TOOLS or not isinstance(tools, list) or len(tools) != count:
        raise CatalogFailure("invalid_catalog")
    names = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise CatalogFailure("invalid_catalog")
        name, description, permission = tool.get("name"), tool.get("description"), tool.get("permission")
        if (
            not isinstance(name, str) or not re.fullmatch(r"fm_[a-z0-9_]{1,80}", name)
            or name in names or not isinstance(description, str) or len(description) > 8192
            or "permission" not in tool
            or permission is not None and (not isinstance(permission, str) or len(permission) > 256)
        ):
            raise CatalogFailure("invalid_catalog")
        names.add(name)
    # Names/descriptions/permissions are untrusted catalog data, not an
    # authorization map. None is forwarded to a model, bot, cache or writer.
    return count


def _allowed(person):
    return (
        person.kind == "user" and person.on_behalf_of is None and person.is_admin
        and person.has("config.read") and person.has("config.approve")
    )


async def discover(person, *, transport=None):
    if not _allowed(person):
        raise Forbidden()
    config = await asyncio.to_thread(_configuration)
    if not config.valid or not config.enabled or not config.origin or not config.token:
        return await asyncio.to_thread(status)
    if not _slots.acquire(blocking=False):
        return _result("busy", config=config)
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(TIMEOUT), follow_redirects=False, trust_env=False,
                verify=True, transport=transport,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            ) as client:
                async with client.stream(
                    "GET", config.origin + "/admin/ajax.php",
                    params=(("module", "frogman"), ("command", "catalog")),
                    headers={"X-Frogman-Token": config.token, "Accept": "application/json", "Accept-Encoding": "identity"},
                ) as response:
                    if response.is_redirect:
                        raise CatalogFailure("redirect_refused")
                    if response.status_code in {401, 403}:
                        raise CatalogFailure("authentication_failed")
                    if response.status_code != 200:
                        raise CatalogFailure("unavailable")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise CatalogFailure("invalid_catalog")
                    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                        raise CatalogFailure("invalid_catalog")
                    raw = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(raw) + len(chunk) > MAX_BYTES:
                            raise CatalogFailure("response_too_large")
                        raw.extend(chunk)
            count = _catalog(raw)
            if await asyncio.to_thread(_configuration) != config:
                raise CatalogFailure("configuration_changed")
            reviewed = {
                tool["name"] for tool in json.loads(raw)["tools"]
            } & PASSIVE_NAMES
            return _result(
                "catalog_verified", config=config, version=TESTED_VERSION,
                count=count, reviewed=reviewed,
            )
    except CatalogFailure as error:
        return _result(str(error), config=config, version=error.version)
    except (httpx.HTTPError, httpx.StreamError, OSError, TimeoutError, ValueError, RecursionError):
        return _result("unavailable", config=config)
    finally:
        _slots.release()


# Reviewed passive interface only. Neither remote descriptions nor request names
# can introduce any other tool. No changing, preview or generic call operation.
PASSIVE_NAMES = frozenset(
    {
        "fm_count_extensions",
        "fm_count_trunks",
        "fm_list_extensions",
        "fm_list_trunks",
        "fm_list_ringgroups",
        "fm_get_ringgroup",
        "fm_module_status",
    }
)


async def _wire(client, config, method, command, body=None):
    async with client.stream(
        method,
        config.origin + "/admin/ajax.php",
        params=(("module", "frogman"), ("command", command)),
        headers={
            "X-Frogman-Token": config.token,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
        **({"json": body} if body is not None else {})
    ) as response:
        if (
            response.status_code != 200
            or response.is_redirect
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
            or response.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise CatalogFailure("Frogman did not return a supported passive response.")
        raw = bytearray()
        limit = MAX_BYTES if command == "catalog" else 65536
        async for chunk in response.aiter_raw():
            if len(raw) + len(chunk) > limit:
                raise CatalogFailure(
                    "The passive response exceeds its reviewed size limit."
                )
            raw.extend(chunk)
        return raw


async def passive_read(config, name, params, *, recheck, transport=None):
    if name not in PASSIVE_NAMES:
        raise CatalogFailure("unreviewed_tool")
    from services.frogman_reads import TOOLS

    params = TOOLS[name][1].model_validate(params).model_dump(exclude_none=True)
    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=False,
        trust_env=False,
        verify=True,
        transport=transport,
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
    ) as client:
        raw = await _wire(client, config, "GET", "catalog")
        _catalog(raw)
        catalog = json.loads(raw, object_pairs_hook=_object)
        if name not in {tool["name"] for tool in catalog["tools"]}:
            raise CatalogFailure("reviewed_tool_absent")
        await recheck()
        raw = await _wire(
            client, config, "POST", "tool", {"tool": name, "params": params}
        )
        result = json.loads(raw, object_pairs_hook=_object)
        if type(result) is not dict or result.get("status") != "success":
            raise CatalogFailure("passive_read_refused")
        return result


class PreviewAmbiguous(CatalogFailure):
    pass


async def ringgroup_preview(
    config, operation, group_id, member, *, recheck, transport=None
):
    """Pinned dry-run only. No caller can supply a tool, URL, params or confirm."""
    names = {"add": "fm_ringgroup_add_member", "remove": "fm_ringgroup_remove_member"}
    if (
        operation not in names
        or type(group_id) is not str
        or type(member) is not str
        or not re.fullmatch(r"[0-9]{1,6}", group_id)
        or not re.fullmatch(r"[0-9]{1,6}", member)
        or group_id == "0"
        or member == "0"
        or not isinstance(config, Configuration)
        or not config.valid
        or not config.enabled
        or validate_origin(config.origin) != config.origin
        or not config.token
    ):
        raise CatalogFailure("preview_unavailable")
    if not _slots.acquire(blocking=False):
        raise CatalogFailure("busy")
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx.AsyncClient(
                timeout=TIMEOUT,
                follow_redirects=False,
                trust_env=False,
                verify=True,
                transport=transport,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
            ) as client:

                async def receive(method, command, body=None):
                    async with client.stream(
                        method,
                        config.origin + "/admin/ajax.php",
                        params=(("module", "frogman"), ("command", command)),
                        headers={
                            "X-Frogman-Token": config.token,
                            "Accept": "application/json",
                            "Accept-Encoding": "identity",
                        },
                        **({"json": body} if body is not None else {})
                    ) as response:
                        if response.status_code != 200 or response.is_redirect:
                            if command == "tool" and response.status_code >= 500:
                                raise PreviewAmbiguous("preview_unknown")
                            raise CatalogFailure("preview_unavailable")
                        if (
                            response.headers.get("content-encoding", "identity").lower()
                            != "identity"
                            or response.headers.get("content-type", "")
                            .split(";", 1)[0]
                            .strip()
                            .lower()
                            != "application/json"
                        ):
                            raise (
                                PreviewAmbiguous("preview_unknown")
                                if command == "tool"
                                else CatalogFailure("preview_unavailable")
                            )
                        raw = bytearray()
                        async for chunk in response.aiter_raw():
                            if len(raw) + len(chunk) > (
                                MAX_BYTES if command == "catalog" else 8192
                            ):
                                raise (
                                    PreviewAmbiguous("preview_unknown")
                                    if command == "tool"
                                    else CatalogFailure("preview_unavailable")
                                )
                            raw.extend(chunk)
                        return raw

                catalog = await receive("GET", "catalog")
                _catalog(catalog)
                document = json.loads(catalog, object_pairs_hook=_object)
                name = names[operation]
                if name not in {row["name"] for row in document["tools"]}:
                    raise CatalogFailure("preview_unavailable")
                await recheck()
                # Omission is deliberate: source only mutates if confirm is literal true.
                # No generic invocation, arbitrary body, retry or confirmed branch exists.
                raw = await receive(
                    "POST",
                    "tool",
                    {"tool": name, "params": {"id": group_id, "member": member}},
                )
                try:
                    return json.loads(raw, object_pairs_hook=_object)
                except (ValueError, UnicodeError, RecursionError):
                    raise PreviewAmbiguous("preview_unknown") from None
    finally:
        _slots.release()
