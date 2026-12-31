import socket
from unittest.mock import Mock

import pytest

from api import system
from services import ari_topology, pbx_detect

ALIAS = "pbx.example"
ENTRY = "127.0.0.1 localhost PBX.example. # comment\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("host,expected", [
    ("", True), ("127.0.0.2", True), ("::1", True), ("LOCALHOST.", True),
    ("0.0.0.0", False), ("192.0.2.4", False), ("::", False),
])
async def test_literal(host, expected):
    assert await ari_topology.is_local_ari(host) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("entries,answers,expected,resolve", [
    (ENTRY + "::1 pbx.example", ["127.0.0.1", "::1"], True, True),
    (ENTRY, ["127.0.0.1", "192.0.2.1"], False, True),
    (ENTRY, [], False, True),
    ("127.0.0.1 local # pbx.example", ["127.0.0.1"], False, False),
    (ENTRY + "192.0.2.4 pbx.example", ["127.0.0.1"], False, False),
    ("bad pbx.example", ["127.0.0.1"], False, False),
])
async def test_pinned_alias(monkeypatch, tmp_path, entries, answers, expected, resolve):
    hosts = tmp_path / "hosts"
    hosts.write_text(entries)
    monkeypatch.setattr(ari_topology, "_HOSTS", hosts)
    lookup = Mock(return_value=[(0, 0, 0, "", (ip, 0)) for ip in answers])
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    assert await ari_topology.is_local_ari(ALIAS) is expected
    assert lookup.called is resolve


@pytest.mark.asyncio
async def test_status_preserves_hostname_and_helper_boundary(monkeypatch, tmp_path):
    hosts = tmp_path / "hosts"
    hosts.write_text(ENTRY)
    monkeypatch.setattr(ari_topology, "_HOSTS", hosts)
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=[(0, 0, 0, "", ("127.0.0.1", 0))]))
    settings = dict(host=ALIAS, username="fixture", password="fixture", ssl_verify=True)
    monkeypatch.setattr(system, "_ari_env_settings", lambda: settings)

    async def connected():
        return True

    probes = []

    async def probe(config, live):
        probes.append((config["host"], config["ssl_verify"]))

    monkeypatch.setattr(system, "_engine_health_ari_connected", connected)
    monkeypatch.setattr(system, "_probe_asterisk_ari", probe)
    assert (await system.asterisk_status())["mode"] == "local"
    assert probes == [(ALIAS, True)]
    assert pbx_detect._local_ari_host() is False
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=socket.gaierror()))
    assert (await system.asterisk_status())["mode"] == "remote"
    hosts.unlink()
    assert not await ari_topology.is_local_ari(ALIAS)


@pytest.mark.asyncio
async def test_lookup_timeout_is_not_local(monkeypatch):
    monkeypatch.setattr(ari_topology, "_pinned_loopback", Mock(side_effect=TimeoutError))
    assert not await ari_topology.is_local_ari(ALIAS)
