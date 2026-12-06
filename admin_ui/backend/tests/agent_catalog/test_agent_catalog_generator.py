"""The generator's checks, the CI snapshot and the projection rules."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

import catalog
from catalog import Resource, adapter, project, schema_paths
from services.route_policy import cap, policy

BACKEND = Path(__file__).resolve().parents[2]
REPO = BACKEND.parents[1]


def test_committed_catalog_matches_a_fresh_generation(tmp_path):
    """CI snapshot: regenerate offline in a clean interpreter and diff with catalog.json."""
    result = subprocess.run([sys.executable, str(REPO / "scripts/generate_catalog.py"), "--check"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=180,
                            env={"PATH": os.defpath, "TMPDIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
                                 "PROJECT_ROOT": str(tmp_path), "PYTHONPATH": os.pathsep.join(map(str, (BACKEND, REPO)))})
    assert result.returncode == 0, result.stderr[-2000:]
    assert catalog.index().keys() == catalog.resources().keys()


class Out(BaseModel):
    slug: str
    api_key: str | None = None
    caller_number: str | None = None
    rows: list[dict[str, int]] = []


class Args(BaseModel):
    pass


def _app(rule):
    app = FastAPI()

    @app.get("/fixture", response_model=Out)
    @policy(rule) if rule else (lambda f: f)
    def fixture():
        return {}
    return app


def _resource(fields, *, route="GET /fixture", policy_name="cap:config.read"):
    @adapter(policy=policy_name, audiences=("direct",), params=Args, result=Out, fields=fields)
    async def run(actor, params):
        return Out(slug="x")
    return Resource("fixture.read", run, "fixture:run", route, policy_name, ("direct",), "Fixture.", "system")


GOOD = {"slug": "business", "api_key": "secret", "caller_number": "caller_pii", "rows[]{}": "business"}


def _errors(monkeypatch, resource, rule=cap("config.read")):
    sys.path.insert(0, str(REPO / "scripts"))
    import generate_catalog

    monkeypatch.setattr(catalog, "resources", lambda: {resource.name: resource})
    return generate_catalog.build(_app(rule))[0]


def test_a_reviewed_fixture_passes(monkeypatch):
    assert _errors(monkeypatch, _resource(GOOD)) == []


@pytest.mark.parametrize(("change", "message"), [
    ({"route": "GET /absent"}, "route GET /absent does not exist"),
    ({"rule": None}, "weaker than route policy admin (default)"),
    ({"fields": {k: v for k, v in GOOD.items() if k != "rows[]{}"}}, "response path 'rows[]{}' is not classified"),
    ({"fields": {**GOOD, "stale": "business"}}, "classified path 'stale' is not in the adapter or route schema"),
    ({"fields": {**GOOD, "api_key": "business"}}, "'api_key' is a secret by the shared classifier"),
    ({"fields": {**GOOD, "caller_number": "business"}}, "'caller_number' is caller identity"),
    ({"policy": "cap:calls.read"}, "weaker than route policy cap(config.read)"),
])
def test_generation_fails_naming_the_problem(monkeypatch, change, message):
    resource = _resource(change.get("fields", GOOD), route=change.get("route", "GET /fixture"),
                         policy_name=change.get("policy", "cap:config.read"))
    errors = _errors(monkeypatch, resource, change.get("rule", cap("config.read")))
    assert any(message in error for error in errors), errors


def test_session_approval_routes_are_not_resources(monkeypatch):
    from services.route_policy import SESSION_APPROVAL
    assert any("weaker" in e for e in _errors(monkeypatch, _resource(GOOD), SESSION_APPROVAL))


def test_paths_cover_nested_arrays_and_maps():
    class Inner(BaseModel):
        value: int

    class Doc(BaseModel):
        items: list[Inner]
        counts: dict[str, int]
        nested: dict[str, list[Inner]]
        free: dict

    assert schema_paths(Doc.model_json_schema()) == {"items[].value", "counts{}", "nested{}[].value", "free"}


def test_projection_drops_unlisted_and_masks_secrets():
    fields = {"a": "business", "b": "secret", "c": "drop", "rows[].x": "caller_pii", "m{}": "business"}
    data, seen = project({"a": 1, "b": "k", "c": "gone", "unlisted": "gone", "rows": [{"x": "n", "y": "gone"}],
                          "m": {"k1": 2}}, fields)
    assert data == {"a": 1, "b": catalog.REDACTED, "rows": [{"x": "n"}], "m": {"k1": 2}}
    assert seen == {"business", "secret", "caller_pii"}


def test_runtime_index_refuses_a_stale_catalog(monkeypatch, tmp_path):
    import json
    import shutil

    for name in ("manifest.yaml", "adapters"):
        source = catalog.ROOT / name
        (shutil.copytree if source.is_dir() else shutil.copy)(source, tmp_path / name)
    document = json.loads((catalog.ROOT / "catalog.json").read_text())
    document["resources"][0]["fields"] = {}
    (tmp_path / "catalog.json").write_text(json.dumps(document))
    monkeypatch.setattr(catalog, "ROOT", tmp_path)
    catalog.index.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="stale"):
            catalog.index()
    finally:
        monkeypatch.undo()
        catalog.index.cache_clear()


def test_generation_fails_when_the_brief_page_nears_its_limit(monkeypatch):
    from assistant.tools import catalog as catalog_tools
    import dataclasses
    long = dataclasses.replace(_resource(GOOD), summary="A summary long enough to be cut in the brief page, well "
                                                        "past seventy-two characters.")
    assert _errors(monkeypatch, long) == []
    monkeypatch.setattr(catalog_tools, "_BRIEF_BYTES", 100)
    errors = _errors(monkeypatch, long)
    assert any("brief page" in e and "80 %" in e and "fixture.read" in e for e in errors), errors
