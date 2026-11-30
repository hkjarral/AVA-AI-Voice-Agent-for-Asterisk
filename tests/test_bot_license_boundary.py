"""The CI checker works on source trees without importing either product."""

from pathlib import Path
from scripts.check_bot_boundary import check


def test_aliases_top_level_core_imports_relative_and_dynamic_are_rejected(tmp_path):
    paths = {
        "src/call.py": "import ava_bot.channels as messages",
        "local_ai_server/worker.py": "from importlib import import_module as load\nload('ava_bot.main')",
        "admin_ui/backend/api/view.py": "import importlib as il\nil.import_module('ava_bot')",
        "ava_bot/channels/example.py": "from ...src import engine\nfrom services import accounts\nfrom src.core import state\nfrom api import auth\nimport main\nimport accounts",
        "admin_ui/backend/accounts.py": "",
        "ava_bot/tests/test_example.py": "__import__('admin_ui.backend.main')",
        "scripts/status.py": "from ava_bot import channels",
        "src/ok.py": "import json",
        "ava_bot/channels/ok.py": "from .base import Channel\nimport asyncio",
    }
    for name, body in paths.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(
            ("# SPDX-License-Identifier: Elastic-2.0\n" if name.startswith("ava_bot/") else "")
            + body
        )
    problems = check(tmp_path, list(map(Path, paths)))
    assert len(problems) == 11, problems
    assert not any("ok.py" in line for line in problems)


def test_bot_source_headers_checked_without_following_symlinks(tmp_path):
    pkg = tmp_path / "ava_bot"
    pkg.mkdir()
    (pkg / "new.py").write_text("pass")
    outside = tmp_path / "elsewhere"
    outside.write_text("raise AssertionError")
    (pkg / "link.py").symlink_to(outside)
    issues = check(tmp_path, [Path("ava_bot/new.py"), Path("ava_bot/link.py")])
    assert any("header" in s and "new.py" in s for s in issues)
    assert any("symlink" in s and "link.py" in s for s in issues)


def test_core_may_import_only_the_shared_licence_evaluator(tmp_path):
    paths = {
        "admin_ui/backend/services/ok.py": "import ava_bot.license as module\nfrom ava_bot.license import verify_key",
        "admin_ui/backend/services/bad.py": "from ava_bot import license\nimport ava_bot.runtime\nfrom ava_bot.license_extra import x",
    }
    for name, body in paths.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(body)
    problems = check(tmp_path, list(map(Path, paths)))
    assert len(problems) == 3 and all("bad.py" in line for line in problems), problems
