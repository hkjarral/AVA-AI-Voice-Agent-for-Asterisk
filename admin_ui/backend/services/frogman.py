"""Core-only, fixed HTTPS catalog discovery for pinned Frogman v2.9.2.

This module has no tool execution, chat, download, shell or assistant interface.
A catalog's legacy permission field cannot establish tool safety or authority.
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


def _result(state, *, config=None, version=None, count=None):
    return {
        "state": state,
        "enabled": bool(config and config.enabled),
        "settings_version": config.version if config and config.valid else None,
        "configured": bool(config and config.origin and config.token),
        "token_set": bool(config and config.token),
        "tested_version": TESTED_VERSION,
        "version": version,
        "catalog_tool_count": count,
        "enabled_tool_count": 0,
        "groups": [],
        "tool_offering": "unavailable",
        "guidance": guidance(state),
    }


def guidance(state):
    if state == "catalog_verified":
        return "Frogman reports the tested version and its catalog was checked. No Frogman tool is enabled or callable; group, permission and root requirements still need a reviewed tool manifest."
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
            return _result("catalog_verified", config=config, version=TESTED_VERSION, count=count)
    except CatalogFailure as error:
        return _result(str(error), config=config, version=error.version)
    except (httpx.HTTPError, httpx.StreamError, OSError, TimeoutError, ValueError, RecursionError):
        return _result("unavailable", config=config)
    finally:
        _slots.release()
