"""Host networking detection for optional containers, against a fake Docker client."""
import json

import pytest

from services import host_network_check as hnc


class FakeNetwork:
    def __init__(self, attrs=None):
        self.attrs = attrs or {}
        self.removed = False

    def reload(self):
        pass

    def remove(self):
        self.removed = True


class FakeContainer:
    def __init__(self, code, status="running"):
        self.status, self.code, self.calls = status, code, []

    def exec_run(self, argv):
        self.calls.append(argv)
        return type("R", (), {"exit_code": self.code})()


class FakeNetworks:
    def __init__(self, create_error=None, existing=None):
        self.create_error, self.existing, self.created, self.filters = create_error, existing or {}, [], []

    def create(self, name, **kwargs):
        if self.create_error:
            raise RuntimeError(self.create_error)
        network = FakeNetwork()
        self.created.append((name, kwargs, network))
        return network

    def list(self, filters):
        self.filters.append(filters)
        names = [label.split("=", 1)[1] for label in filters["label"] if label.startswith("com.docker.compose.network=")]
        return [self.existing[n] for n in names if n in self.existing]


class FakeClient:
    def __init__(self, *, live_restore=True, create_error=None, existing=None, containers=None):
        self.networks = FakeNetworks(create_error, existing)
        self.live_restore, self._containers = live_restore, containers or {}
        self.containers = self

    def info(self):
        return {"LiveRestoreEnabled": self.live_restore}

    def get(self, cid):
        return self._containers[cid]


def bridge(*cids):
    return FakeNetwork({"IPAM": {"Config": [{"Subnet": "172.31.248.0/29", "Gateway": "172.31.248.1"}]},
                        "Containers": {cid: {} for cid in cids}})


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "fixture-project")
    hnc.invalidate()
    return tmp_path


def freepbx(tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "asterisk_status.json").write_text(json.dumps({"freepbx": {"detected": True}}))


def run(client, **kwargs):
    return hnc.check("ava-bot", client=client, host_root="/srv/ava", storage=lambda root: False, use_cache=False, **kwargs)


def codes(result):
    return [item["code"] for item in result["findings"]]


def test_healthy_host_has_no_findings_and_removes_its_throwaway_network():
    bot = FakeContainer(0)
    client = FakeClient(existing={"bot_bridge": bridge("c1")}, containers={"c1": bot})
    result = run(client)
    assert result["ok"] is True and result["findings"] == [] and result["fix_plan"] == []
    name, kwargs, network = client.networks.created[0]
    assert name.startswith("aava-netcheck-") and network.removed
    # Probed from inside the expected network, against its gateway and Core's port.
    assert bot.calls[0][-2:] == ["172.31.248.1", "3003"]
    assert "com.docker.compose.project=fixture-project" in client.networks.filters[0]["label"]


def test_missing_docker_chains_are_fixable_only_with_live_restore():
    error = "failed to create network: iptables: No chain/target/match by that name (exit status 1)"
    result = run(FakeClient(create_error=error))
    assert codes(result) == ["docker_chains_missing"] and result["fixable"]
    assert any("Restart Docker" in line for line in result["fix_plan"])
    refused = run(FakeClient(create_error=error, live_restore=False))
    assert codes(refused) == ["docker_restart_needs_downtime"] and not refused["fixable"]
    assert refused["fix_plan"] == []


def test_unrelated_network_error_is_not_reported_as_missing_chains():
    assert run(FakeClient(create_error="pool overlaps with other one on this address space"))["ok"]


def test_blocked_bridge_on_freepbx_names_the_firewall_and_the_subnet(project):
    freepbx(project)
    result = run(FakeClient(existing={"bot_bridge": bridge("c1")}, containers={"c1": FakeContainer(1)}))
    assert codes(result) == ["freepbx_firewall_blocks_bridge"] and result["fixable"]
    assert "172.31.248.0/29" in result["fix_plan"][0] and "FreePBX firewall" in result["fix_plan"][0]
    assert result["fallback_command"] == "cd /srv/ava && sudo bash scripts/host-network-fix.sh"


def test_blocked_bridge_elsewhere_is_reported_without_a_one_click_fix():
    result = run(FakeClient(existing={"bot_bridge": bridge("c1")}, containers={"c1": FakeContainer(1)}))
    assert codes(result) == ["bridge_unreachable"] and not result["fixable"]


def test_freepbx_before_install_is_unverified_until_the_helper_records_trust(project):
    freepbx(project)
    assert codes(run(FakeClient())) == ["freepbx_firewall_unverified"]
    stopped = FakeClient(existing={"bot_bridge": bridge("c1")}, containers={"c1": FakeContainer(0, status="exited")})
    assert codes(run(stopped)) == ["freepbx_firewall_unverified"]
    (project / ".agent" / "host-network").mkdir(parents=True)
    (project / ".agent" / "host-network" / "trusted").write_text("172.31.248.0/29\n")
    assert run(stopped)["ok"]


def test_probe_without_python_is_unknown_not_blocked():
    client = FakeClient(existing={"bot_bridge": bridge("c1")}, containers={"c1": FakeContainer(127)})
    assert run(client)["ok"]


def test_stale_storage_marker_reads_run_the_storage_preparation_again():
    result = hnc.check("ava-bot", client=FakeClient(), host_root="/srv/ava", storage=lambda root: True, use_cache=False)
    item = result["findings"][0]
    assert item["code"] == "storage_marker_stale" and item["sentence"].startswith("Run the storage preparation again")
    assert item["command"] == "cd /srv/ava && sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage"


def test_storage_stale_reads_only_the_preflight_refusal(monkeypatch):
    from fastapi import HTTPException
    from services import update_preflight

    def refuse(root):
        raise HTTPException(409, "... run the versioned preflight script with --prepare-external-storage (root required)")
    monkeypatch.setattr(update_preflight, "check", refuse)
    assert hnc.storage_stale("/srv/ava") is True
    monkeypatch.setattr(update_preflight, "check", lambda root: (_ for _ in ()).throw(HTTPException(409, "low disk")))
    assert hnc.storage_stale("/srv/ava") is False
    monkeypatch.setattr(update_preflight, "check", lambda root: {})
    assert hnc.storage_stale("/srv/ava") is False


def test_docker_unavailable_is_a_check_finding():
    class Broken:
        def info(self):
            raise ConnectionError("socket")
    assert codes(run(Broken())) == ["check_unavailable"]


def test_profiles_key_on_compose_networks_and_reject_unknown():
    assert hnc.PROFILES["ava-bot"] == ("bot_bridge",)
    # The agent shares the bot's bridge, so it gets the same causes and the same fix.
    assert hnc.PROFILES["ava-agent"] == hnc.PROFILES["ava-bot"]
    with pytest.raises(ValueError):
        hnc.check("not-a-profile", client=FakeClient(), host_root="/srv/ava", storage=lambda root: False)


def test_results_are_cached_until_invalidated():
    client = FakeClient()
    first = hnc.check("ava-bot", client=client, host_root="/srv/ava", storage=lambda root: False)
    assert hnc.check("ava-bot", client=client, host_root="/srv/ava", storage=lambda root: False) is first
    hnc.invalidate()
    assert hnc.check("ava-bot", client=client, host_root="/srv/ava", storage=lambda root: False) is not first
