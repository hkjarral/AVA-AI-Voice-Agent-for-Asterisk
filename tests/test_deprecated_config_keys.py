"""Compatibility contract recorded from the unmodified M2 loader at a20e4d03."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
DELAY = "farewell_hangup_delay_sec"
FAMILIES = ("local", "deepgram", "openai", "google", "elevenlabs", "cambai", "fishaudio")
DUMP = """import hashlib,json,sys
from src.config import load_config
cfg=load_config(sys.argv[1])
values=cfg.model_dump(mode='json')
# Released Google pre-greeting protection is the sole approved dump delta.
assert values['barge_in'].pop('pre_greeting_input_suppress_ms')==8000
historical=json.dumps(values,sort_keys=True,separators=(',',':'))
assert hashlib.sha256(historical.encode()).hexdigest()=='ea57f2f3f196119a6fc2ce2b904ee1dc905a70e5c766bc0c94aebbcdeabe613c'
values['barge_in']['pre_greeting_input_suppress_ms']=8000
canonical=json.dumps(values,sort_keys=True,separators=(',',':'))
print(hashlib.sha256(canonical.encode()).hexdigest())"""


def example(tmp_path):
    raw = {
        "config_version": 6, "asterisk": {"app_name": "fixture"},
        "llm": {"prompt": "fixture", "initial_greeting": "fixture"},
        "default_provider": "local", "audio_transport": "audiosocket",
        DELAY: 8,
        "providers": {name: {DELAY: float(n)} for n, name in enumerate(FAMILIES, start=1)},
        "vad": {"use_provider_vad": True, "vad_mode": "auto"},
        "pipelines": {"fixture": {"stt":"local_stt", "llm":"telenyx_llm", "tts":"local_tts"}},
        "active_pipeline":"fixture",
    }
    raw["providers"]["telenyx_llm"] = {"api_key":"test-alias-offline"}
    # Matching words in user-defined tool options or prose are not configuration paths.
    raw["tools"] = {"unrelated": {DELAY: 9, "use_provider_vad": True, "description": "telenyx_llm"}}
    path = tmp_path / "ai-agent.yaml"
    path.write_text(yaml.safe_dump(raw))
    (tmp_path / "ai-agent.local.yaml").write_text(yaml.safe_dump(
        {DELAY: 9, "providers": {"deepgram": {DELAY: 17}}}))
    return path


def test_published_compatibility_dump(tmp_path):
    path = example(tmp_path)
    result = subprocess.run([sys.executable, "-c", DUMP, str(path)], cwd=tmp_path, check=True,
                            env={"PYTHONPATH":str(ROOT), "ASTERISK_ARI_USERNAME":"fixture",
                                 "ASTERISK_ARI_PASSWORD":"fixture"}, capture_output=True,text=True)
    assert result.stdout.strip().splitlines()[-1] == 'a9cf25a14e6c5844ffa702dd9be9d2e05d5090ba68f453099d01031e6e0ad202'


@pytest.mark.asyncio
async def test_only_configured_paths_warn_once_at_each_start(tmp_path, monkeypatch):
    from src.config import load_config
    from src.engine import Engine, logger
    from src.core import legacy_agent_migration
    monkeypatch.setenv("ASTERISK_ARI_USERNAME","fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD","fixture")
    warning = Mock()
    monkeypatch.setattr(logger,"warning",warning)
    path = example(tmp_path)
    cfg = load_config(str(path))
    load_config(str(path))
    assert not any(c.args == ("Deprecated configuration key",) for c in warning.call_args_list)
    expected = {DELAY, *("providers." + name + "." + DELAY for name in FAMILIES),
                "vad.use_provider_vad", "providers.telenyx_llm", "pipelines.fixture.llm"}

    class StopBeforeServices(Exception):
        pass
    def stop(*args, **kwargs):
        raise StopBeforeServices()
    monkeypatch.setattr(legacy_agent_migration, "ensure_legacy_contexts_imported", stop)
    observation = AsyncMock()
    engine = SimpleNamespace(config=cfg, _knowledge_observation=observation)
    for _ in range(2):
        warning.reset_mock()
        with pytest.raises(StopBeforeServices):
            await Engine.start(engine)
        events = [c.kwargs["key"] for c in warning.call_args_list if c.args == ("Deprecated configuration key",)]
        assert sorted(events) == sorted(expected)
    assert observation.await_count == 2
    assert cfg.vad.use_provider_vad and cfg.vad.vad_mode == "auto"


def test_explicit_retired_default_warns_without_changing_effective_config(tmp_path, monkeypatch):
    from src.config import load_config

    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    path = tmp_path / "ai-agent.yaml"
    raw = {
        "asterisk": {"app_name": "fixture"},
        "default_provider": "local",
        "providers": {"local": {}},
        "llm": {"prompt": "fixture", "initial_greeting": "fixture"},
        "vad": {"vad_mode": "auto"},
    }
    path.write_text(yaml.safe_dump(raw))
    implicit = load_config(str(path))
    raw["vad"]["use_provider_vad"] = False
    path.write_text(yaml.safe_dump(raw))
    explicit = load_config(str(path))

    assert explicit == implicit
    assert explicit.model_dump() == implicit.model_dump()
    assert "vad.use_provider_vad" in dict(explicit.deprecated_settings)
    assert "vad.use_provider_vad" not in dict(implicit.deprecated_settings)


ALIAS = """import sys
from src.config import load_config
from src.pipelines.orchestrator import PipelineOrchestrator
from src.pipelines.telnyx import TelnyxLLMAdapter
registry = PipelineOrchestrator(load_config(sys.argv[1]))._registry
assert registry['telenyx_llm'] is registry['telnyx_llm']
assert isinstance(registry['telenyx_llm']('telenyx_llm',{}),TelnyxLLMAdapter)
"""


def test_alias_builds_actual_telnyx_adapter(tmp_path):
    subprocess.run([sys.executable, "-c", ALIAS, str(example(tmp_path))], cwd=tmp_path, check=True,
                   env={"PYTHONPATH":str(ROOT), "ASTERISK_ARI_USERNAME":"fixture",
                        "ASTERISK_ARI_PASSWORD":"fixture", "TELNYX_API_KEY":"fixture"},
                   capture_output=True,text=True)


def test_base_and_configuration_guides_use_current_names():
    guides = sorted((ROOT / "docs").rglob("*.md"))
    guides.remove(ROOT / "docs/MIGRATION.md")
    guides += [ROOT / "config/ai-agent.yaml", ROOT / "config/ai-agent.example.yaml"]
    old_names = (DELAY, "use_provider_vad", "telenyx_llm")
    assert not [str(p.relative_to(ROOT)) for p in guides if any(key in p.read_text() for key in old_names)]
