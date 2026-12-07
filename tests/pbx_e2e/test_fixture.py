"""Offline package checks and opt-in slow checks on a dedicated local daemon."""

from pathlib import Path
import sys

import pytest
import yaml

BACKEND_ROOT = Path(__file__).resolve().parents[2] / "admin_ui" / "backend"
sys.path.insert(0, str(BACKEND_ROOT))

HERE = Path(__file__).parent


def test_fixture_shape_and_isolation():
    compose = yaml.safe_load((HERE / "compose.yaml").read_text())
    pbx = compose["services"]["pbx"]
    assert pbx["network_mode"] == "none" and "ports" not in pbx
    assert pbx["user"] == "999:996" and pbx["cap_drop"] == ["ALL"]
    assert {item.split(":")[0] for item in pbx["volumes"]} == {"conf", "run"}
    assert "#include extensions_custom.conf" in (HERE / "conf/extensions.conf").read_text()
    assert "#include ari_additional_custom.conf" in (HERE / "conf/ari.conf").read_text()
    assert "#include ari_general_custom.conf" in (HERE / "conf/ari.conf").read_text()
    assert "#include http_custom.conf" in (HERE / "conf/http.conf").read_text()
    for name in (
        "extensions_custom",
        "ari_additional_custom",
        "ari_general_custom",
        "http_custom",
        "manager_custom",
    ):
        assert (HERE / "conf" / (name + ".conf")).is_file()


@pytest.mark.slow
@pytest.mark.parametrize("includes", ["yes", "no"])
def test_real_asterisk_shape(includes):
    from runner import fixture

    with fixture(includes) as command:
        assert "Asterisk 20.20.1" in command("asterisk", "-rx", "core show version")
        assert "/etc/asterisk" in command("asterisk", "-rx", "core show settings")
        assert (
            "999:996:664"
            == command("stat", "-c", "%u:%g:%a", "/etc/asterisk/extensions_custom.conf").strip()
        )
        assert (
            "999:996:755" == command("stat", "-c", "%u:%g:%a", "/var/run/asterisk/asterisk.ctl").strip()
        )
        assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
        line = "#include extensions_custom.conf"
        assert (line in command("cat", "/etc/asterisk/extensions.conf")) == (includes == "yes")
        assert "fixture-control" in command("asterisk", "-rx", "ari show users")


@pytest.mark.slow
@pytest.mark.parametrize("echo", [True, False])
def test_local_route_and_echo_on_both_engine_transports(echo):
    from runner import fixture

    with fixture("yes") as command:
        assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
        # Only a fresh test volume contains this local-only seed. It exercises no managed writers.
        from services.dialplan import agent_dialplan
        from services.pbx_plan import _SELFTEST

        content = agent_dialplan("desk", "ava-fixture", context="from-ai-agent-desk") + "\n" + _SELFTEST
        if not echo:
            content = content.replace("same => n,Echo()", "same => n,Wait(10)")
        command(
            "sh", "-c", 'printf "%s" "$1" >> /etc/asterisk/extensions_custom.conf', "fixture", content
        )
        command("asterisk", "-rx", "dialplan reload")
        result = command.probe()
        status = "pass" if echo else "fail"
        assert result == {"audiosocket": ["pass", status], "externalmedia": ["pass", status]}
        assert "0 active channels" in command("asterisk", "-rx", "core show channels count")


@pytest.mark.slow
@pytest.mark.parametrize("transport", ["externalmedia", "audiosocket"])
def test_abrupt_engine_loss_leaves_no_diagnostic_channel_past_absolute_timeout(transport):
    import time
    from runner import fixture
    from services.dialplan import agent_dialplan
    from services.pbx_plan import _SELFTEST

    with fixture("yes") as command:
        dialplan = agent_dialplan("desk", "ava-fixture", context="from-ai-agent-desk") + "\n" + _SELFTEST
        command("sh", "-c", 'printf "%s" "$1" >> /etc/asterisk/extensions_custom.conf', "fixture", dialplan)
        command("asterisk", "-rx", "dialplan reload")
        assert command.probe(crash=transport) == {"route_and_media_entered": True}
        deadline = time.monotonic() + 32
        while "0 active channels" not in command("asterisk", "-rx", "core show channels count"):
            if time.monotonic() >= deadline:
                channels = command("asterisk", "-rx", "core show channels concise").splitlines()
                technologies = sorted(line.split("/", 1)[0] for line in channels if "/" in line)
                pytest.fail("Diagnostic channel survived the absolute timeout: " + ", ".join(technologies))
            time.sleep(.5)
