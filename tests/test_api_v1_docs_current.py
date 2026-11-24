"""Check the published reference and enforce the additive v1 response contract."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_generated_v1_reference_matches_the_published_schema():
    from scripts.gen_api_v1_docs import render
    published = json.loads((ROOT / "tests/snapshots/api_v1.json").read_text())
    assert (ROOT / "docs/api/v1.md").read_text() == render(published)
