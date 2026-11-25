"""Fresh administrator-only recovery notice. No commands are dispatched or stored."""
import os
import shlex


_GUIDANCE = (
    "Fix the recent setting first in the same settings page and save. "
    "Pause new calls at the PBX and let current calls finish before running the command on the Docker host. "
    "It loads the saved canonical configuration for ai_engine only. Then check Connection Check and service state before reopening calls."
)
_UNVERIFIED = {
    "state": "unverified",
    "message": "The engine has a recovery configuration marker, but its current configuration cannot be verified.",
    "guidance": "Keep calls paused. Review Docker Services and the recorded installation with support before another restart. No recreate command is available.",
    "host_command": None,
}


def read(is_admin):
    if not is_admin:
        return None
    from api import system

    marked = False
    try:
        client = system.docker.from_env()
        host_root = system._project_host_root_from_admin_ui_container()
        stack = system._compose_stack_labels(
            client, host_root, os.getenv("PROJECT_ROOT", "/app/project")
        )
        container = system._find_compose_service_container(
            client, "ai_engine", project=stack["com.docker.compose.project"]
        )
        if container is None:
            return None
        container.reload()
        labels = dict((container.attrs.get("Config") or {}).get("Labels") or {})
        marked = system._RECREATE_PROVENANCE_LABEL in labels
        if not marked:
            return None
        if (container.attrs.get("State") or {}).get("Running") is not True:
            return dict(_UNVERIFIED)
        identity = container.id
        binding = system._compose_operation_binding(
            "ai_engine", client=client, host_root=host_root
        )
        if binding["container"].id != identity or binding["labels"] != labels:
            return dict(_UNVERIFIED)
        system._verify_compose_operation_binding(binding)
        container.reload()
        still_running = (container.attrs.get("State") or {}).get("Running") is True
        still_same_labels = (container.attrs.get("Config") or {}).get("Labels") == labels
        if not still_running or not still_same_labels:
            return dict(_UNVERIFIED)
        candidates = client.containers.list(all=True, filters={"label": [
            "com.docker.compose.project=" + binding["project"],
            "com.docker.compose.service=ai_engine",
        ]})
        if not isinstance(candidates, list) or len(candidates) > 1000:
            return dict(_UNVERIFIED)
        running = [item for item in candidates if (item.attrs.get("State") or {}).get("Running") is True]
        if len(running) != 1 or running[0].id != identity:
            return dict(_UNVERIFIED)
        command = "cd " + shlex.quote(binding["host_root"]) + " && " + shlex.join([
            "docker", "compose", "--project-directory", binding["host_root"],
            *shlex.split(binding["files"]), *shlex.split(binding["environment"]),
            "-p", binding["project"], "up", "-d", "--no-deps", "--no-build",
            "--pull", "never", "--force-recreate", "ai_engine",
        ])
        return {
            "state": "recovery_configuration",
            "message": "The engine is still using a recovered configuration rather than the saved canonical configuration.",
            "guidance": _GUIDANCE,
            "host_command": command,
        }
    except Exception:
        # Exception text, raw labels and Docker environment are never returned.
        return dict(_UNVERIFIED) if marked else None
