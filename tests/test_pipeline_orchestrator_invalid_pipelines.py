import pytest
from types import SimpleNamespace

from src.config import AppConfig
from src.pipelines.orchestrator import PipelineOrchestrator, PipelineOrchestratorError


async def _healthy_connectivity(_name, _entry):
    return {"healthy": True, "failures": []}


def _build_app_config_with_one_invalid_pipeline() -> AppConfig:
    providers = {"openai": {"api_key": "test-key"}}
    pipelines = {
        "openai_stack": {
            "stt": "openai_stt",
            "llm": "openai_llm",
            "tts": "openai_tts",
        },
        # Missing GOOGLE_API_KEY by design; should be treated as invalid rather than
        # silently resolved to placeholder adapters.
        "google_stack": {
            "stt": "google_stt",
            "llm": "google_llm",
            "tts": "google_tts",
        },
    }
    return AppConfig(
        default_provider="openai",
        providers=providers,
        asterisk={"host": "127.0.0.1", "username": "ari", "password": "secret"},
        llm={"initial_greeting": "hi", "prompt": "prompt"},
        audio_transport="audiosocket",
        downstream_mode="stream",
        pipelines=pipelines,
        active_pipeline="openai_stack",
    )


@pytest.mark.asyncio
async def test_orchestrator_skips_invalid_pipelines_and_keeps_valid_ones(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    app_config = _build_app_config_with_one_invalid_pipeline()
    orchestrator = PipelineOrchestrator(app_config)
    monkeypatch.setattr(orchestrator, "_validate_pipeline_connectivity", _healthy_connectivity)
    await orchestrator.start()

    assert orchestrator.started
    assert "google_stack" in orchestrator._invalid_pipelines
    status = orchestrator.pipeline_status()
    assert status["openai_stack"]["healthy"] is True
    assert status["google_stack"]["valid"] is False
    assert status["google_stack"]["healthy"] is False

    with pytest.raises(PipelineOrchestratorError, match="google_stack.*invalid"):
        orchestrator.get_pipeline("call-1", "google_stack")


@pytest.mark.asyncio
async def test_orchestrator_rejects_explicit_missing_pipeline(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    monkeypatch.setattr(orchestrator, "_validate_pipeline_connectivity", _healthy_connectivity)
    await orchestrator.start()

    with pytest.raises(PipelineOrchestratorError, match="does_not_exist.*not found"):
        orchestrator.get_pipeline("call-2", "does_not_exist")


@pytest.mark.asyncio
async def test_orchestrator_rejects_invalid_active_pipeline(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    app_config = _build_app_config_with_one_invalid_pipeline()
    app_config.active_pipeline = "google_stack"
    orchestrator = PipelineOrchestrator(app_config)
    monkeypatch.setattr(orchestrator, "_validate_pipeline_connectivity", _healthy_connectivity)
    await orchestrator.start()

    with pytest.raises(PipelineOrchestratorError, match="google_stack.*invalid"):
        orchestrator.get_pipeline("call-3")


@pytest.mark.asyncio
async def test_orchestrator_uses_first_valid_pipeline_only_without_explicit_selection(monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)

    app_config = _build_app_config_with_one_invalid_pipeline()
    app_config.active_pipeline = None
    orchestrator = PipelineOrchestrator(app_config)
    monkeypatch.setattr(orchestrator, "_validate_pipeline_connectivity", _healthy_connectivity)
    await orchestrator.start()

    resolution = orchestrator.get_pipeline("call-4")
    assert resolution is not None
    assert resolution.pipeline_name == "openai_stack"


@pytest.mark.asyncio
async def test_local_pipeline_connectivity_can_recover_after_startup(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    local_entry = SimpleNamespace(stt="local_stt", llm="native_llm", tts="local_tts")
    orchestrator.config.pipelines = {"local_stack": local_entry}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {
        "local_stack": {"healthy": False, "failures": [{"component": "stt"}]}
    }

    calls = []

    from src.pipelines.local import LocalSTTAdapter
    class Adapter(LocalSTTAdapter):
        def __init__(self):
            pass
        def _compose_options(self, options):
            return {"ws_url": "ws://configured:8765"}
        async def _test_websocket_connection(self, url):
            return {"healthy": True}

    def build(key, options):
        calls.append(key)
        return Adapter() if key.startswith("local_") else object()

    monkeypatch.setattr(orchestrator, "_build_component", build)

    remaining = await orchestrator.refresh_unhealthy_local_pipelines()

    assert remaining == 0
    assert sorted(calls) == ["local_stt", "local_tts", "native_llm"]
    assert orchestrator.pipeline_status()["local_stack"]["healthy"] is True


@pytest.mark.asyncio
async def test_cloud_only_pipeline_is_not_background_polled(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    cloud_entry = SimpleNamespace(stt="openai_stt", llm="openai_llm", tts="openai_tts")
    orchestrator.config.pipelines = {"cloud_stack": cloud_entry}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {
        "cloud_stack": {"healthy": False, "failures": [{"component": "stt"}]}
    }

    async def should_not_run(_name, _entry):
        raise AssertionError("cloud-only connectivity must not be background polled")

    monkeypatch.setattr(orchestrator, "_validate_pipeline_connectivity", should_not_run)

    assert await orchestrator.refresh_unhealthy_local_pipelines() == 0


@pytest.mark.asyncio
async def test_local_health_refresh_invalidates_and_recovers_without_cloud_calls(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    entry = SimpleNamespace(stt="local_stt", llm="openai_llm", tts="local_tts", options={})
    orchestrator.config.pipelines = {"mixed": entry}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {"mixed": {"healthy": True, "failures": []}}
    available = True
    from src.pipelines.local import LocalSTTAdapter
    class Adapter(LocalSTTAdapter):
        def __init__(self):
            pass
        def _compose_options(self, options):
            return {"ws_url": "ws://configured:8765"}
        async def _test_websocket_connection(self, url):
            return {"healthy": available}
    def build(key, options):
        return Adapter() if key.startswith("local_") else object()
    monkeypatch.setattr(orchestrator, "_build_component", build)
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
    available = False
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert not orchestrator.is_pipeline_ready("mixed")
    available = True
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
    assert orchestrator.is_pipeline_ready("mixed")
    cloud_failure = dict(component="llm", key="openai_llm", error="cloud unavailable")
    orchestrator._pipeline_validation_results["mixed"] = dict(healthy=False, failures=[cloud_failure])
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert orchestrator.pipeline_status()["mixed"]["failures"] == [cloud_failure]

@pytest.mark.asyncio
async def test_local_health_exception_invalidates_previous_success(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    orchestrator.config.pipelines = {"local": SimpleNamespace(stt="local_stt", llm="native_llm", tts="local_tts", options={})}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {"local": dict(healthy=True, failures=[])}
    from src.pipelines.local import LocalSTTAdapter
    class Adapter(LocalSTTAdapter):
        def __init__(self):
            pass
        def _compose_options(self, options):
            return {"ws_url": "ws://configured:8765"}
        async def _test_websocket_connection(self, url):
            raise OSError("server stopped")
    monkeypatch.setattr(orchestrator, "_build_component", lambda key, options: Adapter() if key.startswith("local_") else object())
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert not orchestrator.is_pipeline_ready("local")
    assert {row["component"] for row in orchestrator.pipeline_status()["local"]["failures"]} == {"stt", "tts"}


@pytest.mark.asyncio
async def test_background_checks_follow_adapter_identity_and_effective_url(monkeypatch):
    from src.pipelines.local import LocalSTTAdapter
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    orchestrator.config.pipelines = {"aliases": SimpleNamespace(stt="edge_stt", llm="local_llm", tts="cloud_tts", options={"stt": {"ws_url": "ws://override:9000"}})}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {"aliases": dict(healthy=True, failures=[])}
    observed = []
    class Local(LocalSTTAdapter):
        def __init__(self):
            self._provider_defaults = {"ws_url": "ws://edge:8000"}
            self._pipeline_defaults = {}
            self._default_mode = "stt"
        async def _test_websocket_connection(self, url):
            observed.append(url)
            return {"healthy": False}
    class Cloud:
        async def validate_connectivity(self, options):
            raise AssertionError("Cloud-backed local_* alias must never be polled")
    monkeypatch.setattr(orchestrator, "_build_component", lambda key, options: Local() if key == "edge_stt" else Cloud())
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert observed == ["ws://override:9000"]
    assert not orchestrator.is_pipeline_ready("aliases")


@pytest.mark.asyncio
async def test_background_unavailable_failures_do_not_accumulate(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    orchestrator.config.pipelines = {"broken": SimpleNamespace(stt="edge_stt", llm="edge_llm", tts="edge_tts", options={})}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {"broken": dict(healthy=True, failures=[])}
    def unavailable(*args):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(orchestrator, "_build_component", unavailable)
    for _ in range(5):
        assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
        assert len(orchestrator.pipeline_status()["broken"]["failures"]) == 3


@pytest.mark.asyncio
async def test_background_shares_endpoint_pass_and_caches_cloud_classification(monkeypatch):
    from src.pipelines.local import LocalSTTAdapter
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    entry = SimpleNamespace(stt="edge_stt", llm="local_llm", tts="edge_tts", options={})
    orchestrator.config.pipelines = {"a": entry, "b": entry}
    orchestrator._started = True
    orchestrator._pipeline_validation_results = {name: dict(healthy=True, failures=[]) for name in ("a", "b")}
    orchestrator._registry["local_llm"] = object()
    checks, cloud_builds = [], []
    class Local(LocalSTTAdapter):
        def __init__(self):
            pass
        def _compose_options(self, options):
            return {"ws_url": "ws://shared:8765"}
        async def _test_websocket_connection(self, url):
            checks.append(url)
            return dict(healthy=True)
    def build(key, options):
        if key == "local_llm":
            cloud_builds.append(key)
            return object()
        return Local()
    monkeypatch.setattr(orchestrator, "_build_component", build)
    for _ in range(2):
        assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
    assert checks == ["ws://shared:8765"] * 2
    assert cloud_builds == ["local_llm"]


@pytest.mark.asyncio
@pytest.mark.parametrize("builtin", [True, False])
async def test_runtime_adapter_reports_actual_llm_usage_through_refresh(monkeypatch, builtin):
    from src.pipelines.local import LocalLLMAdapter

    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    entry = SimpleNamespace(stt="a", llm="alias", tts="b", options={})
    orchestrator.config.pipelines = {"route": entry}
    orchestrator._started = True

    class Cloud:
        async def validate_connectivity(self, options):
            return {"healthy": True}

    class Builtin(Cloud, LocalLLMAdapter):
        def __init__(self):
            pass

        def _compose_options(self, options):
            return {"ws_url": "ws://local"}

        async def _test_websocket_connection(self, url):
            return {"healthy": True}

    monkeypatch.setattr(orchestrator, "_build_component",
                        lambda key, opts: Builtin() if key == "alias" and builtin else Cloud())
    result = await orchestrator._validate_pipeline_connectivity("route", entry)
    orchestrator._pipeline_validation_results = {"route": result}
    assert orchestrator.pipeline_status()["route"]["uses_builtin_llm"] is builtin
    await orchestrator.refresh_unhealthy_local_pipelines()
    assert orchestrator.pipeline_status()["route"]["uses_builtin_llm"] is builtin


@pytest.mark.parametrize("url", [None, "", "ws://override:9000"])
def test_local_probe_options_use_call_url_for_empty_values(url):
    from src.pipelines.local import LocalSTTAdapter
    adapter = object.__new__(LocalSTTAdapter)
    adapter._provider_defaults = {"ws_url": url}
    adapter._pipeline_defaults = {}
    adapter._default_mode = "stt"
    assert adapter._compose_options({})["ws_url"] == (url or "ws://127.0.0.1:8765")


@pytest.mark.asyncio
async def test_mixed_route_retries_only_failed_cloud_stage_after_local_recovery(monkeypatch):
    from src.pipelines.local import LocalSTTAdapter
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    orchestrator.config.pipelines = {"mix": SimpleNamespace(stt="local_stt", llm="cloud_llm", tts="cloud_tts")}
    orchestrator._started = True
    failure = dict(component="llm", key="cloud_llm", error="unavailable")
    orchestrator._pipeline_validation_results = {"mix": dict(healthy=False, failures=[failure])}
    checks = []
    online = False

    class Speech(LocalSTTAdapter):
        def __init__(self):
            pass

        def _compose_options(self, options):
            return {"ws_url": "ws://speech"}

        async def _test_websocket_connection(self, url):
            return {"healthy": online}

    class Cloud:
        def __init__(self, key):
            self.key = key

        async def validate_connectivity(self, options):
            checks.append(self.key)
            return {"healthy": len(checks) > 1}

    monkeypatch.setattr(orchestrator, "_build_component", lambda key, opts: Speech() if key == "local_stt" else Cloud(key))
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert checks == []
    online = True
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 1
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
    assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
    assert checks == ["cloud_llm", "cloud_llm"]


@pytest.mark.asyncio
async def test_retyped_local_alias_recovers_failed_startup_without_repeating_success(monkeypatch):
    orchestrator = PipelineOrchestrator(_build_app_config_with_one_invalid_pipeline())
    orchestrator.config.pipelines = {"mix": SimpleNamespace(stt="cloud_stt", llm="local_llm", tts="cloud_tts")}
    orchestrator._started = True
    failure = dict(component="llm", key="local_llm", error="unavailable")
    orchestrator._pipeline_validation_results = {"mix": dict(healthy=False, failures=[failure])}
    checks = []

    class External:
        def __init__(self, key):
            self.key = key

        async def validate_connectivity(self, options):
            checks.append(self.key)
            return {"healthy": True}

    monkeypatch.setattr(orchestrator, "_build_component", lambda key, opts: External(key))
    for _ in range(2):
        assert await orchestrator.refresh_unhealthy_local_pipelines() == 0
        assert orchestrator.is_pipeline_ready("mix")
    assert checks == ["local_llm"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "failure", "error", "cancelled"])
async def test_disposable_probe_releases_adapter_on_every_exit(outcome):
    import asyncio
    from unittest.mock import AsyncMock
    adapter = AsyncMock()
    adapter.validate_connectivity.return_value = {"healthy": outcome == "ok"}
    error = {"error": RuntimeError, "cancelled": asyncio.CancelledError}.get(outcome)
    if error:
        adapter.validate_connectivity.side_effect = error()
        with pytest.raises(error):
            await PipelineOrchestrator._validate_disposable_adapter(adapter, {})
    else:
        result = await PipelineOrchestrator._validate_disposable_adapter(adapter, {})
        assert result["healthy"] == (outcome == "ok")
    adapter.stop.assert_awaited_once_with()
