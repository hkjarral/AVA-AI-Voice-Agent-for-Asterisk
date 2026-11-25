import asyncio
import pytest
from services import pbx_launcher as launcher
from test_launcher import daemon


def test_member_write_has_authority_label_and_no_config_mount(daemon):
    request = {
        "op": "member_execute",
        "run_id": "a" * 32,
        "proof": {"synthetic": "private-input"},
    }
    result = asyncio.run(
        launcher.run_helper(
            request,
            paths=launcher.HostPaths(None, "/run/asterisk/asterisk.ctl"),
            ids=launcher.HostIds(991, 990),
            read_only=False,
        )
    )
    assert result == {"ok": True}
    spec = daemon.spec
    assert spec["labels"] == {launcher.WRITER_LABEL: "a" * 32}
    assert (
        spec["network_mode"] == "none"
        and spec["read_only"]
        and spec["cap_drop"] == ["ALL"]
    )
    assert (
        len(spec["mounts"]) == 1
        and spec["mounts"][0]["Target"] == "/run/asterisk/asterisk.ctl"
        and spec["mounts"][0]["ReadOnly"] is True
    )
    assert "private-input" not in str(spec) and spec["log_config"]["Type"] == "none"


@pytest.mark.parametrize(
    "payload,ro",
    [
        ({"op": "member_execute", "run_id": "a" * 32}, True),
        ({"op": "member_execute"}, False),
        ({"op": "member_inspect"}, False),
        ({"op": "member_observe"}, False),
    ],
)
def test_wrong_authority_or_missing_writer_identity_cannot_create_helper(
    daemon, payload, ro
):
    result = asyncio.run(
        launcher.run_helper(
            payload,
            paths=launcher.HostPaths(None, "/run/asterisk/asterisk.ctl"),
            ids=launcher.HostIds(991, 990),
            read_only=ro,
        )
    )
    assert result == {"ok": False, "error": "invalid_request"}
    assert daemon.spec is None
