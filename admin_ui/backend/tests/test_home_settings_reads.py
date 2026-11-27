"""Dashboard settings reads preserve edits without reparsing large files each poll."""
import asyncio
import threading
from pathlib import Path

import pytest
from api import system
import settings


def test_health_port_reuses_unchanged_yaml_but_observes_edits_and_replacement(monkeypatch, tmp_path):
    local, main = tmp_path / "local.yaml", tmp_path / "main.yaml"
    local.write_text("providers: {}\n")
    main.write_text("health:\n  port: 17000\n")
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(local))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(main))
    monkeypatch.delenv("HEALTH_BIND_PORT", raising=False)
    monkeypatch.setattr(system, "_dotenv_value", lambda key: None)
    reads = []
    load = system.yaml.safe_load
    def counted(stream):
        reads.append(stream.name)
        return load(stream)
    monkeypatch.setattr(system.yaml, "safe_load", counted)
    assert system._configured_ai_engine_health_port() == 17000
    assert system._configured_ai_engine_health_port() == 17000
    assert reads == [str(local), str(main)]
    local.write_text("health:\n  port: 18000\n")
    assert system._configured_ai_engine_health_port() == 18000
    replacement = tmp_path / "new.yaml"
    replacement.write_text("health:\n  port: 19000\n")
    replacement.replace(local)
    assert system._configured_ai_engine_health_port() == 19000
    local.unlink()
    assert system._configured_ai_engine_health_port() == 17000
    monkeypatch.setenv("HEALTH_BIND_PORT", "20000")
    assert system._configured_ai_engine_health_port() == 20000


def test_dotenv_snapshot_reuses_parse_and_preserves_environment_interpolation(monkeypatch, tmp_path):
    import dotenv
    path = tmp_path / ".env"
    path.write_text("VALUE=${HOME_FIXTURE}\nOTHER=first\n")
    monkeypatch.setattr(settings, "ENV_PATH", str(path))
    monkeypatch.setenv("HOME_FIXTURE", "one")
    parses = []
    original = dotenv.dotenv_values
    def counted(*args, **kwargs):
        parses.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(dotenv, "dotenv_values", counted)
    assert system._dotenv_value("VALUE") == "one"
    assert system._dotenv_value("OTHER") == "first"
    assert len(parses) == 1
    monkeypatch.setenv("HOME_FIXTURE", "two")
    assert system._dotenv_value("VALUE") == "two"
    path.write_text("VALUE=edited\nOTHER=second\n")
    assert system._dotenv_value("VALUE") == "edited"
    path.unlink()
    assert system._dotenv_value("VALUE") is None


@pytest.mark.asyncio
async def test_sessions_resolve_large_settings_off_event_loop(monkeypatch):
    import httpx
    current = threading.get_ident()
    observed = []
    def token():
        observed.append(threading.get_ident())
        return "synthetic"
    monkeypatch.setattr(system, "_get_health_api_token", token)
    monkeypatch.setattr(system, "_ai_engine_sessions_stats_urls", lambda: ["http://fixture/sessions/stats"])
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(lambda req: httpx.Response(200,json={"active_calls":0})), **kw))
    assert await system._fetch_ai_engine_sessions_stats() == {"active_calls":0}
    assert observed and all(ident != current for ident in observed)


def test_transient_yaml_read_failure_is_not_cached_as_default_port(monkeypatch, tmp_path):
    import builtins
    local, main = tmp_path/'local.yaml', tmp_path/'main.yaml'
    main.write_text('health:\n  port: 17333\n')
    monkeypatch.setattr(settings,'LOCAL_CONFIG_PATH',str(local))
    monkeypatch.setattr(settings,'CONFIG_PATH',str(main))
    monkeypatch.delenv('HEALTH_BIND_PORT',raising=False)
    monkeypatch.setattr(system,'_dotenv_value',lambda key: None)
    actual_open = builtins.open
    reads = []
    def transient(path,*args,**kwargs):
        if str(path) == str(main):
            reads.append(True)
            if len(reads) == 1:
                raise PermissionError('synthetic temporary denial')
        return actual_open(path,*args,**kwargs)
    monkeypatch.setattr(builtins,'open',transient)
    assert system._configured_ai_engine_health_port() == 15000
    assert system._configured_ai_engine_health_port() == 17333
    assert len(reads) == 2


def test_transient_dotenv_read_failure_is_not_cached(monkeypatch, tmp_path):
    import dotenv
    path = tmp_path/'.env'
    path.write_text('HEALTH_BIND_PORT=17444\n')
    monkeypatch.setattr(settings,'ENV_PATH',str(path))
    reads=[]
    actual=dotenv.dotenv_values
    def transient(*a,**k):
        reads.append(True)
        if len(reads)==1: raise PermissionError('synthetic temporary denial')
        return actual(*a,**k)
    monkeypatch.setattr(dotenv,'dotenv_values',transient)
    assert system._dotenv_value('HEALTH_BIND_PORT') is None
    assert system._dotenv_value('HEALTH_BIND_PORT') == '17444'
    assert len(reads)==2
