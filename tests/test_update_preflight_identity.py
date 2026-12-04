"""Web Docker minimum and native host fallback: synthetic, without network."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "preflight_identity", Path(__file__).resolve().parents[1] / "cli/internal/updatepreflight/probe.py"
)
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def test_missing_buildx_has_same_environment_install_step(monkeypatch):
    monkeypatch.setattr(p.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=1, stdout="", stderr="docker: 'buildx' is not a docker command."))
    with pytest.raises(p.Refusal, match="Buildx is missing") as failure:
        p.check_builder()
    assert "docker-buildx-plugin" in str(failure.value)
    assert "container" in str(failure.value)


@pytest.mark.parametrize("version", ["20.10.24", "22.0.0", None, "", "24", "unknown", "<private>" * 100])
def test_web_requires_verified_docker23_before_builder_storage_or_helper(monkeypatch, version):
    monkeypatch.setenv("AAVA_PREFLIGHT_WEB", "1")
    commands = []

    def command(args, **kwargs):
        commands.append(args)
        assert args == ["docker", "info", "--format", "{{json .}}"]
        return json.dumps({"ServerVersion": version, "Driver": "overlay2"})

    monkeypatch.setattr(p, "command", command)
    monkeypatch.setattr(p, "check_builder", lambda: pytest.fail("no builder work on unsupported Web"))
    monkeypatch.setattr(p, "measure_web", lambda *a: pytest.fail("no helper launch"))
    monkeypatch.setattr(p, "measure_local", lambda *a: pytest.fail("no local disk substitution"))
    with pytest.raises(p.Refusal) as failure:
        p.run("/install", ["ai_engine", "admin_ui"])
    text = str(failure.value)
    assert "Web updates and rollback require Docker 23 or later" in text
    assert "1." in text and "2." in text
    assert "https://docs.docker.com/engine/install/" in text
    assert "agent update --plan" in text and "agent update-preflight" in text
    if version in ("20.10.24", "22.0.0"):
        assert version in text
    else:
        assert "could not verify" in text
    assert "<private>" not in text
    assert len(commands) == 1


def test_direct_web_measurement_also_refuses_old_version_before_inspection(monkeypatch):
    monkeypatch.setattr(p, "command", lambda *a, **kw: pytest.fail("no container inspection or launch"))
    with pytest.raises(p.Refusal, match="20.10.24"):
        p.measure_web({"ServerVersion": "20.10.24"}, "/install")


@pytest.mark.parametrize("version", ["23.0.0", "24.0.9", "29.10.1", "23.0.6+vendor.1"])
def test_supported_web_keeps_current_storage_checks_and_never_uses_local_disk(monkeypatch, version):
    monkeypatch.setenv("AAVA_PREFLIGHT_WEB", "1")
    monkeypatch.setattr(p, "check_builder", lambda: None)
    monkeypatch.setattr(p, "command", lambda *a, **kw: json.dumps({"Driver": "overlay2", "ServerVersion": version}))
    calls = []

    def refused(*args):
        calls.append(True)
        raise p.Refusal("specific identity refusal")

    monkeypatch.setattr(p, "measure_web", refused)
    monkeypatch.setattr(p, "measure_local", lambda *a: pytest.fail("never Admin root filesystem"))
    with pytest.raises(p.Refusal, match="specific identity refusal"):
        p.run("/install", [])
    assert calls == [True]


def test_older_native_host_path_remains_available_with_positive_measurement(monkeypatch):
    monkeypatch.delenv("AAVA_PREFLIGHT_WEB", raising=False)
    monkeypatch.setattr(p, "check_builder", lambda: None)
    monkeypatch.setattr(p, "command", lambda *a, **kw: json.dumps({"Driver": "overlay2", "ServerVersion": "20.10.24"}))
    monkeypatch.setattr(p, "measure_web", lambda *a: pytest.fail("native positive needs no Web helper"))
    measured = {"docker_free": 30 * p.G, "project_free": 30 * p.G, "snapshot_required": 2 * p.G}
    monkeypatch.setattr(p, "measure_local", lambda *a: measured)
    spool = []
    monkeypatch.setattr(p, "check_spool", lambda project: spool.append(project))
    assert p.run("/install", ["ai_engine", "admin_ui"]) == measured
    assert spool == ["/install"]


@pytest.mark.parametrize("labels,mounts", [
    ({}, [{"Source": "/install", "Destination": "/app/project"}]),
    ({"com.docker.compose.service": "admin_ui"}, [{"Source": "/other", "Destination": "/app/project"}]),
    ({"com.docker.compose.service": "admin_ui"}, [{"Source": "/install", "Destination": "/other"}]),
])
def test_web_helper_requires_matching_admin_label_and_checkout_mount(monkeypatch, labels, mounts):
    container = {"Config": {"Labels": labels}, "Mounts": mounts, "Image": "sha256:" + "a" * 64}
    monkeypatch.setattr(p, "command", lambda *a, **kw: json.dumps([container]))
    with pytest.raises(p.Refusal, match="Cannot bind preflight.*normal host CLI update"):
        p.measure_web({"ServerVersion": "24.0.9"}, "/install")


def test_web_admin_image_identity_refusal_has_operator_next_step(monkeypatch):
    container = {"Config": {"Labels": {"com.docker.compose.service": "admin_ui"}},
                 "Mounts": [{"Source": "/install", "Destination": "/app/project"}], "Image": "unknown"}
    monkeypatch.setattr(p, "command", lambda *a, **kw: json.dumps([container]))
    with pytest.raises(p.Refusal, match="Check Docker access on Home.*normal host CLI update"):
        p.measure_web({"ServerVersion": "24.0.9"}, "/install")


def test_unsupported_external_snapshotter_refusal_has_operator_next_step(monkeypatch):
    monkeypatch.setattr(p, "command", lambda *a, **kw: json.dumps({
        "Driver": "overlay2", "Containerd": {"Address": "/run/containerd/containerd.sock"}}))
    monkeypatch.setattr(p, "check_builder", lambda: None)
    with pytest.raises(p.Refusal, match="administrator verify the snapshotter and driver configuration, then retry"):
        p.run("/install", [])
