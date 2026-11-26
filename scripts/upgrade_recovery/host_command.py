"""Pure host command formatting shared by Admin and standalone recovery tools.

Callers must first verify the installation, current stack, files and Unix socket.
No inspection, environment lookup, file read or command execution happens here.
"""

import os
import re
import shlex
import unicodedata

SELECTORS = (
    "COMPOSE_FILE",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_PROFILES",
    "COMPOSE_PATH_SEPARATOR",
    "COMPOSE_REMOVE_ORPHANS",
    "COMPOSE_ENV_FILES",
    "COMPOSE_DISABLE_ENV_FILE",
    "DOCKER_CONTEXT",
    "DOCKER_HOST",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
)
SERVICES = ("ai_engine", "admin_ui", "local_ai_server", "ava_bot")
METADATA_FORMAT = "table {{.Names}}\t{{.Status}}\t{{.Image}}"


def canonical_absolute(path):
    return (
        isinstance(path, str)
        and path.startswith("/")
        and not path.startswith("//")
        and os.path.normpath(path) == path
        and not any(unicodedata.category(c) in ("Cc", "Cf") for c in path)
    )


def _root(path):
    if not canonical_absolute(path):
        raise ValueError("A verified installation path is required")


def _project(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,199}", value)
    ):
        raise ValueError("A verified project is required")


def _host(value):
    if (
        not isinstance(value, str)
        or not value.startswith("unix://")
        or not canonical_absolute(value[len("unix://") :])
    ):
        raise ValueError("A verified host Unix socket is required")


def _service(value):
    if value not in SERVICES:
        raise ValueError("A single supported service is required")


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
            raise ValueError("A selector is outside the verified installation or repeated")
        selected.append(path)
    return selected


def _prefix(docker_host):
    args = ["env"]
    for key in SELECTORS:
        args.extend(["-u", key])
    args.append("docker")
    if docker_host is not None:
        _host(docker_host)
        args.extend(["--host", docker_host])
    return args


def _compose_args(root, project, docker_host, files, envs):
    args = _prefix(docker_host)
    args.extend(["compose", "--project-directory", root])
    for path in envs:
        args.extend(["--env-file", path])
    args.extend(["-p", project])
    for path in files:
        args.extend(["-f", path])
    return args


def _format(args):
    return " ".join(shlex.quote(value) for value in args)


def recreate_command(
    root,
    project,
    docker_host,
    compose_files,
    environment_files=None,
    service="ai_engine",
):
    """Format only a single, positively bound service, with no ambient selectors."""
    _root(root)
    _project(project)
    _host(docker_host)
    _service(service)
    envs = _paths(root, [".env"] if environment_files is None else environment_files)
    files = _paths(root, compose_files)
    args = _compose_args(root, project, docker_host, files, envs)
    args.extend(
        [
            "up", "-d", "--no-deps", "--no-build", "--pull", "never",
            "--force-recreate", service,
        ]
    )
    return _format(args)


def inspection_command(
    *,
    docker_host=None,
    root=None,
    project=None,
    compose_files=None,
    environment_files=None,
    service="ai_engine",
):
    """Format a read-only observation using only supplied, proven authority.

    Without a verified host, enumerate contexts; never query a default daemon.
    A partial binding permits metadata observation on a verified host only.
    Callers supply the reason they could not establish stronger authority.
    """
    if root is not None:
        _root(root)
    if project is not None:
        _project(project)
    if docker_host is not None:
        _host(docker_host)
    if service is not None:
        _service(service)
    files, envs = [], []
    if compose_files is not None or environment_files is not None:
        if root is None:
            raise ValueError("Selector paths require a verified installation")
        if compose_files is not None:
            files = _paths(root, compose_files)
        if environment_files is not None:
            envs = _paths(root, environment_files)
    if docker_host is None:
        args = _prefix(None) + ["context", "ls"]
    elif root is not None and project is not None and files and envs:
        args = _compose_args(root, project, docker_host, files, envs) + ["ps", "--all"]
        if service is not None:
            args.append(service)
    else:
        args = _prefix(docker_host) + ["ps", "-a"]
        if project is not None:
            args.extend(["--filter", "label=com.docker.compose.project=" + project])
        if service is not None:
            args.extend(["--filter", "label=com.docker.compose.service=" + service])
        args.extend(["--format", METADATA_FORMAT])
    return _format(args)
