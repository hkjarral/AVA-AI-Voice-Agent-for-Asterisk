"""Bounded, read-only observations. Raw names, addresses and responses stay with each probe."""
import asyncio
import errno
from time import monotonic as _cache_clock
from weakref import WeakKeyDictionary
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
    journal: Literal["clear", "open", "interrupted", "damaged"] | None = None
    audiosocket_from_asterisk: bool | None = None
    rtp_from_asterisk: bool | None = None


def _journal_status():
    from services.admin_state import configured_state_dir
    from services.pbx_journal import DamagedJournal, open_run, operation_active
    try:
        if configured_state_dir() is None:
            return None
        row = open_run()
        if row is None:
            return "clear"
        if row["state"] in ("interrupted", "rollback_failed"):
            return "interrupted"
        if row["state"] in ("running", "rolling_back") and operation_active() is False:
            return "interrupted"
        return "open"
    except DamagedJournal:
        return "damaged"
    except Exception:
        return None


# Timed-out asyncio.to_thread awaiters do not stop their underlying workers.
# Retain one real read per producer until it finishes so repeated dashboard or
# diagnostic reads cannot fill the shared executor with abandoned copies.
_worker_reads = WeakKeyDictionary()


async def _worker_read(function, *args):
    loop = asyncio.get_running_loop()
    active = _worker_reads.setdefault(loop, {})
    key = (function, args)
    task = active.get(key)
    if task is None or task.done():
        task = loop.create_task(asyncio.to_thread(function, *args))
        active[key] = task
        def finished(done):
            if active.get(key) is done:
                active.pop(key, None)
            if not done.cancelled():
                done.exception()  # Observe failures even after all readers timed out.
        task.add_done_callback(finished)
    return await asyncio.shield(task)


async def _setup() -> SetupFacts:
    from services.pbx_detect import recent_dialplan_presence

    from services import pbx_audio, pbx_setup

    presence, journal, dialplan, diagnostic = await asyncio.gather(
        _worker_read(recent_dialplan_presence), _worker_read(_journal_status),
        pbx_setup.last_verified_dialplan(), _worker_read(pbx_audio.latest_test_facts),
        return_exceptions=True,
    )
    return SetupFacts(dialplan_present=presence if isinstance(presence, bool) else None,
                      journal=journal if isinstance(journal, str) else None,
                      **(dialplan if isinstance(dialplan, dict) else {}),
                      **(diagnostic if isinstance(diagnostic, dict) else {}))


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
    "media_permissions": ("Shared media directory", "Media mount", "The directory has the configured Asterisk group and group read, write, traverse and inheritance bits.", "The directory does not have the expected group or permissions.", _PREFLIGHT),
    "asterisk_connected": ("Asterisk connected", "Engine ARI WebSocket", "The engine has an established ARI connection.", "The engine reports its ARI connection is down.", _SETUP),
    "ari_reachable": ("ARI HTTP reachable", "ARI HTTP", "The endpoint returned a recognizable Asterisk ARI response.", "The configured listener refused the connection.", _SETUP),
    "ari_login": ("ARI login accepted", "ARI HTTP", "The authenticated ARI information request succeeded.", "The configured endpoint rejected the login with HTTP 401.", _SETUP),
    "app_registered": ("Engine app registered", "ARI applications", "Asterisk lists the configured application.", "Asterisk did not list the configured application.", _SETUP),
    "audiosocket_listening": ("AudioSocket listening", "Engine socket", "The engine has a listening AudioSocket socket.", "The selected engine listener is stopped.", _MEDIA),
    "rtp_listening": ("RTP range listening", "Engine socket", "An allocated media socket is bound inside the configured UDP range.", "The engine RTP service is stopped.", _MEDIA),
    "audiosocket_from_asterisk": ("AudioSocket reachable from Asterisk", "PBX media evidence", "The last finished self-test received the expected audio marker.", "The last finished self-test did not verify the audio marker.", _MEDIA),
    "rtp_from_asterisk": ("RTP reachable from Asterisk", "PBX media evidence", "The last finished self-test received the expected audio marker.", "The last finished self-test did not verify the audio marker.", _MEDIA),
    "dialplan_present": ("Managed dialplan present", "PBX setup", "The managed block is present.", "The managed block was checked and is absent.", _SETUP),
    "dialplan_loaded": ("Dialplan loaded", "Asterisk dialplan", "Setup last verified the loaded Agent routes and their source in Asterisk.", "Asterisk reports the managed dialplan absent.", _SETUP),
    "dialplan_current": ("Dialplan up to date", "PBX setup", "The last verified routes match the configured Agent roster and application.", "The managed block or Agent routing settings have changed since verification.", _SETUP),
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
    return await _worker_read(_read_ports)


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
    return await _worker_read(_read_host)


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
    settings, app = await asyncio.gather(_worker_read(_ari_env_settings), _worker_read(_resolve_app_name))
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
        try:
            await info()
        except httpx.ConnectError as exc:
            # httpcore/anyio wrap the OS error (and sometimes an ExceptionGroup).
            # DNS, TLS and mixed causes do not establish that this listener refused.
            def refused(error):
                if isinstance(error, BaseExceptionGroup):
                    return all(refused(child) for child in error.exceptions)
                if isinstance(error, ConnectionRefusedError) or getattr(error, "errno", None) == errno.ECONNREFUSED:
                    return True
                cause = error.__cause__ or error.__context__
                return cause is not None and refused(cause)
            return {"ari_reachable": False} if refused(exc) else {}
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
    urls, token = await asyncio.gather(_worker_read(_ai_engine_health_urls, "/health"),
                                       _worker_read(_get_health_api_token))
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


async def _call_history():
    from src.core.call_history_mount import observe
    return await _worker_read(observe)


async def _hosted_knowledge():
    from services.knowledge_agents import hosted_knowledge_counts
    return await _worker_read(hosted_knowledge_counts)


async def _build_report() -> Report:
    from src.core.call_history_mount import compare
    host, ari, engine, setup, port_values, local, history, knowledge = await asyncio.gather(*(
        _bounded(probe) for probe in (_host, _ari, _engine, _setup, _ports, _local_listener, _call_history, _hosted_knowledge)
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

    status, detail, fix = compare(history, engine.get("call_history_store"))
    checks = [_check("call_history_store", "Shared call history", status, detail, fix, "Admin and engine data mounts")]
    for key, (title, source, good, bad, fix) in _RULES.items():
        value = facts.get(key)
        status, detail = "unknown", _UNKNOWN
        if key == "ari_reachable" and facts.get("ari_http_answered") is True:
            detail = "The HTTP endpoint answered, but its response did not identify Asterisk ARI."
        elif key.endswith("_from_asterisk"):
            detail = "A listener or an Admin connection cannot establish the path from the PBX."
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
    level = "fail" if journal == "damaged" else "warn" if journal in ("open", "interrupted") else "pass" if journal == "clear" else "unknown"
    detail = {"open": "A setup operation is open.", "interrupted": "A setup operation was interrupted.",
              "damaged": "The setup journal could not be read and requires administrator recovery.",
              "clear": "No open or interrupted setup operation was found."}.get(journal, _UNKNOWN)
    checks.append(_check("setup_journal", "Setup journal", level, detail,
                         "Ask an administrator to open System → Asterisk and review the manual recovery instructions." if journal == "damaged"
                         else "Open System → Asterisk and choose Finish cleaning up." if journal == "interrupted"
                         else _SETUP if level == "warn" else "", "PBX setup journal"))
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


# Manual Connection Check and Home join the same complete report while it is
# running. Completed manual reports are not cached: an explicit retry is fresh.
_report_tasks = WeakKeyDictionary()


async def report() -> Report:
    loop = asyncio.get_running_loop()
    task = _report_tasks.get(loop)
    if task is None or task.done():
        task = loop.create_task(_build_report(), name="connection-check-report")
        _report_tasks[loop] = task
        def finished(done):
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
    return await asyncio.shield(task)


async def run_checks() -> list[Check]:
    return (await report()).checks


# Each Admin worker has one bounded refresh on its own event loop. Home reads
# never wait for an ARI login. Serve the last sample briefly during refresh.
_home_cache = WeakKeyDictionary()
_HOME_REFRESH_SECONDS = 15
_HOME_STALE_SECONDS = 60


async def cached_checks():
    loop = asyncio.get_running_loop()
    state = _home_cache.setdefault(loop, {"refresh_at": 0, "discard_at": 0, "checks": [], "task": None})
    now = _cache_clock()
    if now >= state["refresh_at"] and state["task"] is None:
        async def refresh():
            try:
                checks = await run_checks()
                if checks:
                    state["checks"] = checks
                    state["discard_at"] = _cache_clock() + _HOME_REFRESH_SECONDS + _HOME_STALE_SECONDS
            except Exception:
                pass  # A failed refresh cannot extend the lifetime of the previous sample.
            finally:
                state["refresh_at"] = _cache_clock() + _HOME_REFRESH_SECONDS
                state["task"] = None
        state["task"] = loop.create_task(refresh())
    if state["checks"] and now < state["discard_at"]:
        return state["checks"]
    running = state["task"] is not None
    return [Check(id="connection_check", title="Connection check", status="unknown",
                  detail=("Connection check is running. Results are not yet available." if running
                          else "Connection check is unavailable. Open Connection Check to retry."),
                  fix="", source="Admin diagnostic refresh")]


async def stop_cached_checks():
    loop = asyncio.get_running_loop()
    state = _home_cache.pop(loop, None)
    if state and state["task"] is not None:
        task = state["task"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    report_task = _report_tasks.pop(loop, None)
    if report_task is not None:
        report_task.cancel()
        await asyncio.gather(report_task, return_exceptions=True)
    # Stop the producer first; callbacks can remove entries as cancellation runs,
    # so retain an immutable task list before awaiting worker cleanup.
    tasks = list(_worker_reads.pop(loop, {}).values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
