"""Invented fixtures only; never a PBX or host control socket."""

import hashlib
import socket
from pathlib import Path
import pytest
from pbx_helper import curated, ctl, ops

ENDPOINTS = """ Endpoint:  <Endpoint/CID.....................................>  <State.....>  <Channels.>
==========================================================================================
 Endpoint:  desk-01/desk-01                                      Not in use   0 of inf
    I/OAuth:  synthetic-auth/synthetic-user
        Aor:  desk-01                                             1
      Contact:  desk-01/sip:synthetic@192.0.2.20:5060 deadbeef00 Avail 7.100
"""
MODULE = """Module                         Description                              Use Count  Status      Support Level
res_pjsip.so                   Basic SIP resource                       2          Running              core
1 modules loaded
"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "conf"
    root.mkdir()
    (root / "extensions.conf").write_text("[synthetic]\n")
    (root / "pjsip.conf").write_text("[global]\ntype=global\n")
    import tempfile

    short = tempfile.TemporaryDirectory(prefix="avacur-", dir="/tmp")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = Path(short.name) / "ctl"
    sock.bind(str(path))
    monkeypatch.setattr(ctl, "SOCKET_PATH", str(path))
    monkeypatch.setattr(curated, "CONFIG_DIR", root)
    commands = []

    def rx(command, arg=None):
        commands.append((command, arg))
        if command is ctl.Command.VERSION:
            return "Asterisk 20.20.1"
        if command is ctl.Command.SETTINGS:
            return "* Directories\n  Configuration directory: /etc/asterisk\n"
        if command is ctl.Command.CHANNELS:
            return "0 active channels\n0 active calls\n0 calls processed\n"
        if command is ctl.Command.ENDPOINTS:
            return ENDPOINTS
        if command is ctl.Command.PJSIP_MODULE:
            return MODULE
        if command in (
            ctl.Command.DIALPLAN_RELOAD,
            ctl.Command.PJSIP_RELOAD,
            ctl.Command.ENDPOINT_QUALIFY,
        ):
            return "invented unverified response\n"
        pytest.fail("unlisted command")

    yield root, commands, rx
    sock.close()
    short.cleanup()


@pytest.mark.parametrize(
    "operation", ["dialplan_reload", "pjsip_reload", "endpoint_qualify"]
)
def test_inspection_never_writes_and_execute_keeps_result_unverified(site, operation):
    root, commands, rx = site
    endpoint = "desk-01" if operation == "endpoint_qualify" else None
    before = curated.inspect(operation, endpoint, rx)
    assert before["schema_version"] == 1 and before["idle"] is True
    assert not any(
        c
        in (
            ctl.Command.DIALPLAN_RELOAD,
            ctl.Command.PJSIP_RELOAD,
            ctl.Command.ENDPOINT_QUALIFY,
        )
        for c, _ in commands
    )
    result = curated.execute(operation, endpoint, before, rx)
    assert (
        result["dispatch"] == "sent"
        and result["acceptance"] == "unknown"
        and result["postcondition"] == "unknown"
    )
    assert (
        len(
            [
                c
                for c, _ in commands
                if c
                in (
                    ctl.Command.DIALPLAN_RELOAD,
                    ctl.Command.PJSIP_RELOAD,
                    ctl.Command.ENDPOINT_QUALIFY,
                )
            ]
        )
        == 1
    )
    if operation == "endpoint_qualify":
        assert result["current"]["endpoint_available"] is True
    if operation == "pjsip_reload":
        assert result["current"]["module_running"] is True


def test_pending_host_edit_or_replaced_socket_refuses_before_dispatch(site):
    root, commands, rx = site
    before = curated.inspect("dialplan_reload", None, rx)
    (root / "extensions.conf").write_text("[new-pending-edit]\n")
    result = curated.execute("dialplan_reload", None, before, rx)
    assert result["dispatch"] == "refused" and result["reason"] == "changed"
    assert not any(c is ctl.Command.DIALPLAN_RELOAD for c, _ in commands)


def test_busy_unknown_and_inconsistent_counts_cannot_reload(site):
    _, commands, rx = site
    before = curated.inspect("dialplan_reload", None, rx)
    for text in (
        "1 active channel\n1 active call\n0 calls processed\n",
        "0 active channels\n1 active call\n0 calls processed\n",
        "invented",
    ):

        def busy(command, arg=None):
            return text if command is ctl.Command.CHANNELS else rx(command, arg)

        result = curated.execute("dialplan_reload", None, before, busy)
        assert result["dispatch"] == "refused"
    assert not any(c is ctl.Command.DIALPLAN_RELOAD for c, _ in commands)


@pytest.mark.parametrize("bad", ["#exec /bin/sh\n", "#include /outside/private.conf\n"])
def test_unbound_executable_or_external_configuration_blocks_reload(site, bad):
    root, _, rx = site
    (root / "extensions.conf").write_text(bad)
    with pytest.raises(ValueError):
        curated.inspect("dialplan_reload", None, rx)


def test_symlinks_and_fifo_are_not_followed_or_opened(site, tmp_path):
    root, _, rx = site
    (root / "linked.conf").symlink_to(tmp_path / "external")
    with pytest.raises(ValueError):
        curated.inspect("pjsip_reload", None, rx)
    (root / "linked.conf").unlink()
    import os

    os.mkfifo(root / "fifo.conf")
    with pytest.raises(ValueError):
        curated.inspect("dialplan_reload", None, rx)


@pytest.mark.parametrize(
    "endpoint",
    ["desk-01;core stop now", "desk-01\n", "../secret", "x " * 50, "desk-01\x00"],
)
def test_endpoint_and_operation_grammar_rejects_before_any_socket(endpoint):
    with pytest.raises(ValueError):
        curated.inspect("endpoint_qualify", endpoint, lambda *_: pytest.fail("read"))
    with pytest.raises(ValueError):
        curated.inspect("arbitrary command", None, lambda *_: pytest.fail("read"))


def test_raw_cli_output_never_becomes_typed_observation_or_authority(site):
    _, commands, rx = site
    before = curated.inspect("endpoint_qualify", "desk-01", rx)
    assert all(
        secret not in repr(before)
        for secret in ("synthetic-auth", "synthetic-user", "192.0.2.20")
    )
    assert before["target_proof"] and before["endpoint_available"] is True
    with pytest.raises(ValueError):
        curated.inspect("endpoint_qualify", "other", rx)
    assert not any(c is ctl.Command.ENDPOINT_QUALIFY for c, _ in commands)


def test_unknown_version_realtime_sources_and_changed_target_are_refused(site):
    root, commands, rx = site

    def newer(command, arg=None):
        return "Asterisk 22.0.0" if command is ctl.Command.VERSION else rx(command, arg)

    with pytest.raises(ValueError):
        curated.inspect("endpoint_qualify", "desk-01", newer)
    (root / "extconfig.conf").write_text("[settings]\nps_endpoints => odbc,synthetic\n")
    with pytest.raises(ValueError):
        curated.inspect("pjsip_reload", None, rx)
    before = curated.inspect("endpoint_qualify", "desk-01", rx)

    def replacement(command, arg=None):
        return (
            ENDPOINTS.replace("192.0.2.20", "192.0.2.21")
            if command is ctl.Command.ENDPOINTS
            else rx(command, arg)
        )

    assert (
        curated.execute("endpoint_qualify", "desk-01", before, replacement)["dispatch"]
        == "refused"
    )
    assert not any(c is ctl.Command.ENDPOINT_QUALIFY for c, _ in commands)


def test_mutation_timeout_and_old_positive_observation_never_claim_result(site):
    _, commands, rx = site
    before = curated.inspect("endpoint_qualify", "desk-01", rx)

    def timeout(command, arg=None):
        if command is ctl.Command.ENDPOINT_QUALIFY:
            raise TimeoutError()
        return rx(command, arg)

    result = curated.execute("endpoint_qualify", "desk-01", before, timeout)
    assert (
        result["dispatch"] == "uncertain"
        and result["acceptance"] == "unknown"
        and result["postcondition"] == "unknown"
    )
    assert result["current"] is None


@pytest.mark.parametrize("op", ["curated_execute", "endpoint_execute"])
def test_helper_protocol_refuses_extra_cli_keys_and_bad_authority_shape(op):
    req = {
        "op": op,
        "kind": "endpoint_qualify" if op.startswith("endpoint") else "dialplan_reload",
        "endpoint": "desk-01" if op.startswith("endpoint") else None,
        "expected": {},
        "run_id": "a" * 32,
        "command": "core restart now",
    }
    with pytest.raises(ops.OperationError):
        ops._validate(req)


def test_sorcery_equals_mapping_cannot_hide_unbound_database_edits(site):
    root, _, rx = site
    (root / "sorcery.conf").write_text("[res_pjsip]\nendpoint=realtime,ps_endpoints\n")
    with pytest.raises(ValueError):
        curated.inspect("pjsip_reload", None, rx)


@pytest.mark.parametrize("source_file", ["extconfig.conf", "sorcery.conf"])
def test_indirect_configuration_mapping_cannot_bind_a_reload(site, source_file):
    root, _, rx = site
    (root / source_file).write_text('[settings]\n#include "sources-private.conf"\n')
    (root / "sources-private.conf").write_text("endpoint=realtime,ps_endpoints\n")
    with pytest.raises(ValueError):
        curated.inspect("pjsip_reload", None, rx)


@pytest.mark.parametrize('kind,endpoint', [('dialplan_reload',None),('pjsip_reload',None),('endpoint_qualify','desk-01')])
def test_matching_major_point_release_requires_same_shape_and_reports_safe_version(site, kind, endpoint):
    _, _, rx = site
    def point(command,arg=None):
        return 'Asterisk 20.21.0' if command is ctl.Command.VERSION else rx(command,arg)
    assert curated.inspect(kind,endpoint,point)['schema_version'] == 1
    def unknown(command,arg=None):
        if command is ctl.Command.CHANNELS:return 'Invented unfamiliar totals'
        return point(command,arg)
    with pytest.raises(ValueError) as refused:
        curated.inspect(kind,endpoint,unknown)
    assert refused.value.observed_version == '20.21.0'
