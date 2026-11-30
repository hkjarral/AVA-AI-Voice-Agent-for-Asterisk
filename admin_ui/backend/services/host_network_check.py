"""Read-only host networking checks for the optional containers (AVA Bot, the AVA agent, WhatsApp).

Each optional container is keyed by its Compose profile and the Compose networks it
needs to reach Core through. Nothing here changes the host: the fix runs only through
the consented helper in ``host_network_fix``.
"""
import os
from pathlib import Path
import re
import secrets
import shlex
import threading
import time

# Compose profile -> the networks whose containers must reach Core on the host.
# Internal networks have no route to the host and are never listed.
PROFILES = {
    "ava-bot": ("bot_bridge",),
    "ava-agent": ("bot_bridge",),  # the agent shares the bot's bridge
    "whatsapp": ("whatsapp_egress",),
}
SCRIPT = "scripts/host-network-fix.sh"
STORAGE_COMMAND = "sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage"
TTL = 30

_CHAIN_FAILURE = re.compile(r"iptables|DOCKER-FORWARD|DOCKER-ISOLATION|No chain/target/match|chain .* does not exist", re.I)
_PROBE = ("import socket,sys\ns=socket.socket();s.settimeout(3)\n"
          "try:s.connect((sys.argv[1],int(sys.argv[2])))\nexcept OSError:sys.exit(1)")

SENTENCES = {
    "docker_chains_missing": (
        "Docker lost its network rules on this server (usually after a firewall restart), "
        "so AVA cannot create the network for its optional services."),
    "docker_restart_needs_downtime": (
        "Docker lost its network rules on this server. Restarting Docker fixes it, but Docker live-restore "
        "is off, so the restart would stop AVA and drop calls. Restart Docker when no calls are active."),
    "freepbx_firewall_blocks_bridge": (
        "The FreePBX firewall blocks AVA's optional services from reaching AVA on this server."),
    "freepbx_firewall_unverified": (
        "This server runs the FreePBX firewall, which blocks AVA's optional services until their network is trusted."),
    "bridge_unreachable": (
        "AVA's optional service cannot reach AVA on this server. A host firewall is probably blocking its Docker network."),
    "storage_marker_stale": (
        "Run the storage preparation again: Docker restarted, so AVA's update helper cannot start until "
        "the storage check is repeated."),
    "check_unavailable": "AVA could not check this server's Docker networking.",
}
FIXABLE = {"docker_chains_missing", "freepbx_firewall_blocks_bridge", "freepbx_firewall_unverified", "storage_marker_stale"}

_cache = {}
_lock = threading.Lock()


def project_root():
    return Path(os.getenv("PROJECT_ROOT", "/app/project"))


def state_dir():
    return project_root() / ".agent" / "host-network"


def fallback_command(host_root):
    return f"cd {shlex.quote(host_root)} && sudo bash {SCRIPT}"


def storage_command(host_root):
    return f"cd {shlex.quote(host_root)} && {STORAGE_COMMAND}"


def finding(code, host_root):
    item = {"code": code, "sentence": SENTENCES[code], "fixable": code in FIXABLE}
    item["command"] = storage_command(host_root) if code == "storage_marker_stale" else fallback_command(host_root)
    return item


def invalidate():
    with _lock:
        _cache.clear()


def _docker_client():
    import docker
    return docker.from_env()


def chains_state(client):
    """Create and remove a throwaway bridge: Docker needs its iptables chains for both."""
    # Not strictly read-only: it creates and removes one throwaway Docker bridge.
    name = "aava-netcheck-" + secrets.token_hex(4)
    try:
        network = client.networks.create(name, driver="bridge", labels={"aava.netcheck": "1"})
    except Exception as exc:
        return "missing" if _CHAIN_FAILURE.search(str(exc)) else "unknown"
    try:
        network.remove()
    except Exception:
        pass
    return "present"


def _networks(client, name):
    labels = [f"com.docker.compose.network={name}"]
    if project := (os.getenv("COMPOSE_PROJECT_NAME") or "").strip():
        labels.append(f"com.docker.compose.project={project}")
    return client.networks.list(filters={"label": labels})


def reach_state(client, network_name, port):
    """(subnet, state) where state is reachable, blocked or None when nothing can be probed."""
    networks = _networks(client, network_name)
    if not networks:
        return None, None
    network = networks[0]
    network.reload()
    attrs = network.attrs or {}
    config = ((attrs.get("IPAM") or {}).get("Config") or [{}])[0]
    subnet, gateway = config.get("Subnet"), config.get("Gateway")
    if not gateway:
        return subnet, None
    for container_id in (attrs.get("Containers") or {}):
        try:
            container = client.containers.get(container_id)
            if container.status != "running":
                continue
            code = container.exec_run(["python3", "-c", _PROBE, gateway, str(port)]).exit_code
        except Exception:
            continue
        if code == 0:
            return subnet, "reachable"
        if code == 1:
            return subnet, "blocked"
    return subnet, None


def freepbx_detected():
    """Inferred from the host preflight manifest; the helper re-detects with privilege."""
    import json
    try:
        value = json.loads((project_root() / "data" / "asterisk_status.json").read_text())
        return (value.get("freepbx") or {}).get("detected") is True
    except (OSError, ValueError, AttributeError):
        return False


def trusted_subnets():
    """Subnets the helper recorded as trusted in the FreePBX firewall."""
    try:
        return {line.strip() for line in (state_dir() / "trusted").read_text().splitlines() if line.strip()}
    except OSError:
        return set()


def storage_stale(host_root):
    from fastapi import HTTPException
    from services import update_preflight
    try:
        update_preflight.check(host_root)
    except HTTPException as exc:
        return "--prepare-external-storage" in str(exc.detail)
    except Exception:
        return False
    return False


def _host_root():
    from api import system
    try:
        return system._project_host_root_from_admin_ui_container()
    except Exception:
        return str(project_root())


def check(profile="ava-bot", *, client=None, host_root=None, storage=None, use_cache=True):
    """Classify the host before an optional install or after a failure. Read-only."""
    if profile not in PROFILES:
        raise ValueError("unknown profile")
    now = time.monotonic()
    if use_cache:
        with _lock:
            hit = _cache.get(profile)
            if hit and now - hit[0] < TTL:
                return hit[1]
    host_root = host_root or _host_root()
    storage = storage or storage_stale
    findings, subnets, freepbx = [], [], freepbx_detected()
    live_restore = None
    try:
        client = client or _docker_client()
        live_restore = bool((client.info() or {}).get("LiveRestoreEnabled"))
        if chains_state(client) == "missing":
            findings.append(finding("docker_chains_missing" if live_restore else "docker_restart_needs_downtime", host_root))
        port = int(os.getenv("UVICORN_PORT") or 3003)
        blocked = unknown = False
        for name in PROFILES[profile]:
            subnet, state = reach_state(client, name, port)
            if subnet:
                subnets.append(subnet)
            blocked |= state == "blocked"
            unknown |= state is None
        if blocked:
            findings.append(finding("freepbx_firewall_blocks_bridge" if freepbx else "bridge_unreachable", host_root))
        elif freepbx and unknown and not (subnets and set(subnets) <= trusted_subnets()):
            findings.append(finding("freepbx_firewall_unverified", host_root))
    except Exception:
        findings.append(finding("check_unavailable", host_root))
    if storage(host_root):
        findings.append(finding("storage_marker_stale", host_root))
    result = {
        "profile": profile, "ok": not findings, "findings": findings, "freepbx": freepbx,
        "live_restore": live_restore, "subnets": subnets,
        "fixable": any(item["fixable"] for item in findings),
        "fix_plan": fix_plan(findings, subnets),
        "fallback_command": fallback_command(host_root),
    }
    with _lock:
        _cache[profile] = (now, result)
    return result


def fix_plan(findings, subnets):
    """The exact host changes the consent dialog names."""
    codes = {item["code"] for item in findings if item["fixable"]}
    plan = []
    if codes & {"freepbx_firewall_blocks_bridge", "freepbx_firewall_unverified"}:
        nets = ", ".join(subnets) or "AVA's optional-service networks"
        plan.append(f"Add {nets} to the FreePBX firewall's trusted networks and restart the FreePBX firewall.")
    if codes & {"docker_chains_missing", "freepbx_firewall_blocks_bridge", "freepbx_firewall_unverified"}:
        plan.append("Restart Docker if its network rules are missing. Containers and calls keep running "
                    "(live-restore); it runs only when no calls are active.")
    if codes:
        plan.append("Run AVA's update storage preparation again when Docker restarted or it is out of date.")
        plan.append("Check the result and show it here.")
    return plan
