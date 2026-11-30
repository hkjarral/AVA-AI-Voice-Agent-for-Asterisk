"""Lint tracked Python imports and source headers without importing either application.

This static check cannot detect runtime dynamic imports, copied implementation code,
network access or packaging errors. Runtime and packaging tests cover those boundaries.
"""

import ast
from pathlib import Path
import subprocess

HEADER = "SPDX-License-Identifier: Elastic-2.0"
BOT = "ava_bot"
# The licence evaluator is the only bot module Core may import (AG1 §10: Core computes
# the agent's entitlement from the one trial). Only this exact dotted name is allowed.
SHARED_WITH_CORE = {"ava_bot.license"}


def core_modules(paths):
    roots = {
        "src",
        "admin_ui",
        "local_ai_server",
        "services",
        "api",
        "assistant",
        "tools",
        "scripts",
        "tests",
        "main",
    }
    for path in paths:
        if path.parts[0] == BOT or path.suffix != ".py":
            continue
        roots.add(path.parts[0].removesuffix(".py"))
        for prefix in (("admin_ui", "backend"), ("local_ai_server",)):
            if path.parts[: len(prefix)] == prefix and len(path.parts) > len(prefix):
                roots.add(path.parts[len(prefix)].removesuffix(".py"))
    return roots


def imports(tree):
    loaders = {"__import__"}
    libraries = {"importlib", "builtins"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for entry in node.names:
                if entry.name in {"importlib", "builtins"}:
                    libraries.add(entry.asname or entry.name)
                yield node, entry.name, 0
        elif isinstance(node, ast.ImportFrom):
            for entry in node.names:
                if node.module in {"importlib", "builtins"} and entry.name in {
                    "import_module",
                    "__import__",
                }:
                    loaders.add(entry.asname or entry.name)
            yield node, node.module or "", node.level
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Name)
            and func.id in loaders
            or isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in libraries
            and func.attr in {"import_module", "__import__"}
        ):
            continue
        target = (
            node.args[0]
            if node.args
            else next((kw.value for kw in node.keywords if kw.arg == "name"), None)
        )
        if isinstance(target, ast.Constant) and isinstance(target.value, str):
            yield node, target.value.lstrip("."), len(target.value) - len(target.value.lstrip("."))
        else:
            yield node, None, 0


def check(root, paths):
    paths = list(paths)
    modules = core_modules(paths)
    errors = []
    for path in paths:
        if path.suffix != ".py":
            continue
        file = root / path
        bot = path.parts[0] == BOT
        if file.is_symlink():
            if bot or file.resolve().is_relative_to((root / BOT).resolve()):
                errors.append(f"{path}: source symlink crosses or obscures the bot boundary")
            continue
        source = file.read_text(encoding="utf-8")
        if bot and not any(HEADER in line for line in source.splitlines()[:3]):
            errors.append(f"{path}: missing bot license header")
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as err:
            errors.append(f"{path}:{err.lineno}: invalid Python source")
            continue
        for node, name, level in imports(tree):
            if level:
                invalid = bot and level >= len(path.parts)
            elif name is None:
                invalid = bot
            else:
                first = name.partition(".")[0]
                invalid = first in modules if bot else first == BOT and name not in SHARED_WITH_CORE
            if invalid:
                errors.append(
                    f"{path}:{node.lineno}: import outside the component's license boundary"
                )
    return errors


def main():
    root = Path(__file__).resolve().parents[1]
    names = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"],
        cwd=root,
    )
    paths = [Path(name.decode()) for name in names.split(b"\0") if name]
    errors = check(root, [p for p in paths if (root / p).exists() or (root / p).is_symlink()])
    for error in errors:
        print(error)
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
