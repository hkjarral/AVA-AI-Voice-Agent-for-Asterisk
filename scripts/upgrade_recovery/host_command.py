"""Pure host command formatting shared by Admin and standalone recovery tools.

Callers must first verify the installation, current stack, files and Unix socket.
No inspection, environment lookup, file read or command execution happens here.
"""

import os
import re
import shlex

SELECTORS = (
    "COMPOSE_FILE",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_PROFILES",
    "COMPOSE_PATH_SEPARATOR",
    "DOCKER_CONTEXT",
    "DOCKER_HOST",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
)


def canonical_absolute(path):
    return (
        isinstance(path, str)
        and path.startswith("/")
        and not path.startswith("//")
        and os.path.normpath(path) == path
        and not any(ord(c) < 32 or ord(c) == 127 for c in path)
    )


def _paths(root, values):
    if not isinstance(values, (list, tuple)) or not values or len(values) > 128:
        raise ValueError("A bounded verified selector list is required")
    selected = []
    for value in values:
        if not isinstance(value, str) or not value:
            raise ValueError("A verified selector path is required")
        path = os.path.join(root, value)
        if (
            not canonical_absolute(path)
            or os.path.commonpath([root, path]) != root
            or path == root
            or path in selected
        ):
            raise ValueError(
                "A selector is outside the verified installation or repeated"
            )
        selected.append(path)
    return selected


def recreate_command(
    root,
    project,
    docker_host,
    compose_files,
    environment_files=None,
    service="ai_engine",
):
    """Format only a single, positively bound service, with no ambient selectors."""
    if (
        not canonical_absolute(root)
        or not isinstance(project, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,199}", project)
    ):
        raise ValueError("A verified installation and project are required")
    if (
        not isinstance(docker_host, str)
        or not docker_host.startswith("unix://")
        or not canonical_absolute(docker_host[len("unix://") :])
    ):
        raise ValueError("A verified host Unix socket is required")
    if service not in ("ai_engine", "admin_ui", "local_ai_server", "ava_bot"):
        raise ValueError("A single supported service is required")
    envs = _paths(root, [".env"] if environment_files is None else environment_files)
    files = _paths(root, compose_files)
    args = ["env"]
    for key in SELECTORS:
        args.extend(["-u", key])
    args.extend(
        ["docker", "--host", docker_host, "compose", "--project-directory", root]
    )
    for path in envs:
        args.extend(["--env-file", path])
    args.extend(["-p", project])
    for path in files:
        args.extend(["-f", path])
    args.extend(
        [
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--force-recreate",
            service,
        ]
    )
    return " ".join(shlex.quote(value) for value in args)
