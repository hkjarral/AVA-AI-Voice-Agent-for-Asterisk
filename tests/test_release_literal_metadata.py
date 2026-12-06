"""Published 7.7.7 preparation readers require literal target application metadata."""
import ast
from pathlib import Path

from src import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_real_admin_version_is_readable_by_shipped_literal_only_readers():
    # Match the shipped gate's FastAPI-call/literal keyword lookup on real source,
    # without importing Admin or executing application startup.
    tree = ast.parse((ROOT / 'admin_ui/backend/main.py').read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI']
    assert len(calls) == 1
    versions = [keyword.value for keyword in calls[0].keywords if keyword.arg == 'version']
    assert len(versions) == 1
    assert isinstance(versions[0], ast.Constant), 'Shipped preparation readers require a literal version'
    assert ast.literal_eval(versions[0]) == __version__
