"""Exercise the shipped packaging against local manifests and a recording Compose double."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_private_bridge_and_volume_contract():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_bytes())
    services = compose["services"]
    bot = services["ava_bot"]
    assert bot["profiles"] == ["ava-bot"]
    assert bot["read_only"] and bot["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in bot["security_opt"]
    for key in ("privileged", "ports", "env_file", "network_mode", "pid", "devices"):
        assert key not in bot
    assert set(bot["volumes"]) == {
        "bot_private:/var/lib/ava-bot:rw",
        "bot_public:/run/ava-chat-public:rw",
        "agent_public:/run/ava-agent-public:rw",
        "agent_trust:/run/ava-agent-trust:ro",
    }
    assert bot["networks"]["bot_bridge"]["ipv4_address"] == "${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}"
    assert (
        "AVA_CHAT_BOT_PEER_IP=${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}"
        in services["admin_ui"]["environment"]
    )
    assert "bot_public:/run/ava-chat-public:ro" in services["admin_ui"]["volumes"]
    assert compose["networks"]["bot_bridge"]["ipam"]["config"] == [
        {
            "subnet": "${AVA_CHAT_BOT_SUBNET:-172.31.248.0/29}",
            "gateway": "${AVA_CHAT_BOT_GATEWAY:-172.31.248.1}",
        }
    ]
    for name, service in services.items():
        if name != "ava_bot":
            assert not any(v.startswith("bot_private:") for v in service.get("volumes", []))
        if name not in ("ava_bot", "admin_ui"):
            assert not any(v.startswith("bot_public:") for v in service.get("volumes", []))
    assert bot["build"]["context"] == "./ava_bot"
    df = (ROOT / "ava_bot/Dockerfile").read_text()
    assert "USER 1000:1000" in df and "/run/ava-chat-public" in df and "/var/lib/ava-bot" in df
    assert "/run/ava-chat-public" in (ROOT / "admin_ui/Dockerfile").read_text()


@pytest.mark.parametrize(
    "enabled,tag,fail,expected,rc",
    [
        (
            "true",
            "v8.0.0",
            "",
            ["pull ava_bot", "up -d --no-deps --no-build --pull never --force-recreate ava_bot"],
            0,
        ),
        ("true", "v8.0.0", "pull", ["pull ava_bot"], 1),
        ("true", "", "", ["build ava_bot", "up -d --no-deps --no-build --pull never --force-recreate ava_bot"], 0),
        ("false", "", "", ["stop ava_bot"], 0),
        ("typo", "", "", [], 1),
    ],
)
def test_optional_service_lifecycle(tmp_path, enabled, tag, fail, expected, rc):
    script = tmp_path / "scripts/optional-bot.sh"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "scripts/optional-bot.sh", script)
    probe = tmp_path / "compose"
    probe.write_text("""#!/bin/sh
if [ "$1" = -p ]; then shift 2; fi
if [ "$1" = config ]; then
  echo "{\\"services\\":{\\"ava_bot\\":{\\"environment\\":{\\"AVA_BOT_ENABLED\\":\\"$ENABLED\\"}}}}"
  exit
fi
echo "$*" >> "$OPS"
[ "$1" != "$FAIL" ]
""")
    probe.chmod(0o700)
    log = tmp_path / "ops"
    env = {
        **os.environ,
        "AAVA_COMPOSE_BIN": str(probe),
        "ENABLED": enabled,
        "FAIL": fail,
        "OPS": str(log),
    }
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=x",
            "-c",
            "user.email=x@example.test",
            "commit",
            "--allow-empty",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    if tag:
        subprocess.run(["git", "-C", str(tmp_path), "tag", tag], check=True)
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    assert r.returncode == rc, (r.stdout, r.stderr)
    assert (log.read_text().splitlines() if log.exists() else []) == expected


def test_both_install_paths_and_updater_separate_optional_work():
    installer = (ROOT / "install.sh").read_text()
    assert (
        "start_optional_bot" in installer.split("bootstrap_ui() {", 1)[1].split("# --- Main", 1)[0]
    )
    assert (
        "start_optional_bot"
        in installer.split("start_services() {", 1)[1].split(
            "print_asterisk_dialplan_snippet()", 1
        )[0]
    )
    updater = (ROOT / "cli/cmd/agent/update.go").read_text()
    # D133: the updater refreshes installed optional services last through one helper.
    assert "optional-bot.sh" not in updater and "optional-refresh.sh" in updater
    assert 'delete(targets, "ava_bot")' in updater
    workflow = (ROOT / ".github/workflows/release-images.yml").read_text()
    assert "ava_bot_tags" in workflow and "context: ./ava_bot" in workflow


def test_resolved_compose_sets_only_private_sidecar_values_offline(tmp_path):
    compose = (
        [shutil.which("docker-compose")]
        if shutil.which("docker-compose")
        else ["docker", "compose"]
    )
    if shutil.which(compose[0]) is None:
        pytest.skip("Docker Compose CLI unavailable")
    shutil.copyfile(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    (tmp_path / ".env").write_text(
        "AVA_CHAT_BOT_SUBNET=10.241.9.0/29\nAVA_AGENT_PEER_IP=172.31.248.3\nAVA_CHAT_BOT_PEER_IP=10.241.9.3\nAVA_CHAT_BOT_GATEWAY=10.241.9.1\nUVICORN_PORT=3017\nSYNTHETIC_CORE_ONLY=fixture\n"
    )
    env = {"PATH": os.environ["PATH"], "DOCKER_HOST": "unix:///tmp/absent-test-ava.sock"}

    def config(*args):
        r = subprocess.run(
            [*compose, *args, "config", "--format", "json"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(r.stdout)

    assert "ava_bot" not in config()["services"]
    project = "fixture-operator"
    selected = config("-p", project)
    assert selected["name"] == project
    assert selected["services"]["admin_ui"]["environment"]["COMPOSE_PROJECT_NAME"] == project
    # Run the actual config resolver but intercept stop. No daemon, running
    # containers or operator files are involved.
    script = tmp_path / "scripts/optional-bot.sh"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "scripts/optional-bot.sh", script)
    shim = tmp_path / "record-project"
    shim.write_text(
        "#!/usr/bin/env python3\nimport json, os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        f"compose = {compose!r}\n"
        "if 'config' in args:\n    os.execvp(compose[0], [*compose, *args])\n"
        "assert args[-2:] == ['stop', 'ava_bot']\n"
        "out = subprocess.check_output([*compose,*args[:-2],'config','--format','json','ava_bot'])\n"
        "print(json.loads(out)['name'])\n"
    )
    shim.chmod(0o700)
    with (tmp_path / ".env").open("a") as settings:
        settings.write(f"COMPOSE_PROJECT_NAME={project}\nAVA_BOT_ENABLED=false\n")
    stopped = subprocess.run(["bash", str(script)], env={**env, "AAVA_COMPOSE_BIN": str(shim)},
                             capture_output=True, text=True, check=True)
    assert project in stopped.stdout.splitlines()
    # Restore the enabled setting for the explicit profile assertions below.
    with (tmp_path / ".env").open("a") as settings:
        settings.write("AVA_BOT_ENABLED=true\n")
    targeted = subprocess.run(
        [*compose, "config", "--format", "json", "ava_bot"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert list(json.loads(targeted.stdout)["services"]) == ["ava_bot"]
    services = config("--profile", "ava-bot")["services"]
    assert services["ava_bot"]["networks"]["bot_bridge"]["ipv4_address"] == "10.241.9.3"
    assert services["admin_ui"]["environment"]["AVA_CHAT_BOT_PEER_IP"] == "10.241.9.3"
    assert services["ava_bot"]["environment"] == {
        "AVA_BOT_ENABLED": "true",
        "AVA_CHAT_CORE_HOST": "10.241.9.1",
        "AVA_CHAT_CORE_PORT": "3017",
        "AVA_AGENT_ENABLED": "true",
        "AVA_CHAT_BOT_PEER_IP": "10.241.9.3",
        "AVA_AGENT_LISTEN": "10.241.9.3:3010",
    }


def test_optional_release_failure_cannot_skip_mandatory_image_publication():
    workflow = (ROOT / ".github/workflows/release-images.yml").read_text()
    assert workflow.index("Build and push AVA Bot") > workflow.index("Build and push updater")


def test_rollback_excludes_optional_bot_from_core_targets():
    runner = (ROOT / "updater/run.sh").read_text()
    assert 'NF && $0 != "ava_bot" && $0 != "ava_agent" && !seen' in runner
    assert 'NF && $0 != "ava_bot" && $0 != "ava_agent" && $0 != "admin_ui"' in runner
