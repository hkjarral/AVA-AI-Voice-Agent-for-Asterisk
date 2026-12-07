"""Fresh administrator-only recovery notice. No commands are dispatched or stored."""

import os

_MESSAGE = (
    "The engine is running a temporary recovery setup from AVA's last restart attempt."
)
_GUIDANCE = "Pause new calls at the PBX and let current calls finish before running a command on the server."
_STEPS = (
    "Fix the setting that failed in the same settings page and save.",
    "Run this command on the server to return the engine to your saved configuration:",
    "Check that this message is gone.",
)
_UNVERIFIED_STEPS = (
    "Keep calls paused and resolve the verification issue shown above.",
    "Run this read-only inspection command on the server:",
    "Refresh Home. No engine recreate command is available until AVA can verify the saved configuration.",
)


def _belongs_to_installation(container, host_root, project_root):
    attrs = getattr(container, "attrs", None) or {}
    labels = (attrs.get("Config") or {}).get("Labels") or {}
    if (
        labels.get("com.docker.compose.service") != "ai_engine"
        or labels.get("com.docker.compose.project.working_dir") != host_root
    ):
        return False
    anchors = {
        (os.path.join(host_root, "src"), "/app/src"),
        (os.path.join(host_root, "main.py"), "/app/main.py"),
        (os.path.join(host_root, "config"), "/app/config"),
        (host_root, project_root),
    }
    mounts = attrs.get("Mounts")
    return (
        isinstance(mounts, list)
        and len(mounts) <= 1000
        and any(
            isinstance(mount, dict)
            and mount.get("Type") == "bind"
            and (mount.get("Source"), mount.get("Destination")) in anchors
            for mount in mounts
        )
    )


def _marked(container, marker):
    attrs = getattr(container, "attrs", None) or {}
    return marker in ((attrs.get("Config") or {}).get("Labels") or {})


def _current_engines(client, host_root, project_root, marker):
    candidates = client.containers.list(
        all=True,
        filters={
            "label": [
                "com.docker.compose.service=ai_engine",
                "com.docker.compose.project.working_dir=" + host_root,
            ]
        },
    )
    if not isinstance(candidates, list) or len(candidates) > 1000:
        return []
    result = []
    for container in candidates:
        initial = _belongs_to_installation(container, host_root, project_root)
        try:
            container.reload()
        except Exception:
            if initial and _marked(container, marker):
                result.append((container, False))
            continue
        if _belongs_to_installation(container, host_root, project_root):
            result.append((container, True))
    return result


def _project_peer_issue(client, project, identity):
    """Compose's project scope can include engines outside this checkout."""
    try:
        peers = client.containers.list(
            all=True,
            filters={
                "label": [
                    "com.docker.compose.project=" + project,
                    "com.docker.compose.service=ai_engine",
                ]
            },
        )
        if not isinstance(peers, list) or len(peers) > 1000:
            return (
                "AVA cannot verify the engine container set for this Compose project."
            )
        running = []
        for peer in peers:
            peer.reload()
            attrs = getattr(peer, "attrs", None) or {}
            labels = (attrs.get("Config") or {}).get("Labels") or {}
            state = (attrs.get("State") or {}).get("Running")
            if (
                labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.service") != "ai_engine"
                or type(state) is not bool
            ):
                return (
                    "AVA cannot verify every engine container in this Compose project."
                )
            if state:
                running.append(peer.id)
        if running != [identity]:
            return "AVA cannot identify one running engine for this Compose project."
    except Exception:
        return "AVA could not inspect every engine container in this Compose project."
    return None


def _unverified(
    system,
    reason,
    client,
    host_root,
    project_root,
    binding=None,
    message=_MESSAGE,
    project=None,
):
    try:
        advice = system._compose_inspection_advice(
            binding,
            "ai_engine",
            client=client,
            host_root=host_root,
            project_root=project_root,
            project=project,
            reason=reason,
            metadata_only=True,
        )
    except Exception:
        advice = {
            "command": system._host_command_builder().inspection_command(),
            "reason": reason,
        }
    return {
        "state": "unverified",
        "message": message,
        "guidance": _GUIDANCE,
        "steps": list(_UNVERIFIED_STEPS),
        "reason": advice["reason"],
        "inspection_command": advice["command"],
        "host_command": None,
    }


def read(is_admin):
    if not is_admin:
        return None
    from api import system

    client = None
    host_root = None
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    binding = None
    project = None
    marked = False
    reason = "AVA cannot identify exactly one Admin stack for this installation."
    message = _MESSAGE

    def unverified(explanation, *, bound=None, observed_message=None):
        return _unverified(
            system,
            explanation,
            client,
            host_root,
            project_root,
            bound,
            message=observed_message or message,
            project=project,
        )

    try:
        client = system.docker.from_env()
        host_root = system._compose_bound_project_root(client, project_root)
        engines = _current_engines(
            client, host_root, project_root, system._RECREATE_PROVENANCE_LABEL
        )
        marked = any(
            _marked(container, system._RECREATE_PROVENANCE_LABEL)
            for container, _ in engines
        )
        if not marked:
            return None
        live_marked = any(
            refreshed
            and _marked(container, system._RECREATE_PROVENANCE_LABEL)
            and (container.attrs.get("State") or {}).get("Running") is True
            for container, refreshed in engines
        )
        stopped_marked = any(
            refreshed
            and _marked(container, system._RECREATE_PROVENANCE_LABEL)
            and (container.attrs.get("State") or {}).get("Running") is False
            for container, refreshed in engines
        )
        if not live_marked:
            message = (
                "A stopped engine container still has temporary recovery settings."
                if stopped_marked
                else "An engine has a recovery marker, but AVA cannot verify its current state."
            )
        if len(engines) != 1:
            return unverified("Multiple engine containers identify this installation.")
        container, refreshed = engines[0]
        if not refreshed:
            return unverified(
                "AVA could not refresh the marked engine's current state."
            )
        labels = dict((container.attrs.get("Config") or {}).get("Labels") or {})
        project = labels.get("com.docker.compose.project")
        if (container.attrs.get("State") or {}).get("Running") is not True:
            return unverified(
                "The engine with temporary recovery settings is not running."
            )
        identity = container.id
        admin = system._compose_stack_container(client, host_root, project_root)
        reason = "AVA cannot verify the engine's saved Compose and environment files."
        binding = system._compose_operation_binding(
            "ai_engine", client=client, host_root=host_root
        )
        if binding["container"].id != identity or binding["labels"] != labels:
            return unverified(
                "The engine identity changed while AVA was checking it.",
                observed_message="The engine's recovery state changed while AVA was checking it.",
            )
        container.reload()
        if (container.attrs.get("State") or {}).get("Running") is not True or (
            container.attrs.get("Config") or {}
        ).get("Labels") != labels:
            return unverified(
                "The engine state changed while AVA was checking it.",
                observed_message="The engine's recovery state changed while AVA was checking it.",
            )
        peer_issue = _project_peer_issue(client, binding["project"], identity)
        if peer_issue:
            return unverified(peer_issue, bound=binding)
        reason = "AVA cannot verify a single local Docker socket and current stack for this installation."
        command = system._compose_verified_host_command(
            binding, "ai_engine", admin=admin
        )
        return {
            "state": "recovery_configuration",
            "message": _MESSAGE,
            "guidance": _GUIDANCE,
            "steps": list(_STEPS),
            "reason": None,
            "inspection_command": None,
            "host_command": command,
        }
    except Exception:
        return unverified(reason, bound=binding) if marked else None
