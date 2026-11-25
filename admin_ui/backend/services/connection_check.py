"""Bounded, read-only observations. Raw names, addresses and responses stay with each probe."""
import asyncio
from dataclasses import asdict, dataclass
import ipaddress
import json
import os
from pathlib import Path
import stat
from typing import Literal

import httpx
from pydantic import BaseModel


class Check(BaseModel):
    id: str
    title: str
    status: Literal["pass", "fail", "warn", "unknown", "not_applicable"]
    detail: str
    fix: str
    source: str


class Port(BaseModel):
    id: str
    purpose: str
    protocol: Literal["TCP", "UDP"]
    port: int
    end_port: int | None = None


class Report(BaseModel):
    checks: list[Check]
    ports: list[Port]


@dataclass(frozen=True)
class SetupFacts:
    """Supply only observed facts; None means the producer has no current evidence."""
    dialplan_present: bool | None = None
    dialplan_loaded: bool | None = None
    dialplan_current: bool | None = None
    test_call: bool | None = None
    journal: Literal["clear", "open", "interrupted"] | None = None
    audiosocket_from_asterisk: bool | None = None
    rtp_from_asterisk: bool | None = None
    firewall: bool | None = None
    asterisk_group: bool | None = None


async def _setup() -> SetupFacts:
    from services.pbx_detect import recent_dialplan_presence

    return SetupFacts(dialplan_present=await asyncio.to_thread(recent_dialplan_presence))


_PORTS = {
    "admin": ("Admin UI", "TCP"),
    "health": ("Engine health and metrics", "TCP"),
    "local_ai": ("Local AI WebSocket", "TCP"),
    "audiosocket": ("AudioSocket media", "TCP"),
    "rtp": ("ExternalMedia RTP pool", "UDP"),
    "websocket": ("Asterisk Media WebSocket", "TCP"),
}
_TRANSPORT = {"audiosocket": "audiosocket", "rtp": "externalmedia", "websocket": "websocket"}
_PREFLIGHT = "Run sudo ./preflight.sh on the Asterisk host and review the suggested fixes."
_SETUP = "Open System → Asterisk to review setup."
_MEDIA = "Open Transport and verify the selected media port, address and Asterisk route."
_UNKNOWN = "Current evidence is unavailable from this process."
# title, evidence source, successful observation, negative observation, operator action
_RULES = {
    "docker_socket_group": ("Docker socket group", "Admin process", "Admin belongs to the socket group and can write the socket.", "The mounted socket group or access does not match Admin.", "Set DOCKER_GID in .env to the socket group and recreate admin_ui."),
    "asterisk_group": ("Asterisk group match", "Asterisk host", "The runtime group matches the host Asterisk group.", "The runtime and Asterisk groups differ.", _PREFLIGHT),
    "media_permissions": ("Shared media directory", "Media mount", "The directory has the configured Asterisk group and group read, write, traverse and inheritance bits.", "The directory does not have the expected group or permissions.", _PREFLIGHT),
    "asterisk_connected": ("Asterisk connected", "Engine ARI WebSocket", "The engine has an established ARI connection.", "The engine reports its ARI connection is down.", _SETUP),
    "ari_reachable": ("ARI HTTP reachable", "ARI HTTP", "The endpoint returned a recognizable Asterisk ARI response.", "The configured listener refused the connection.", _SETUP),
    "ari_login": ("ARI login accepted", "ARI HTTP", "The authenticated ARI information request succeeded.", "The configured endpoint rejected the login with HTTP 401.", _SETUP),
    "app_registered": ("Engine app registered", "ARI applications", "Asterisk lists the configured application.", "Asterisk did not list the configured application.", _SETUP),
    "audiosocket_listening": ("AudioSocket listening", "Engine socket", "The engine has a listening AudioSocket socket.", "The selected engine listener is stopped.", _MEDIA),
    "rtp_listening": ("RTP range listening", "Engine socket", "An allocated media socket is bound inside the configured UDP range.", "The engine RTP service is stopped.", _MEDIA),
    "audiosocket_from_asterisk": ("AudioSocket reachable from Asterisk", "PBX media evidence", "The PBX media path was verified.", "The PBX media path check failed.", _MEDIA),
    "rtp_from_asterisk": ("RTP reachable from Asterisk", "PBX media evidence", "The PBX media path was verified.", "The PBX media path check failed.", _MEDIA),
    "firewall": ("Host firewall", "Asterisk host", "The required path is allowed by the observed host policy.", "The observed host policy blocks a required path.", "Run sudo firewall-cmd --list-all on the host and review the required ports."),
    "dialplan_present": ("Managed dialplan present", "PBX setup", "The managed block is present.", "The managed block was checked and is absent.", _SETUP),
    "dialplan_loaded": ("Dialplan loaded", "Asterisk dialplan", "Asterisk reports the managed dialplan loaded.", "Asterisk reports the managed dialplan absent.", _SETUP),
    "dialplan_current": ("Dialplan up to date", "PBX setup", "The managed block matches its expected revision.", "The managed block differs from its expected revision.", _SETUP),
    "test_call": ("Test call reached the agent", "PBX self-test", "The recorded test reached the agent.", "The recorded test did not reach the agent.", _SETUP),
}


def _port(value):
    if type(value) is int or (type(value) is str and value.isascii() and value.isdigit() and len(value) <= 5):
        number = int(value)
        if 1 <= number <= 65535:
            return number
    return None


def _range(value):
    if isinstance(value, str) and ":" in value:
        start, end = value.split(":", 1)
        low, high = _port(start), _port(end)
        return (low, high) if low and high and low <= high else (None, None)
    return _port(value), None


def _read_ports():
    from api.system import _configured_ai_engine_health_port, _read_merged_config_dict_for_system
    result = {
        "admin": (_port(os.getenv("UVICORN_PORT", 3003)), None),
        "local_ai": (_port(os.getenv("LOCAL_WS_PORT", 8765)), None),
        "health": (_configured_ai_engine_health_port(), None),
    }
    config = _read_merged_config_dict_for_system()
    if config:
        result["audiosocket"] = (_port((config.get("audiosocket") or {}).get("port", 8090)), None)
        result["websocket"] = (_port((config.get("websocket_media") or {}).get("port", 8787)), None)
        external = config.get("external_media") or {}
        result["rtp"] = _range(external.get("port_range") or external.get("rtp_port", 18080))
    return result


async def _ports():
    return await asyncio.to_thread(_read_ports)


def _scope(host):
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    return "all" if addr.is_unspecified else "loopback" if addr.is_loopback else "specific"


def _read_host():
    import psutil
    out = {}
    try:
        sock = os.stat("/var/run/docker.sock")
        if stat.S_ISSOCK(sock.st_mode):
            out["docker_socket_group"] = (sock.st_gid in {os.getegid(), *os.getgroups()}
                                         and os.access("/var/run/docker.sock", os.W_OK))
    except OSError:
        pass
    try:
        media = os.stat("/mnt/asterisk_media/ai-generated")
        configured = os.environ.get("ASTERISK_GID", "")
        required = stat.S_ISGID | stat.S_IRWXG
        if configured.isdecimal() and stat.S_ISDIR(media.st_mode):
            out["media_permissions"] = media.st_gid == int(configured) and media.st_mode & required == required
    except OSError:
        pass
    try:
        with Path("/sys/fs/selinux/enforce").open("rb") as control:
            mode = control.read(2).strip()
        if mode in (b"0", b"1"):
            out["selinux"] = "enforcing" if mode == b"1" else "permissive"
    except OSError:
        pass
    try:
        port = _port(os.getenv("UVICORN_PORT", 3003))
        scopes = {_scope(c.laddr.ip) for c in psutil.Process().net_connections(kind="inet")
                  if c.status == psutil.CONN_LISTEN and c.laddr.port == port}
        out["bind_admin"] = next((s for s in ("all", "specific", "loopback") if s in scopes), None)
    except (OSError, psutil.Error):
        pass
    return out


async def _host():
    return await asyncio.to_thread(_read_host)


async def _read_json(client, url, **kwargs):
    """Never retain an unbounded upstream body or follow a redirect carrying credentials."""
    async with client.stream("GET", url, **kwargs) as resp:
        if resp.status_code != 200:
            return resp.status_code, None
        raw = bytearray()
        async for chunk in resp.aiter_bytes(chunk_size=8192):
            if len(raw) + len(chunk) > 262144:
                return 200, None
            raw.extend(chunk)
        try:
            return 200, json.loads(raw)
        except (ValueError, RecursionError):
            return 200, None


async def _ari():
    from api.system import _ari_env_settings, _resolve_app_name
    settings, app = await asyncio.gather(asyncio.to_thread(_ari_env_settings), asyncio.to_thread(_resolve_app_name))
    host = settings["host"]
    if settings["scheme"] not in ("http", "https") or any(c in host for c in "/@?#\\"):
        return {}
    base = httpx.URL(scheme=settings["scheme"], host=host.strip("[]"), port=settings["port"])
    auth = (settings["username"], settings["password"]) if settings["username"] and settings["password"] else None
    out = {}
    async with httpx.AsyncClient(timeout=1.5, verify=settings["ssl_verify"], trust_env=False,
                                 follow_redirects=False, auth=auth) as client:
        async def info():
            code, body = await _read_json(client, base.copy_with(path="/ari/asterisk/info"))
            out["ari_http_answered"] = True
            system = body.get("system") if isinstance(body, dict) else None
            version = system.get("version") if isinstance(system, dict) else None
            if code == 200 and isinstance(version, str) and version.strip():
                out["ari_reachable"] = True
                if auth:
                    out["ari_login"] = True
            elif auth and code == 401:
                out["ari_login"] = False

        async def registration():
            if auth and app:
                code, rows = await _read_json(client, base.copy_with(path="/ari/applications"))
                if code == 200 and isinstance(rows, list) and all(isinstance(r, dict) and isinstance(r.get("name"), str) for r in rows):
                    out["app_registered"] = any(r["name"] == app for r in rows)
                    out["ari_reachable"] = True
        await info()
        if out.get("ari_login") is True:
            try:
                await registration()
            except httpx.HTTPError:
                pass
    return out


async def _local_listener():
    from api.live_status import status_hub
    snap = await status_hub.snapshot()
    local = snap.get("components", {}).get("local_ai_server", {})
    if (local.get("source"), local.get("publisher"), local.get("freshness")) != ("push", "local_ai_server", "fresh"):
        return {}
    observation = (local.get("details") or {}).get("listener") or {}
    scope = observation.get("scope")
    port = _port(observation.get("port"))
    if scope in ("loopback", "specific", "all") and port:
        return {"bind_local_ai": scope, "port": port}
    return {}


async def _engine():
    from api.system import _ai_engine_health_urls, _get_health_api_token
    urls, token = await asyncio.gather(asyncio.to_thread(_ai_engine_health_urls, "/health"),
                                       asyncio.to_thread(_get_health_api_token))
    async with httpx.AsyncClient(timeout=1.2, trust_env=False, follow_redirects=False) as client:
        for url in urls:
            try:
                status, body = await _read_json(client, url, params={"section": "connection"},
                                                headers={"Authorization": f"Bearer {token}"} if token else {})
            except httpx.ConnectError:
                continue
            if status == 200 and isinstance(body, dict) and body.get("section") == "connection":
                return body
            return {}
    return {}


_timeout = 3.5


async def _bounded(probe):
    try:
        observation = await asyncio.wait_for(probe(), timeout=_timeout)
        return observation if isinstance(observation, (dict, SetupFacts)) else {}
    except Exception:
        return {}


def _check(key, title, status, detail, fix, source):
    return Check(id=key, title=title, status=status, detail=detail, fix=fix, source=source)


async def _hosted_knowledge():
    from services.knowledge_agents import hosted_knowledge_counts
    return await asyncio.to_thread(hosted_knowledge_counts)


async def report() -> Report:
    host, ari, engine, setup, port_values, local, knowledge = await asyncio.gather(*(
        _bounded(probe) for probe in (_host, _ari, _engine, _setup, _ports, _local_listener, _hosted_knowledge)
    ))
    facts = {**host, **ari, **(asdict(setup) if isinstance(setup, SetupFacts) else {})}
    # Only the running engine may report its transport, owned listeners and bound interfaces.
    for key in ("transport", "pbx_loopback", "asterisk_connected", "audiosocket_listening", "rtp_listening", "bind_health", "bind_rtp",
                "bind_websocket", "bind_audiosocket"):
        if key in engine:
            facts[key] = engine[key]
    facts["bind_local_ai"] = local.get("bind_local_ai")
    if local.get("port"):
        port_values = {**port_values, "local_ai": (local["port"], None)}
    transport = facts.get("transport")
    def inactive(port_id):
        return transport in _TRANSPORT.values() and port_id in _TRANSPORT and _TRANSPORT[port_id] != transport

    checks = []
    for key, (title, source, good, bad, fix) in _RULES.items():
        value = facts.get(key)
        status, detail = "unknown", _UNKNOWN
        if key == "ari_reachable" and facts.get("ari_http_answered") is True:
            detail = "The HTTP endpoint answered, but its response did not identify Asterisk ARI."
        elif key.endswith("_from_asterisk"):
            detail = "A listener or an Admin connection cannot establish the path from the PBX."
        elif key == "firewall":
            detail = "The Asterisk host firewall policy is unavailable in this namespace."
        elif key == "asterisk_group":
            detail = "The host Asterisk group and the runtime group could not both be verified."
        elif key in ("dialplan_loaded", "dialplan_present", "dialplan_current", "test_call"):
            detail = "The PBX setup service has no verified observation for this check."
        if inactive(key.split("_", 1)[0]):
            status, detail = "not_applicable", "The running engine uses another media transport."
        elif value is True:
            status, detail = "pass", good
        elif value is False:
            status, detail = "fail", bad
        elif key == "rtp_listening" and transport == "externalmedia":
            detail = "RTP sockets are allocated during calls. No bound socket was verified."
        checks.append(_check(key, title, status, detail, fix if status == "fail" else "", source))

    mode = facts.get("selinux")
    level = "warn" if mode == "enforcing" else "pass" if mode == "permissive" else "unknown"
    checks.append(_check("selinux", "SELinux mode", level,
                         {"warn": "Enforcing. Media and data labels may need host verification.",
                          "pass": "Permissive mode was observed.", "unknown": "The host enforcement mode is unavailable."}[level],
                         _PREFLIGHT if level == "warn" else "", "SELinux control"))
    journal = facts.get("journal")
    journal = journal if isinstance(journal, str) else None
    level = "warn" if journal in ("open", "interrupted") else "pass" if journal == "clear" else "unknown"
    detail = {"open": "A setup operation is open.", "interrupted": "A setup operation was interrupted.",
              "clear": "No open or interrupted setup operation was found."}.get(journal, _UNKNOWN)
    checks.append(_check("setup_journal", "Setup journal", level, detail, _SETUP if level == "warn" else "", "PBX setup journal"))
    running_ports = engine.get("ports")
    if isinstance(running_ports, dict):
        port_values = {**port_values, **{k: v for k, v in running_ports.items() if k in ("health", "rtp", "websocket", "audiosocket")}}
    ports = []
    for key, (purpose, protocol) in _PORTS.items():
        pair = port_values.get(key)
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            first, last = pair
            if _port(first) and (last is None or (_port(last) and _port(last) >= _port(first))):
                ports.append(Port(id=key, purpose=purpose, protocol=protocol, port=_port(first), end_port=_port(last)))
        value = facts.get("bind_" + key)
        if inactive(key):
            level, detail = "not_applicable", "The running engine uses another media transport."
        elif value == "all":
            level, detail = "warn", "The listener accepts connections on all interfaces."
        elif value == "specific" and key in _TRANSPORT and facts.get("pbx_loopback") is True:
            level, detail = "warn", "The engine uses loopback for ARI and a non-loopback media interface. Verify whether remote media needs that interface."
        elif value in ("loopback", "specific"):
            level, detail = "pass", "Bound to loopback." if value == "loopback" else "Bound to a specific interface."
        else:
            level, detail = "unknown", "No socket owned by this service was verified."
        checks.append(_check("bind_" + key, purpose + " interface", level, detail,
                             "Review the bind address in Transport or Environment and restrict exposure to the required peers." if level == "warn" else "",
                             "Service socket"))
    if knowledge.get("assigned"):
        missing = knowledge["missing"]
        agent_label = "Agent" if missing == 1 else "Agents"
        checks.append(_check("hosted_agent_knowledge", "ElevenLabs Agent knowledge",
                             "warn" if missing else "unknown",
                             (f"Knowledge is inactive for {missing} active {agent_label} without a local prompt."
                              if missing else "The dashboard client tool cannot be verified from AVA."),
                             "Open the Agent in AVA and follow its ElevenLabs Knowledge instructions to set a local prompt, add the search tool in ElevenLabs and test a question.",
                             "Agent settings"))
    if engine.get("knowledge_rebuild_required") is True and knowledge.get("granted", 0) > 0:
        from src.knowledge.mount import ENGINE_REBUILD_CAUSE, ENGINE_REBUILD_FIX
        checks.append(_check("knowledge_engine_image", "Knowledge during calls", "warn",
                             ENGINE_REBUILD_CAUSE + " The Agent’s reference notes are unavailable; prompt-capable calls are instructed not to use general knowledge for business facts." +
                             (" A dashboard-owned ElevenLabs persona without a local prompt cannot receive that instruction; Knowledge remains unsupported on that path." if knowledge.get("missing") else ""),
                             ENGINE_REBUILD_FIX, "Engine"))
    return Report(checks=checks, ports=ports)


async def run_checks() -> list[Check]:
    return (await report()).checks
