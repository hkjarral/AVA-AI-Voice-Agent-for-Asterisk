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


def test_agent_service_is_vendored_in_one_optional_package():
    services = _compose()["services"]
    assert "ava_agent" not in services
    agent = services["ava_bot"]
    assert agent["profiles"] == ["ava-bot"]
    assert agent["build"] == {"context": "./ava_bot", "dockerfile": "Dockerfile"}
    assert agent["environment"]["AVA_AGENT_LISTEN"] == "${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}:3010"
    assert agent["environment"]["AVA_CHAT_BOT_PEER_IP"] == "${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}"
    assert agent["stop_grace_period"] == "60s" and agent["mem_limit"] == "768m"
    assert agent["tmpfs"] == ["/tmp:size=64m"]
    assert "agent_public:/run/ava-agent-public:rw" in agent["volumes"]
    assert "agent_trust:/run/ava-agent-trust:ro" in agent["volumes"]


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
        if name != "ava_bot":
            assert not any(v.startswith("agent_private:") for v in mounts)
        if name not in ("ava_bot", "admin_ui"):
            assert not any(v.startswith(("agent_public:", "agent_trust:")) for v in mounts)
    # The vendored harness shares the package address and private state mount.
    assert services["ava_bot"]["networks"]["bot_bridge"]["ipv4_address"] == "${AVA_CHAT_BOT_PEER_IP:-172.31.248.2}"
    df = (ROOT / "ava_bot/Dockerfile").read_text()
    assert "USER 1000:1000" in df and "-m 0700 /var/lib/ava-bot/harness" in df and "-m 0755 /run/ava-agent-public" in df
    admin_df = (ROOT / "admin_ui/Dockerfile").read_text()
    assert "/run/ava-agent-public" in admin_df and "/run/ava-agent-trust" in admin_df


def test_whatsapp_overlay_still_merges_with_the_agent():
    base, overlay = _compose(), _compose("docker-compose.whatsapp.yml")
    assert not set(base["services"]) & set(overlay["services"])
    assert not set(base["volumes"]) & set(overlay["volumes"])
    assert not set(base["networks"]) & set(overlay["networks"])
    assert "whatsapp_client" in base["services"]["ava_bot"]["networks"]
    assert "ava_agent" not in base["services"]


def test_agent_address_is_free_on_the_bridge():
    services = _compose()["services"]
    addresses = [
        (s.get("networks") or {}).get("bot_bridge", {}).get("ipv4_address")
        for s in services.values() if isinstance(s.get("networks"), dict)
    ]
    addresses = [a for a in addresses if a]
    assert len(addresses) == len(set(addresses)) == 1


def test_legacy_agent_entry_delegates_to_package_opt_in(tmp_path):
    scripts=tmp_path/'scripts';scripts.mkdir()
    shutil.copyfile(ROOT/'scripts/optional-agent.sh',scripts/'optional-agent.sh')
    (scripts/'optional-bot.sh').write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
    result=subprocess.run(['bash',str(scripts/'optional-agent.sh'),'--force'],text=True,capture_output=True,check=True)
    assert result.stdout.strip()=='--enable-harness --force'


# --- updater: never install; refresh installed optional services last (D133) ---------

RULE = ("An upgrade never installs optional services. Installed ones (AVA Bot, AVA agent) are rebuilt last, "
        "after AVA is healthy; if that fails, AVA keeps working and the AVA Bot page offers Retry.")


def test_updater_refreshes_only_installed_optional_services_last():
    updater = (ROOT / "cli/cmd/agent/update.go").read_text()
    assert "optional-bot.sh" not in updater and "optional-agent.sh" not in updater
    assert 'delete(targets, "ava_bot")' in updater and 'delete(targets, "ava_agent")' in updater
    # After the post-update check passes, never on a build retry or --rebuild none.
    check = updater.index("runPostUpdateCheckWithRetry(60*time.Second")
    refresh = updater.index("refreshInstalledOptionalServices(ctx.repoRoot)", check)
    assert "err == nil && failCount == 0 && refreshOptional" in updater[check:refresh + 60]
    assert "refreshOptional := retry == nil" in updater
    runner = (ROOT / "updater/run.sh").read_text()
    assert runner.count('$0 != "ava_bot" && $0 != "ava_agent"') == 3
    tail = runner[runner.index("run_rollback() {"):]
    assert tail.index("bash scripts/optional-refresh.sh") < tail.index('write_job_state "success"')
    assert "optional-refresh.sh) >>\"${JOB_LOG_PATH}\" 2>&1 || true" in runner
    for text in (updater, runner):
        assert RULE in text
    # Admin now presents the consolidated service; CLI/runbook copy is a separate docs slice.
    admin_rule = RULE.replace("Installed ones (AVA Bot, AVA agent) are rebuilt", "Installed AVA Bot is rebuilt")
    for text in ((ROOT / "admin_ui/backend/api/system.py").read_text().replace('"\n                          "', ""),
                 (ROOT / "admin_ui/frontend/src/pages/System/UpdatesPage.tsx").read_text()):
        assert admin_rule in text


REFRESH_COMPOSE = r"""#!/bin/sh
echo "$*" >> "$OPS"
case "$1" in
  ps) case " $INSTALLED " in *" $4 "*) echo cid;; esac; exit 0;;
  exec) cat > "$OPS.$8"; exit 0;;
esac
"""


def _run_refresh(tmp_path, installed, fail=""):
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "scripts/optional-refresh.sh", scripts / "optional-refresh.sh")
    (scripts/'optional_install.py').write_text('import os;print("true" if os.environ.get("INSTALLED") else "false")\n')
    for name in ("optional-bot.sh", "optional-agent.sh"):
        code = 1 if name == fail else 0
        (scripts / name).write_text(f'#!/bin/sh\necho "{name} ran" >> "$OPS"\necho "output of {name}"\nexit {code}\n')
    (tmp_path / "compose").write_text(REFRESH_COMPOSE)
    (tmp_path / "compose").chmod(0o700)
    log = tmp_path / "ops"
    env = {**os.environ, "AAVA_COMPOSE_BIN": str(tmp_path / "compose"), "OPS": str(log), "INSTALLED": installed}
    r = subprocess.run(["bash", str(scripts / "optional-refresh.sh")], env=env, capture_output=True, text=True)
    return r, log.read_text().splitlines() if log.exists() else []


def test_refresh_never_installs_a_missing_service(tmp_path):
    result,ops=_run_refresh(tmp_path,installed='')
    assert result.returncode==0
    assert 'optional-bot.sh ran' not in ops
    assert 'an update never installs it' in result.stdout


def test_refresh_uses_one_package_script_for_both_legacy_services(tmp_path):
    result,ops=_run_refresh(tmp_path,installed='ava_bot ava_agent',fail='optional-bot.sh')
    assert result.returncode==0
    assert ops.count('optional-bot.sh ran')==1 and 'optional-agent.sh ran' not in ops
    assert 'exec -T --user 1000:1000 admin_ui python3 -m services.optional_install_record bot 1' in ops
    assert 'AVA Bot was not refreshed; Core keeps working.' in result.stdout
