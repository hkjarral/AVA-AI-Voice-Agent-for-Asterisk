"""Registry discovery must not take precedence over ordinary library lookup."""

import importlib.machinery
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest

from api import tools as tools_api
import settings


@pytest.mark.parametrize("compose", [False, True])
def test_settings_resolves_checkout_root(monkeypatch, compose):
    if compose:
        monkeypatch.setenv("PROJECT_ROOT", "/app/project")
    else:
        monkeypatch.delenv("PROJECT_ROOT", raising=False)
    exists = settings.os.path.exists
    monkeypatch.setattr(
        settings.os.path,
        "exists",
        lambda path: compose if path == "/app/project" else exists(path),
    )
    resolved = runpy.run_path(settings.__file__)["PROJECT_ROOT"]
    expected = (
        "/app/project" if compose else str(Path(settings.__file__).resolve().parents[2])
    )
    assert resolved == expected


@pytest.mark.parametrize("compose", [False, True])
@pytest.mark.parametrize("already_present", [False, True])
def test_registry_probe_appends_settings_root_without_shadowing(
    monkeypatch, tmp_path, compose, already_present
):
    root = (
        "/app/project" if compose else str(Path(settings.__file__).resolve().parents[2])
    )
    if compose:
        monkeypatch.setenv("PROJECT_ROOT", root)
    else:
        monkeypatch.delenv("PROJECT_ROOT", raising=False)
    monkeypatch.setattr(settings, "PROJECT_ROOT", root)
    library = tmp_path / "ordinary_library"
    library.mkdir()
    # This unique, harmless fixture is located, never imported or executed.
    fixture = library / "ava_t1_benign_lookup_fixture.py"
    fixture.write_text("# lookup-only fixture\n")
    original = [
        str(library),
        *[p for p in sys.path if p not in {root, str(Path(root).parent)}],
    ]
    if already_present:
        original.append(root)
    monkeypatch.setattr(sys, "path", original.copy())
    monkeypatch.setattr(tools_api, "_reserved_builtin_cache", None)
    initialized = []
    probe = SimpleNamespace(
        initialize_default_tools=lambda: initialized.append(True),
        get_definitions=lambda: [SimpleNamespace(name="ava_t1_dynamic_builtin")],
    )
    monkeypatch.setitem(
        sys.modules,
        "src.tools.registry",
        SimpleNamespace(ToolRegistry=SimpleNamespace(isolated=lambda: probe)),
    )

    names = tools_api._reserved_builtin_names()

    assert "ava_t1_dynamic_builtin" in names
    assert initialized == [True]
    expected_path = original if already_present else [*original, root]
    assert sys.path == expected_path
    assert sys.path.index(str(library)) < sys.path.index(root)
    spec = importlib.machinery.PathFinder.find_spec(
        "ava_t1_benign_lookup_fixture", sys.path
    )
    assert spec is not None and spec.origin == str(fixture)
    assert "ava_t1_benign_lookup_fixture" not in sys.modules
    tools_api._reserved_builtin_names()
    assert initialized == [True]
