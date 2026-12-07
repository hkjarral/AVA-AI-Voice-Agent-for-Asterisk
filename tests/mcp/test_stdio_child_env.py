import asyncio
import os

import pytest

from src.mcp.stdio_client import MCPStdioClient


@pytest.mark.asyncio
async def test_child_gets_launch_environment_and_only_its_configured_credentials(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    for key in ("AAVA_EXPORT_DB_URL", "UNRELATED_PRIVATE_VALUE", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, "synthetic-parent-value")
    monkeypatch.setenv("PATH", "/example/bin")
    monkeypatch.setenv("LANG", "C")
    captured = {}
    class Started(Exception):
        pass
    async def capture(*args, **kwargs):
        captured.update(kwargs["env"])
        raise Started()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    client = MCPStdioClient(server_id="example", command=["sample"], cwd=None,
                           env={"UPSTREAM_TOKEN": "explicit-child-value"})
    with pytest.raises(Started):
        await client.start()
    assert captured["PATH"] == "/example/bin" and captured["LANG"] == "C"
    assert captured["UPSTREAM_TOKEN"] == "explicit-child-value"
    assert "synthetic-parent-value" not in captured.values()


@pytest.mark.asyncio
async def test_explicit_child_settings_override_inherited_proxy_and_trust_paths(monkeypatch):
    inherited = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
                 "all_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE",
                 "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")
    monkeypatch.setattr(os, "environ", {name: "fixture-" + name for name in inherited})
    monkeypatch.setenv("EXTRA_PROXY_CREDENTIAL", "fixture-private")
    captured = {}
    class Captured(Exception):
        pass
    async def capture(*args, env, **kw):
        captured.update(env)
        raise Captured()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    client = MCPStdioClient(server_id="fixture", command=["fixture"], cwd=None, env={"HTTPS_PROXY": "override"})
    with pytest.raises(Captured):
        await client.start()
    assert captured == {key: "override" if key == "HTTPS_PROXY" else "fixture-" + key for key in inherited}
