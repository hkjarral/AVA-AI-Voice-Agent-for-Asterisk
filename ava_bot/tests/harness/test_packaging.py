# SPDX-License-Identifier: Elastic-2.0
"""Keep the image build context and vendored dependencies complete."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_harness_is_in_the_image_context_with_its_license():
    ignore = (ROOT / 'ava_bot/.dockerignore').read_text().splitlines()
    for entry in ('!harness/', '!harness/*.py', '!harness/LICENSE'):
        assert entry in ignore
    assert (ROOT / 'ava_bot/harness/LICENSE').read_bytes() == (ROOT / 'ava_bot/LICENSE').read_bytes()
    dockerfile = (ROOT / 'ava_bot/Dockerfile').read_text()
    assert 'COPY . /opt/ava/ava_bot/' in dockerfile
    assert 'AVA_AGENT_STATE=/var/lib/ava-bot/harness' in dockerfile


def test_harness_dependency_pins_are_preserved_in_combined_package():
    def pins(path):
        return {line for line in path.read_text().splitlines() if line and not line.startswith('#')}
    assert pins(ROOT / 'ava_bot/harness/requirements.txt') <= pins(ROOT / 'ava_bot/requirements.txt')
