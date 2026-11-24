"""Check production Admin migration against the immutable pre-upgrade call-route recordings."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from services.revisions import RevisionStore
from tests.test_resolution_snapshot import FIXTURES, RECORDINGS, ROOT, load_install
from src.core.agent_text_ownership import assess_agent_text
from src.core.resolution_snapshot import snapshot


def agent_rows(path):
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {row["slug"]: dict(row) for row in db.execute("SELECT * FROM agents ORDER BY slug")}


def yaml_contents(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*.yaml")}


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda path: str(path.relative_to(FIXTURES)))
def test_post_migration_observables_and_audit(recording, tmp_path, monkeypatch):
    import settings
    from migrations.m4_agent_text import plan, run_pending

    fixture = tmp_path / "config"
    shutil.copytree(recording.parent, fixture)
    if (manifest := fixture / "manifest.json").exists():
        shutil.copyfile(ROOT / "config" / json.loads(manifest.read_text())["golden"], fixture / "ai-agent.yaml")
        manifest.unlink()
    yaml_before = yaml_contents(fixture)
    config, source = load_install(fixture / recording.name, tmp_path / "operator", monkeypatch)
    monkeypatch.setenv("AGENTS_DB_PATH", str(source.path))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(fixture / "ai-agent.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    expected = json.loads(recording.read_text())
    assert snapshot(config, source) == expected
    old = agent_rows(source.path)
    edits = {edit.slug: edit for edit in plan(config, old.values())}
    assert run_pending()
    new = agent_rows(source.path)
    assert new.keys() == old.keys()
    counts = Counter()
    provenance = Counter()
    field_evidence = {}
    for slug, row in old.items():
        source_decisions = assess_agent_text(config, row)
        field_evidence[slug] = {}
        fields = edits[slug].fields if slug in edits else {}
        for field in ("greeting", "prompt"):
            marker = field + "_owned_at"
            state = "materialized" if field in fields else "explicit" if row[field] else "inheriting"
            field_evidence[slug][field] = {"state": state, "sources": list(source_decisions[field].sources)}
            if field in fields:
                assert new[slug][marker]
                assert new[slug][field] == (fields[field] or ("" if field == "prompt" else None))
                counts["materialized"] += 1
                provenance[edits[slug].sources[field]] += 1
            else:
                assert (new[slug][field], new[slug].get(marker)) == (row[field], row.get(marker))
                counts["explicit" if row[field] else "inheriting"] += 1
        ignored = {"greeting", "prompt", "greeting_owned_at", "prompt_owned_at", "updated_at"}
        # Schema initialization may add other legacy nullable columns. Those must
        # remain at their historical NULL default if absent on the restored schema.
        for key in (row.keys() | new[slug].keys()) - ignored:
            assert new[slug].get(key) == row.get(key), (slug, key)
    observed = snapshot(config, source)
    assert len(observed) == len(expected)
    for previous, current in zip(expected, observed):
        comparable = dict(current)
        for field in ("greeting", "prompt"):
            source_key = field + "_source"
            if current[source_key] != previous[source_key]:
                assert current["agent"] in edits and field in edits[current["agent"]].fields
                assert current[source_key] == "agent"
                comparable[source_key] = previous[source_key]
        assert comparable == previous
    assert run_pending()
    assert agent_rows(source.path) == new
    assert yaml_contents(fixture) == yaml_before
    if old:
        journals = [row for row in RevisionStore().list(limit=500) if row.actor_type == "migration"]
        assert {row.target for row in journals} == {"agent:" + slug for slug in edits}
        assert len(journals) == len(edits) and all(row.state == "committed" for row in journals)
        if edits:
            assert len({row.group_id for row in journals}) == 1 and journals[0].group_id
    else:
        assert not source.path.exists()
        assert not source.path.with_name("config_revisions.db").exists()
    print("M4 fixture " + json.dumps({"case": str(recording.relative_to(FIXTURES)), "rows": len(expected),
                                     "agents": len(old), "changed_agents": len(edits), **counts,
                                     "sources": provenance, "fields": field_evidence}, sort_keys=True))


@pytest.mark.parametrize("case,expected_fields,expected_agents", [
    ("compatible_provider", {"greeting": "Welcome to the visitor desk."}, {"visitor_desk", "event_desk"}),
    ("compatible_pipeline", {"greeting": "Welcome to reception.", "prompt": "Help visitors with the building directory."},
     {"reception"}),
])
def test_equivalent_text_really_moves_without_changing_calls(case, expected_fields, expected_agents, tmp_path, monkeypatch):
    """Positive controls use distinct routes and agents with a common legacy result."""
    import settings
    from migrations.m4_agent_text import run_pending

    fixture = tmp_path / "config"
    shutil.copytree(ROOT / "tests/fixtures/agent_text_upgrade" / case, fixture)
    yaml_before = yaml_contents(fixture)
    cfg, src = load_install(fixture / "positive", tmp_path / "operator", monkeypatch)
    monkeypatch.setenv("AGENTS_DB_PATH", str(src.path))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(fixture / "ai-agent.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    before = snapshot(cfg, src)
    assert run_pending()
    after = snapshot(cfg, src)
    actual = agent_rows(src.path)
    assert set(actual) == expected_agents
    for row in actual.values():
        for field in ("greeting", "prompt"):
            if field in expected_fields:
                assert row[field] == expected_fields[field] and row[field + "_owned_at"]
            else:
                assert not row[field] and row[field + "_owned_at"] is None
    assert len(before) == len(after)
    for previous, current in zip(before, after):
        changes = {key for key in current if current[key] != previous[key]}
        assert changes == {field + "_source" for field in expected_fields}
        assert all(current[key] == "agent" for key in changes)
    hist = RevisionStore()
    revisions = hist.list()
    assert {r.target for r in revisions} == {"agent:" + slug for slug in expected_agents}
    assert len(revisions) == len(expected_agents)
    assert len({r.group_id for r in revisions}) == 1 and revisions[0].group_id
    assert all(r.actor_type == "migration" and r.state == "committed" for r in revisions)
    assert run_pending()
    assert yaml_contents(fixture) == yaml_before and agent_rows(src.path) == actual
    assert hist.list() == revisions


def test_caller_variables_and_channel_overrides_survive_repeat_migration(tmp_path, monkeypatch):
    import settings
    from migrations.m4_agent_text import run_pending
    from src.core.resolution_snapshot import snapshot_calls

    fixture = tmp_path / "config"
    shutil.copytree(ROOT / "tests/fixtures/routed_call_matrix", fixture)
    config, source = load_install(fixture / "expected.json", tmp_path / "operator", monkeypatch)
    monkeypatch.setenv("AGENTS_DB_PATH", str(source.path))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(fixture / "ai-agent.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    cases = json.loads((fixture / "calls.json").read_text())
    expected = json.loads((fixture / "expected.json").read_text())
    assert snapshot_calls(config, source, cases) == expected
    for _ in range(2):
        assert run_pending()
        assert snapshot_calls(config, source, cases) == expected
