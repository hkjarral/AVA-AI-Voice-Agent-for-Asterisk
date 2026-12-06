"""A shipped default can move into the schema only if existing installations load identically."""
import hashlib
import json

import pytest
import yaml

from src.config import load_config
from src.config.loaders import load_yaml_with_local_override
from src.core.resolution_snapshot import snapshot
from tests.test_resolution_snapshot import FIXTURES, RECORDINGS, ROOT, load_install

# Historical bytes from b19e1d95. An update to the shipped file must not replace its oracle.
HISTORICAL_SHA256 = {
    'ai-agent': '4dc62b5d88de1c7ffc2784393c67fda50d550fb927f2f3e66e022f488a9d0f2d',
    'ai-agent.example': '692ddeb1ac02b3e710d8bbebc9e515b19bc9eabb88a4261c525fa69d07a35f5e',
}
BASELINES = ROOT / 'tests/fixtures/base_config'
GOLDENS = sorted((ROOT / 'config').glob('ai-agent.golden-*.yaml'))
OVERRIDES = sorted(FIXTURES.rglob('ai-agent.local.yaml'))


def base_pair(name):
    historical = BASELINES / (name + '.7x.yaml')
    assert hashlib.sha256(historical.read_bytes()).hexdigest() == HISTORICAL_SHA256[name]
    return historical, ROOT / 'config' / (name + '.yaml')


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    for name in ('OPENAI', 'ELEVENLABS', 'DEEPGRAM', 'GOOGLE', 'XAI', 'CAMB', 'TELNYX', 'GROQ', 'FISH_AUDIO'):
        monkeypatch.setenv(name + '_API_KEY', 'synthetic-equivalence-test')
    monkeypatch.setenv('ASTERISK_ARI_USERNAME', 'synthetic')
    monkeypatch.setenv('ASTERISK_ARI_PASSWORD', 'synthetic')
    monkeypatch.setattr('src.config._parent_config._PROJ_DIR', str(tmp_path))


def load_pair(name, directory, overlay=None):
    configs = []
    for label, source in zip(('previous', 'current'), base_pair(name)):
        folder = directory / label
        folder.mkdir()
        base = folder / 'ai-agent.yaml'
        base.write_bytes(source.read_bytes())
        if overlay is not None:
            (folder / 'ai-agent.local.yaml').write_bytes(overlay)
        configs.append(load_config(str(base)))
    before, after = configs
    # Main's released Deepgram default correction is an intentional base delta.
    # An installed overlay that pins a model must still win on both bases.
    overlay_values = yaml.safe_load(overlay) if overlay else {}
    pinned = (overlay_values or {}).get('providers', {}).get('deepgram', {}).get('think_model')
    if name == 'ai-agent' and pinned is None:
        assert before.providers['deepgram']['think_model'] == 'gpt-5.6-luna'
        assert after.providers['deepgram']['think_model'] == 'gpt-4o-mini'
        before.providers['deepgram']['think_model'] = 'gpt-4o-mini'
    assert before.model_dump() == after.model_dump()
    # AppConfig equality also covers the raw legacy context migration input kept privately.
    assert before == after
    return before, after


@pytest.mark.parametrize('name', HISTORICAL_SHA256)
@pytest.mark.parametrize('overlay', [None, *GOLDENS, *OVERRIDES],
                         ids=lambda path: str(path.relative_to(ROOT)) if path else 'standalone')
def test_effective_config_with_installed_override(name, overlay, tmp_path):
    load_pair(name, tmp_path, overlay.read_bytes() if overlay else None)


@pytest.mark.parametrize('name', HISTORICAL_SHA256)
def test_operator_environment_precedence(name, tmp_path, monkeypatch):
    # Explicit YAML values can pin settings whose fallback comes from the environment.
    environment = {
        'DOWNSTREAM_MODE': 'file',
        'AUDIOSOCKET_HOST': '192.0.2.10',
        'AUDIOSOCKET_PORT': '12000',
        'AUDIOSOCKET_FORMAT': 'alaw',
        'EXTERNAL_MEDIA_RTP_HOST': '192.0.2.11',
        'GREETING': 'Synthetic operator greeting',
        'AI_ROLE': 'Synthetic operator prompt',
        'DIAG_ENABLE_TAPS': 'true',
        'STREAMING_LOG_LEVEL': 'debug',
        'BARGE_IN_ENABLED': 'false',
    }
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    load_pair(name, tmp_path)


@pytest.mark.parametrize('name', HISTORICAL_SHA256)
@pytest.mark.parametrize('recording', RECORDINGS, ids=lambda p: str(p.relative_to(FIXTURES)))
def test_selector_snapshot_with_either_base(name, recording, tmp_path, monkeypatch):
    # Reuse A1's synthetic installed database, including missing, restored and collision states.
    _, agents = load_install(recording, tmp_path / 'installed', monkeypatch)
    folder = recording.parent
    manifest = folder / 'manifest.json'
    installed = (ROOT / 'config' / json.loads(manifest.read_text())['golden']
                 if manifest.is_file() else folder / 'ai-agent.yaml')
    # Layer the installed example and its own adjacent override onto each shipped base.
    overlay = yaml.safe_dump(load_yaml_with_local_override(str(installed)), sort_keys=False).encode()
    before, after = load_pair(name, tmp_path, overlay)
    previous_rows = snapshot(before, agents)
    assert previous_rows
    assert snapshot(after, agents) == previous_rows


def test_installed_deepgram_model_pin_survives_default_correction(tmp_path):
    before, after = load_pair('ai-agent', tmp_path,
        b'providers:\n  deepgram:\n    think_model: gpt-5.6-luna\n')
    assert before.providers['deepgram']['think_model'] == 'gpt-5.6-luna'
    assert after.providers['deepgram']['think_model'] == 'gpt-5.6-luna'
