"""Offline PBX readiness checks; the launcher and saved-credential probe are simulated."""

import asyncio
import copy
import os
from unittest.mock import AsyncMock

import pytest

from services import pbx_detect as detect
import test_ops

local_control_peer = test_ops.site

SOCKET = "/run/fixture/asterisk.ctl"
DIRECTORY = "/srv/fixture/pbx-conf"
HASH = "e" * 64


def target(name, first, last):
    return {
        "target": name,
        "path": last,
        "include_chain": [first, last],
        "block_state": "absent",
        "body_sha256": None,
        "sha256": HASH,
        "writable": False,
        "mode_allows_write": True,
        "uid": 859,
        "gid": 816,
        "mode": 0o640,
    }


@pytest.fixture
def site(monkeypatch):
    from api import system

    monkeypatch.setattr(
        system,
        "_ari_env_settings",
        lambda: {"host": "127.0.0.1", "port": 8088, "scheme": "http"},
    )
    reply = {
        "probe_socket": {"socket_uid": 859, "socket_gid": 816, "socket_mode": 0o660},
        "socket_settings": {"version": "20.20.1", "config_dir": DIRECTORY},
        "detect": {
            "config_dir": DIRECTORY,
            "flavour": "freepbx",
            "version": "20.20.1",
            "channels": 0,
            "http": {"enabled": True, "ari_enabled": True},
            "ari_users": ["fixture-other"],
            "targets": [
                target("dialplan", "extensions.conf", "extensions_custom.conf"),
                target("ari", "ari.conf", "ari_additional_custom.conf"),
            ],
            "directory_uid": 859,
            "directory_gid": 816,
            "directory_mode": 0o750,
            "errors": {},
        },
    }
    calls = []

    async def helper(op, *, config, socket, uid, gid):
        calls.append((op, config, socket, uid, gid))
        data = copy.deepcopy(reply[op])
        return data if "ok" in data else {"ok": True, "result": data}

    monkeypatch.setattr(detect, "_helper", helper)
    monkeypatch.setattr(detect, "_local_ari_host", lambda: True)
    monkeypatch.setattr(
        detect.engine_probe, "probe_saved_ari", AsyncMock(return_value="absent")
    )
    return reply, calls


@pytest.mark.asyncio
async def test_socket_then_its_owner_then_only_asterisk_reported_directory(site):
    reply, calls = site
    report = await detect.detect(detect.Paths(socket=SOCKET))
    assert (
        report.mode == "automatic"
        and report.version == "20.20.1"
        and report.flavour == "freepbx"
    )
    assert all(t.expected_writable for t in report.targets)
    assert report.config_dir == DIRECTORY and report.socket_mode == 0o660
    assert report.targets[0].uid == 859 and report.targets[0].mode == 0o640
    assert set(report.missing) == {"ari", "dialplan"} and not report.already_connected
    assert calls == [
        ("probe_socket", None, SOCKET, 65534, 65534),
        ("socket_settings", None, SOCKET, 859, 816),
        ("detect", DIRECTORY, SOCKET, 859, 816),
    ]
    assert "fixture-other" not in report.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,connected,expected",
    [("connected", True, "guided_remote"), ("absent", False, "guided_remote")],
)
async def test_remote_host_never_runs_a_local_helper(
    site, monkeypatch, status, connected, expected
):
    monkeypatch.setattr(detect, "_local_ari_host", lambda: False)
    monkeypatch.setattr(
        detect.engine_probe, "probe_saved_ari", AsyncMock(return_value=status)
    )
    report = await detect.detect()
    assert (
        report.mode == expected
        and report.already_connected == connected
        and not site[1]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "op,mutation,reason",
    [
        (
            "probe_socket",
            {"ok": False, "error": "host_path_missing"},
            "socket_unavailable",
        ),
        ("probe_socket", {"socket_gid": 0}, "unsafe_socket_identity"),
        ("probe_socket", {"socket_uid": 0}, "unsafe_socket_identity"),
        ("probe_socket", {"socket_uid": True}, "unsafe_socket_identity"),
        (
            "socket_settings",
            {"ok": False, "error": "unrecognised_asterisk_output"},
            "socket_unverified",
        ),
        ("socket_settings", {"config_dir": "/"}, "config_directory_unverified"),
        (
            "socket_settings",
            {"config_dir": "/fixture/../private"},
            "config_directory_unverified",
        ),
        (
            "detect",
            {"ok": False, "error": "host_path_missing"},
            "config_directory_unavailable",
        ),
        ("detect", {"flavour": "unknown"}, "freepbx_unverified"),
        ("detect", {"version": "21.0.1"}, "socket_identity_changed"),
        ("detect", {"config_dir": "/etc/other-fixture"}, "socket_identity_changed"),
        ("detect", {"http": None}, "http_settings_unverified"),
        ("detect", {"http": {"enabled": False, "ari_enabled": False}}, "http_disabled"),
        ("detect", {"http": {"enabled": True, "ari_enabled": False}}, "ari_disabled"),
    ],
)
async def test_unverified_or_disabled_prerequisites_return_guidance(
    site, op, mutation, reason
):
    site[0][op].update(mutation)
    report = await detect.detect()
    assert report.mode == "guided_same_host" and report.reason == reason
    if reason == "http_disabled":
        assert "mini-HTTP" in report.guidance
    if reason == "ari_disabled":
        assert "Asterisk REST Interface" in report.guidance


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation,reason",
    [
        ({"include_chain": []}, "target_unverified"),
        ({"path": "../private.conf"}, "target_unverified"),
        ({"block_state": "unknown", "path": None}, "target_unverified"),
        ({"block_state": "damaged"}, "block_damaged"),
        ({"mode_allows_write": False}, "target_not_writable"),
        ({"mode_allows_write": 1}, "target_unverified"),
    ],
)
async def test_target_requires_verified_chain_block_and_owner_permission(
    site, mutation, reason
):
    site[0]["detect"]["targets"][0].update(mutation)
    report = await detect.detect()
    assert report.mode == "guided_same_host" and report.reason == reason
    assert "../private.conf" not in report.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,reason",
    [
        ("connected", "ready"),
        ("unavailable", "saved_login_unverified"),
        ("rejected", "ready"),
    ],
)
async def test_only_proven_saved_login_preserves_working_ari(
    site, monkeypatch, status, reason
):
    monkeypatch.setattr(
        detect.engine_probe, "probe_saved_ari", AsyncMock(return_value=status)
    )
    report = await detect.detect()
    assert (
        report.already_connected == (status == "connected") and report.reason == reason
    )
    assert report.connection_status == status
    if status == "connected":
        assert report.missing == ["dialplan"]
    if status == "unavailable":
        assert report.mode == "guided_same_host" and "ari" not in report.missing


@pytest.mark.asyncio
async def test_unavailable_launcher_returns_fixed_value_free_reason(site, monkeypatch):
    monkeypatch.setattr(
        detect,
        "_helper",
        AsyncMock(side_effect=RuntimeError("fixture-private-diagnostics")),
    )
    report = await detect.detect()
    assert (
        report.mode == "unavailable"
        and "fixture-private" not in report.model_dump_json()
    )


@pytest.mark.parametrize(
    "body",
    [
        {"config": DIRECTORY},
        {"output": "/tmp"},
        {"socket": "relative"},
        {"socket": "/a/../b"},
    ],
)
def test_browser_can_only_override_an_absolute_socket_path(body):
    with pytest.raises(ValueError):
        detect.Paths(**body)


@pytest.mark.asyncio
async def test_launch_adapter_uses_read_only_bind_contract_for_all_three_probes(
    monkeypatch,
):
    from services import pbx_launcher

    worker = AsyncMock(return_value={"ok": False, "error": "host_path_missing"})
    monkeypatch.setattr(pbx_launcher, "run_helper", worker)
    for op, config, ids in [
        ("probe_socket", None, (65534, 65534)),
        ("socket_settings", None, (859, 816)),
        ("detect", DIRECTORY, (859, 816)),
    ]:
        await detect._helper(op, config=config, socket=SOCKET, uid=ids[0], gid=ids[1])
        worker.assert_awaited_with(
            {"op": op},
            paths=pbx_launcher.HostPaths(config, SOCKET),
            ids=pbx_launcher.HostIds(*ids),
            read_only=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "username,password,expected",
    [
        ("", "", "absent"),
        ("partial", "", "unavailable"),
        ("", "partial", "unavailable"),
        ("configured", "configured", "unavailable"),
    ],
)
async def test_unverified_engine_adapter_never_infers_authenticated_state(
    monkeypatch, username, password, expected
):
    from api import system

    monkeypatch.setattr(
        system,
        "_ari_env_settings",
        lambda: {"username": username, "password": password},
    )
    assert await detect.engine_probe.probe_saved_ari() == expected


@pytest.mark.parametrize(
    "host,expected",
    [
        ("127.7.0.1", True),
        ("[::1]", True),
        ("LOCALHOST.", True),
        ("192.0.2.7", True),
        ("192.0.2.11", False),
        ("remote.invalid", False),
        ("0.0.0.0", False),
    ],
)
def test_ari_topology_uses_configured_host_and_local_interface_without_dns(
    monkeypatch, host, expected
):
    from types import SimpleNamespace
    from api import system
    import psutil

    monkeypatch.setattr(system, "_ari_env_settings", lambda: {"host": host})
    monkeypatch.setattr(
        psutil,
        "net_if_addrs",
        lambda: {"fixture": [SimpleNamespace(address="192.0.2.7")]},
    )
    assert detect._local_ari_host() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("outside", [False, True])
async def test_real_read_only_helper_controls_detection_on_a_disposable_pbx(
    request, monkeypatch, outside
):
    from pbx_helper import ctl, ops
    from services import pbx_launcher

    root, _, dial, _, state = request.getfixturevalue("local_control_peer")
    # macOS temporary directories can confer group zero on a user-owned socket.
    # Give only this disposable socket the test process's primary group.
    if os.getegid() > 0:
        os.chown(ctl.SOCKET_PATH, -1, os.getegid())
    if outside:
        external = root.parent / "unrelated.conf"
        external.write_bytes(b"; outside fixture")
        dial.unlink()
        dial.symlink_to(external)
    else:
        dial.chmod(
            0o444
        )  # read + replace permission on the parent, no write bit on the file

    async def launch(request, *, paths, ids, read_only):
        assert read_only and paths.socket == ctl.SOCKET_PATH
        assert paths.config == (
            "/srv/pbx-config" if request["op"] == "detect" else None
        )
        result = await asyncio.to_thread(ops.dispatch, request)
        if request["op"] == "probe_socket" and (
            result["socket_uid"] == 0 or result["socket_gid"] == 0
        ):
            # A root-running test process cannot prove a non-root socket-owner identity.
            pytest.skip("Requires a disposable non-root control socket owner")
        return {"ok": True, "result": result}

    monkeypatch.setattr(pbx_launcher, "run_helper", launch)
    monkeypatch.setattr(detect, "_local_ari_host", lambda: True)
    monkeypatch.setattr(
        detect.engine_probe, "probe_saved_ari", AsyncMock(return_value="absent")
    )
    report = await detect.detect(detect.Paths(socket=ctl.SOCKET_PATH))
    assert report.mode == ("guided_same_host" if outside else "automatic")
    assert report.reason == ("target_unverified" if outside else "ready")
    assert not {"dialplan reload", "module reload res_ari.so"}.intersection(
        state["calls"]
    )
    assert not outside or external.read_bytes() == b"; outside fixture"


@pytest.mark.asyncio
async def test_one_unsafe_file_preserves_independent_read_only_observations(site):
    site[0]["detect"]["targets"][1].update(
        path=None, include_chain=[], block_state="unknown"
    )
    report = await detect.detect()
    assert report.mode == "guided_same_host" and report.reason == "target_unverified"
    assert [target.target for target in report.targets] == ["dialplan"]
    assert report.http_enabled is True and report.ari_enabled is True
    assert report.ava_user_in_use is False and report.missing == ["dialplan"]


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["admin_image_unavailable", "helper_package_missing"])
async def test_installed_image_and_helper_package_problems_have_distinct_public_reasons(
    site, code
):
    site[0]["probe_socket"] = {"ok": False, "error": code}
    report = await detect.detect()
    assert (report.mode, report.reason) == ("unavailable", code)


@pytest.fixture
def connection_report(monkeypatch):
    from api import system
    from services import connection_check

    endpoint = {
        "host": "127.0.0.1",
        "scheme": "http",
        "port": 8088,
        "username": "",
        "password": "",
    }
    monkeypatch.setattr(system, "_ari_env_settings", lambda: dict(endpoint))
    for name in ("_host", "_ari", "_engine", "_local_listener", "_ports"):
        monkeypatch.setattr(connection_check, name, AsyncMock(return_value={}))

    async def read():
        report = await connection_check.report()
        return {c.id: c.status for c in report.checks}

    return read, endpoint


@pytest.mark.asyncio
@pytest.mark.parametrize("state,status", [("present", "pass"), ("absent", "fail")])
async def test_connection_report_reads_recent_block_presence_without_new_helper_runs(
    site, connection_report, state, status
):
    read, _ = connection_report
    facts, calls = site
    facts["detect"]["targets"][0].update(
        block_state=state, body_sha256=HASH if state == "present" else None
    )
    await detect.detect()
    for _ in range(2):
        by_id = await read()
        assert by_id["dialplan_present"] == status
        assert all(
            by_id[key] == "unknown"
            for key in ("dialplan_current", "dialplan_loaded", "app_registered")
        )
    assert len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["override", "failed", "remote", "target", "expiry"])
async def test_an_old_observation_cannot_reappear_after_invalidation(
    site, connection_report, monkeypatch, change
):
    read, endpoint = connection_report
    now = [10.0]
    monkeypatch.setattr(detect, "_presence_clock", lambda: now[0], raising=False)
    await detect.detect()
    assert (await read())["dialplan_present"] == "fail"
    if change == "override":
        await detect.detect(detect.Paths(socket=SOCKET))
    elif change == "failed":
        site[0]["probe_socket"] = {"ok": False, "error": "host_path_missing"}
        await detect.detect()
    elif change == "remote":
        monkeypatch.setattr(detect, "_local_ari_host", lambda: False)
        await detect.detect()
    elif change == "target":
        endpoint["port"] = 8089
    else:
        now[0] += 16
    assert (await read())["dialplan_present"] == "unknown"
    endpoint["port"] = 8088
    assert (await read())["dialplan_present"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["new_failure", "new_target"])
async def test_slow_detection_cannot_publish_an_obsolete_result(
    site, connection_report, monkeypatch, change
):
    read, endpoint = connection_report
    await detect.detect()
    assert (await read())["dialplan_present"] == "fail"
    entered, release = asyncio.Event(), asyncio.Event()
    original = detect._helper

    async def wait(op, **kw):
        if op == "detect":
            entered.set()
            await release.wait()
        return await original(op, **kw)

    monkeypatch.setattr(detect, "_helper", wait)
    older = asyncio.create_task(detect.detect())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await read())["dialplan_present"] == "unknown"
        if change == "new_failure":
            site[0]["probe_socket"] = {"ok": False, "error": "host_path_missing"}
            assert (await detect.detect()).mode == "guided_same_host"
        else:
            endpoint["host"] = "192.0.2.22"
    finally:
        release.set()
        await older
    endpoint["host"] = "127.0.0.1"
    assert (await read())["dialplan_present"] == "unknown"


@pytest.mark.asyncio
async def test_unavailable_scope_cannot_block_detection_or_admit_a_cached_result(
    site, connection_report, monkeypatch
):
    from api import system

    read, _ = connection_report
    await detect.detect()

    def unavailable():
        raise RuntimeError("fixture scope unreadable")

    monkeypatch.setattr(system, "_ari_env_settings", unavailable)
    assert (await read())["dialplan_present"] == "unknown"
    assert (await detect.detect()).mode == "automatic"
    assert (await read())["dialplan_present"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guided", ["saved_login_unverified", "http_disabled", "ari_disabled"]
)
@pytest.mark.parametrize("present", [True, False])
async def test_independently_observed_presence_survives_an_unrelated_guided_check(
    site, connection_report, monkeypatch, guided, present
):
    read, _ = connection_report
    facts, calls = site
    if present:
        facts["detect"]["targets"][0].update(block_state="present", body_sha256=HASH)
    if guided == "saved_login_unverified":
        monkeypatch.setattr(
            detect.engine_probe,
            "probe_saved_ari",
            AsyncMock(return_value="unavailable"),
        )
    elif guided == "http_disabled":
        facts["detect"]["http"] = {"enabled": False, "ari_enabled": False}
    else:
        facts["detect"]["http"]["ari_enabled"] = False
    report = await detect.detect()
    assert (report.mode, report.reason) == ("guided_same_host", guided)
    by_id = await read()
    assert by_id["dialplan_present"] == ("pass" if present else "fail")
    assert by_id["dialplan_loaded"] == by_id["dialplan_current"] == "unknown"
    assert len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    [{"writable": False, "mode_allows_write": False}, {"block_state": "damaged"}],
)
async def test_another_unverified_target_invalidates_the_previous_observation(
    site, connection_report, mutation
):
    read, _ = connection_report
    await detect.detect()
    assert (await read())["dialplan_present"] == "fail"
    site[0]["detect"]["targets"][1].update(mutation)
    assert (await detect.detect()).mode == "guided_same_host"
    assert (await read())["dialplan_present"] == "unknown"


@pytest.mark.asyncio
async def test_phone_proof_expires_with_the_same_target_observation(site, monkeypatch):
    from services import pbx_detect as detect
    clock = [100.]
    monkeypatch.setattr(detect, "_presence_clock", lambda: clock[0])
    monkeypatch.setattr(detect, "_target_digest", lambda: b"target")
    site[0]["detect"]["targets"][0].update(block_state="present", body_sha256=HASH)
    first = await detect.detect()
    detect.observe_phone_extension(first, "0782")
    assert detect.recent_phone_extension() == "0782"
    newer = await detect.detect()
    detect.observe_phone_extension(first, "0782")
    assert detect.recent_phone_extension() is None
    detect.observe_phone_extension(newer, "0782")
    clock[0] += 16
    assert detect.recent_phone_extension() is None


@pytest.mark.asyncio
async def test_custom_file_ownership_refusal_explains_guided_mode(site):
    facts, _ = site
    del facts["detect"]["targets"][1]
    facts["detect"]["errors"]["ari"] = "custom_file_owner_mismatch"
    report = await detect.detect()
    assert report.mode == "guided_same_host"
    assert report.reason == "custom_file_owner_mismatch"
    assert "the custom files are not owned by the asterisk user" in report.guidance.lower()
