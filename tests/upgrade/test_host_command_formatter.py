"""Pure shared command contracts; executable checks use an invented docker shim."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest
from scripts.upgrade_recovery import host_command as commands

BINDING = {
    "root": "/srv/AVA café 'quotes' $(literal) `literal`",
    "project": "invented-project",
    "docker_host": "unix:///run/user/501/fixture.sock",
    "compose_files": ["docker-compose.yml", "custom settings.yml"],
    "environment_files": ["private settings.env"],
}
ADDED_SELECTORS = ("COMPOSE_REMOVE_ORPHANS", "COMPOSE_ENV_FILES", "COMPOSE_DISABLE_ENV_FILE")


def shim(tmp_path):
    binary = tmp_path / "docker"
    binary.write_text(
        "#!" + sys.executable + "\nimport json,os,sys\n"
        "print(json.dumps({'args':sys.argv[1:],'env':{key:os.getenv(key) for key in "
        + repr(ADDED_SELECTORS + ("DOCKER_HOST", "DOCKER_CONTEXT"))
        + "}}))\n"
    )
    binary.chmod(0o700)
    return dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"])


@pytest.mark.parametrize("selector", ADDED_SELECTORS)
def test_recreate_clears_orphan_and_implicit_environment_selectors(tmp_path, selector):
    env = shim(tmp_path)
    env[selector] = "1"
    result = subprocess.run(
        ["/bin/bash", "-c", commands.recreate_command(**BINDING)],
        env=env, capture_output=True, text=True, check=True,
    )
    observed = json.loads(result.stdout)
    assert all(value is None for value in observed["env"].values())
    assert observed["args"][-8:] == [
        "up", "-d", "--no-deps", "--no-build", "--pull", "never",
        "--force-recreate", "ai_engine",
    ]
    assert observed["args"][:4] == [
        "--host", BINDING["docker_host"], "compose", "--project-directory"
    ]


@pytest.mark.parametrize("character", ["\u202e", "\u009b", "\u200d", "\n"])
@pytest.mark.parametrize("field", ["root", "docker_host", "compose_files", "environment_files"])
@pytest.mark.parametrize("operation", ["recreate_command", "inspection_command"])
def test_every_command_path_rejects_unicode_control_and_format_characters(
    character, field, operation
):
    values = dict(BINDING)
    if field.endswith("files"):
        values[field] = ["operator" + character + ".yml"]
    else:
        values[field] += character + "suffix"
    with pytest.raises(ValueError):
        getattr(commands, operation)(**values)


def test_bound_inspection_pins_special_paths_and_performs_only_ps():
    args = shlex.split(commands.inspection_command(**BINDING))
    start = args.index("docker")
    assert args[start : start + 5] == [
        "docker", "--host", BINDING["docker_host"], "compose", "--project-directory"
    ]
    assert BINDING["root"] in args
    assert str(Path(BINDING["root"]) / "custom settings.yml") in args
    assert str(Path(BINDING["root"]) / "private settings.env") in args
    assert args[-3:] == ["ps", "--all", "ai_engine"]
    assert all(name not in args for name in ("up", "restart", "build", "recreate"))


def test_proven_daemon_metadata_inspection_has_exact_project_service_filters():
    args = shlex.split(
        commands.inspection_command(
            docker_host=BINDING["docker_host"], project="invented-project"
        )
    )
    start = args.index("docker")
    assert args[start:] == [
        "docker", "--host", BINDING["docker_host"], "ps", "-a", "--filter",
        "label=com.docker.compose.project=invented-project", "--filter",
        "label=com.docker.compose.service=ai_engine", "--format",
        "table {{.Names}}\t{{.Status}}\t{{.Image}}",
    ]


def test_unknown_daemon_only_enumerates_contexts_with_no_inherited_selection(tmp_path):
    env = shim(tmp_path)
    env.update(
        DOCKER_HOST="tcp://never-contact.invalid:2375",
        DOCKER_CONTEXT="wrong-context",
        COMPOSE_REMOVE_ORPHANS="1",
        COMPOSE_ENV_FILES="never-read.env",
        COMPOSE_DISABLE_ENV_FILE="1",
    )
    result = subprocess.run(
        shlex.split(commands.inspection_command()),
        env=env, capture_output=True, text=True, check=True,
    )
    observed = json.loads(result.stdout)
    assert observed["args"] == ["context", "ls"]
    assert all(value is None for value in observed["env"].values())


def test_group_inspection_does_not_invent_a_service():
    args = shlex.split(commands.inspection_command(**BINDING, service=None))
    assert args[-2:] == ["ps", "--all"]


@pytest.mark.parametrize(
    "host", ["tcp://localhost:2375", "unix://relative", "unix:////ambiguous.sock"]
)
def test_invalid_supplied_daemon_never_silently_falls_back(host):
    with pytest.raises(ValueError):
        commands.inspection_command(docker_host=host)


def test_unknown_daemon_still_rejects_hidden_controls_in_supplied_path():
    with pytest.raises(ValueError):
        commands.inspection_command(root="/srv/hidden\u202epath")


@pytest.mark.parametrize("operation", ["recreate_command", "inspection_command"])
def test_multiple_explicit_custom_environment_files_preserve_order(operation):
    values = dict(BINDING)
    values["docker_host"] = "unix:///run/日本語 socket/quoted 'socket'"
    values["environment_files"] = ["first custom.env", "second 'custom'.env"]
    args = shlex.split(getattr(commands, operation)(**values))
    envs = [args[index + 1] for index, value in enumerate(args) if value == "--env-file"]
    assert envs == [str(Path(values["root"]) / name) for name in values["environment_files"]]
    assert args[args.index("--host") + 1] == values["docker_host"]


@pytest.mark.parametrize("field", ["project", "service"])
def test_unknown_daemon_rejects_nonpath_control_characters_too(field):
    with pytest.raises(ValueError):
        commands.inspection_command(**{field: "hidden\u202evalue"})
