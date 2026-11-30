"""The optional agent container: Compose contract, install script and updater exclusion."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _compose(name="docker-compose.yml"):
    return yaml.safe_load((ROOT / name).read_bytes())


def test_agent_service_matches_the_contract():
    compose = _compose()
    services = compose["services"]
    agent = services["ava_agent"]
    assert agent["profiles"] == ["ava-agent"]
    assert agent["image"] == "ghcr.io/hkjarral/asterisk-ai-voice-agent-ava-agent:${AVA_AGENT_IMAGE_TAG:-source}"
    assert agent["build"] == {"context": "./ava_agent", "dockerfile": "Dockerfile"}
    assert agent["read_only"] is True and agent["user"] == "1000:1000"
    assert agent["cap_drop"] == ["ALL"] and "no-new-privileges:true" in agent["security_opt"]
    assert agent["tmpfs"] == ["/tmp:size=64m"]
    for key in ("privileged", "ports", "env_file", "network_mode", "pid", "devices"):
        assert key not in agent
    assert agent["volumes"] == [
        "agent_private:/var/lib/ava-agent:rw",
        "agent_public:/run/ava-agent-public:rw",
        "agent_trust:/run/ava-agent-trust:ro",
    ]
    assert agent["environment"] == {
        "AVA_AGENT_ENABLED": "${AVA_AGENT_ENABLED:-true}",
        "AVA_CHAT_CORE_HOST": "${AVA_CHAT_BOT_GATEWAY:-172.31.248.1}",
        "AVA_CHAT_CORE_PORT": "${UVICORN_PORT:-3003}",
        "AVA_AGENT_LISTEN": "${AVA_AGENT_PEER_IP:-172.31.248.3}:3010",
    }
    assert agent["networks"] == {"bot_bridge": {"ipv4_address": "${AVA_AGENT_PEER_IP:-172.31.248.3}"}}
    assert agent["mem_limit"] == "512m" and agent["restart"] == "unless-stopped"
    assert "depends_on" not in agent


def test_admin_mounts_and_volume_ownership():
    compose = _compose()
    services = compose["services"]
    admin = services["admin_ui"]["volumes"]
    assert "agent_public:/run/ava-agent-public:ro" in admin
    assert "agent_trust:/run/ava-agent-trust:rw" in admin
    assert "AVA_AGENT_PEER_IP=${AVA_AGENT_PEER_IP:-172.31.248.3}" in services["admin_ui"]["environment"]
    for name in ("agent_private", "agent_public", "agent_trust"):
        assert name in compose["volumes"]
    for name, service in services.items():
        mounts = service.get("volumes", [])
        if name != "ava_agent":
            assert not any(v.startswith("agent_private:") for v in mounts)
        if name not in ("ava_agent", "admin_ui"):
            assert not any(v.startswith(("agent_public:", "agent_trust:")) for v in mounts)
    # The bot keeps its own address and volumes; the agent never touches them.
    assert services["ava_bot"]["networks"]["bot_bridge"]["ipv4_address"] == "${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}"
    assert not any(v.startswith("bot_") for v in services["ava_agent"]["volumes"])
    df = (ROOT / "ava_agent/Dockerfile").read_text()
    assert "USER 1000:1000" in df and "-m 0700 /var/lib/ava-agent" in df and "-m 0755 /run/ava-agent-public" in df
    admin_df = (ROOT / "admin_ui/Dockerfile").read_text()
    assert "/run/ava-agent-public" in admin_df and "/run/ava-agent-trust" in admin_df


def test_whatsapp_overlay_still_merges_with_the_agent():
    base, overlay = _compose(), _compose("docker-compose.whatsapp.yml")
    assert not set(base["services"]) & set(overlay["services"])
    assert not set(base["volumes"]) & set(overlay["volumes"])
    assert not set(base["networks"]) & set(overlay["networks"])
    assert "whatsapp_client" in base["services"]["ava_bot"]["networks"]
    assert "whatsapp_client" not in base["services"]["ava_agent"]["networks"]


def test_agent_address_is_free_on_the_bridge():
    services = _compose()["services"]
    addresses = [
        (s.get("networks") or {}).get("bot_bridge", {}).get("ipv4_address")
        for s in services.values() if isinstance(s.get("networks"), dict)
    ]
    addresses = [a for a in addresses if a]
    assert len(addresses) == len(set(addresses)) == 2


# --- scripts/optional-agent.sh --------------------------------------------------------

FAKE_COMPOSE = r"""#!/bin/sh
if [ "$1" = -p ]; then shift 2; fi
if [ "$1" = config ]; then
  echo "{\"services\":{\"ava_agent\":{\"image\":\"ghcr.io/x/ava-agent:$TAGVAL\",\"environment\":{\"AVA_AGENT_ENABLED\":\"$ENABLED\"}}}}"
  exit
fi
echo "compose $*" >> "$OPS"
if [ "$1" = exec ]; then
  # The readiness probe inside admin_ui: first call reads the generation, later calls wait.
  if [ "$7" = --generation ]; then echo 4; exit 0; fi
  n=$(cat "$OPS.probes" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$OPS.probes"
  [ "$n" -ge "${READY_AFTER:-1}" ] && [ "$READY_AFTER" != never ] && exit 0
  exit 3
fi
[ "$1" != "$FAIL" ]
"""

FAKE_DOCKER = r"""#!/bin/sh
echo "docker $*" >> "$OPS"
if [ "$1" = image ] && [ "$2" = inspect ]; then
  [ -n "$PREVIOUS" ] && { echo "$PREVIOUS"; exit 0; }
  exit 1
fi
exit 0
"""


def _run_agent_script(tmp_path, *, enabled="true", tag="", fail="", previous="", ready_after="1"):
    script = tmp_path / "scripts/optional-agent.sh"
    script.parent.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "scripts/optional-agent.sh", script)
    for name, body in (("compose", FAKE_COMPOSE), ("docker", FAKE_DOCKER)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o700)
    log = tmp_path / "ops"
    env = {
        **os.environ,
        "AAVA_COMPOSE_BIN": str(tmp_path / "compose"),
        "AAVA_DOCKER_BIN": str(tmp_path / "docker"),
        "AAVA_AGENT_READY_TIMEOUT": "3",
        "AAVA_AGENT_READY_INTERVAL": "0",
        "ENABLED": enabled, "FAIL": fail, "OPS": str(log), "PREVIOUS": previous,
        "READY_AFTER": ready_after, "TAGVAL": tag or "source",
    }
    if not (tmp_path / ".git").exists():
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=x", "-c", "user.email=x@example.test",
                        "commit", "--allow-empty", "-qm", "fixture"], check=True)
        if tag:
            subprocess.run(["git", "-C", str(tmp_path), "tag", tag], check=True)
    r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
    ops = log.read_text().splitlines() if log.exists() else []
    return r, ops


VOLUME_INIT = ("compose run --rm --no-deps --user 0:0 --cap-add CHOWN --cap-add FOWNER --entrypoint sh ava_agent -c "
               "chmod 0700 /var/lib/ava-agent && chmod 0755 /run/ava-agent-public "
               "&& chown 1000:1000 /var/lib/ava-agent /run/ava-agent-public "
               "&& test -r /run/ava-agent-trust -a -x /run/ava-agent-trust")
PROBE = "compose exec -T admin_ui python3 -m services.agent_readiness"


def test_agent_install_builds_initialises_starts_and_waits(tmp_path):
    r, ops = _run_agent_script(tmp_path, previous="sha256:" + "a" * 64)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert ops == [
        "docker image inspect --format {{.Id}} ghcr.io/x/ava-agent:source",
        "compose build ava_agent",
        "compose stop ava_agent",
        VOLUME_INIT,
        f"{PROBE} --generation",
        "compose up -d --no-deps --no-build --pull never ava_agent",
        f"{PROBE} --after 4",
    ]
    assert "AVA agent started." in r.stdout.splitlines()
    assert not any("ava_bot" in op for op in ops)


def test_release_checkout_pulls_the_exact_tag(tmp_path):
    r, ops = _run_agent_script(tmp_path, tag="v8.0.0")
    assert r.returncode == 0, r.stderr
    assert "compose pull ava_agent" in ops and "compose build ava_agent" not in ops


def test_not_ready_in_time_stops_and_restores_the_previous_image(tmp_path):
    previous = "sha256:" + "b" * 64
    r, ops = _run_agent_script(tmp_path, previous=previous, ready_after="never")
    assert r.returncode == 1
    assert "AVA agent did not report ready within 3 seconds." in r.stderr
    assert ops[-2:] == ["compose stop ava_agent", f"docker tag {previous} ghcr.io/x/ava-agent:source"]
    assert not any("ava_bot" in op for op in ops)


def test_failed_start_without_a_previous_image_only_stops(tmp_path):
    r, ops = _run_agent_script(tmp_path, fail="up")
    assert r.returncode == 1
    assert ops[-1] == "compose stop ava_agent"
    assert not any(op.startswith("docker tag") for op in ops)


def test_failed_build_keeps_the_previous_image(tmp_path):
    previous = "sha256:" + "c" * 64
    r, ops = _run_agent_script(tmp_path, previous=previous, fail="build")
    assert r.returncode == 1
    assert "compose up -d --no-deps --no-build --pull never ava_agent" not in ops
    assert ops[-1] == f"docker tag {previous} ghcr.io/x/ava-agent:source"


@pytest.mark.parametrize("enabled,expected,rc", [("false", ["compose stop ava_agent"], 0), ("typo", [], 1)])
def test_disabled_and_invalid_settings(tmp_path, enabled, expected, rc):
    r, ops = _run_agent_script(tmp_path, enabled=enabled)
    assert r.returncode == rc
    assert ops == expected
    if rc == 0:
        assert "AVA agent disabled." in r.stdout.splitlines()


# --- updater: optional profiles are never installed or rebuilt by an upgrade ---------

def test_updater_never_installs_or_rebuilds_optional_services():
    updater = (ROOT / "cli/cmd/agent/update.go").read_text()
    assert "optional-bot.sh" not in updater and "optional-agent.sh" not in updater
    assert 'delete(targets, "ava_bot")' in updater and 'delete(targets, "ava_agent")' in updater
    runner = (ROOT / "updater/run.sh").read_text()
    assert runner.count('$0 != "ava_bot" && $0 != "ava_agent"') == 3
    rule = "Optional services are not installed or rebuilt by an upgrade; rebuild them from the AVA Bot page."
    assert rule in updater and rule in runner
    assert rule in (ROOT / "admin_ui/frontend/src/pages/System/UpdatesPage.tsx").read_text()
