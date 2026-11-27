"""Exercise the CI command against source fixtures, without importing them."""
import subprocess
import sys
from pathlib import Path


CHECKER = Path(__file__).resolve().parents[1] / "scripts/check_undefined_names.py"


def run_check(tmp_path, source):
    target = tmp_path / "fixture.py"
    target.write_text(source)
    return subprocess.run(
        [sys.executable, str(CHECKER), str(target)], capture_output=True, text=True
    )


def test_runtime_undefined_name_fails_with_location(tmp_path):
    result = run_check(tmp_path, "def answered():\n    return pending_answers\n")
    assert result.returncode == 1
    assert "fixture.py:2:12:" in result.stdout
    assert "undefined name 'pending_answers'" in result.stdout


def test_defined_names_and_quoted_forward_annotations_pass(tmp_path):
    result = run_check(tmp_path, '''from typing import Optional

def answered(context: "Optional[FutureContext]"):
    pending_answers = []
    return pending_answers
''')
    assert result.returncode == 0, result.stdout + result.stderr


def test_exemption_does_not_hide_runtime_or_bare_annotation_names(tmp_path):
    result = run_check(tmp_path, '''from __future__ import annotations

def answered(context: MissingContext, hint: "FutureContext" = missing_default):
    return missing_runtime
''')
    assert result.returncode == 1
    assert "undefined name 'MissingContext'" in result.stdout
    assert "undefined name 'missing_runtime'" in result.stdout
    assert "undefined name 'missing_default'" in result.stdout
    assert "undefined name 'FutureContext'" not in result.stdout


def test_syntax_error_also_fails_closed(tmp_path):
    result = run_check(tmp_path, "def broken(:\n")
    assert result.returncode == 1
    assert "SyntaxError" in result.stdout


def test_dependency_directories_are_skipped_but_product_names_are_checked(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    for name in (".venv", "venv", "node_modules"):
        vendor = root / name
        vendor.mkdir()
        (vendor / "dependency.py").write_text("print(missing_dependency_name)\n")
    product = root / "product.py"
    product.write_text("print(missing_product_name)\n")
    result = subprocess.run([sys.executable, str(CHECKER), str(root)], capture_output=True, text=True)
    assert result.returncode == 1
    assert "missing_product_name" in result.stdout
    assert "missing_dependency_name" not in result.stdout
    product.write_text("print('defined')\n")
    result = subprocess.run([sys.executable, str(CHECKER), str(root)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
