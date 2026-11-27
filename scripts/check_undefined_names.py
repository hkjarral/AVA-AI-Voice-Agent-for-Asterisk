#!/usr/bin/env python3
"""Fail CI on undefined Python names (F821), without importing product code.

Quoted forward annotations are deliberately outside this runtime-name gate.
Bare annotation expressions remain checked, including with future annotations.
No per-file/name ignores or baseline allowlist are applied.
"""
import ast
import os
import sys
from pathlib import Path

from pyflakes.checker import Checker
from pyflakes.messages import UndefinedName


DEFAULT_PATHS = ("src", "admin_ui/backend", "ava_bot", "local_ai_server")


class RuntimeNameChecker(Checker):
    def handleStringAnnotation(self, s, node, ref_lineno, ref_col_offset):
        # Pyflakes otherwise parses quoted annotations as executable name uses.
        # Do not exempt the enclosing statement, line, or annotation expression:
        # real name references beside a quoted forward reference still matter.
        pass


def check_file(path):
    try:
        tree = ast.parse(path.read_bytes(), filename=str(path))
    except (SyntaxError, OSError, ValueError) as exc:
        print(f"{path}:{getattr(exc, 'lineno', 1) or 1}: "
              f"{type(exc).__name__}: {exc}")
        return 1
    problems = [message for message in RuntimeNameChecker(tree, filename=str(path)).messages
                if isinstance(message, UndefinedName)]
    for message in sorted(problems, key=lambda item: (item.lineno, item.col)):
        print(message)
    return len(problems)


def main(paths):
    failures = 0
    for path in map(Path, paths or DEFAULT_PATHS):
        if path.is_dir():
            files = []
            for directory, children, names in os.walk(path):
                children[:] = [name for name in children if name not in {".venv", "venv", "node_modules"}]
                files.extend(Path(directory) / name for name in names if name.endswith(".py"))
            files.sort()
        elif path.is_file():
            files = [path]
        else:
            print(f"{path}: source path does not exist")
            failures += 1
            continue
        failures += sum(check_file(file) for file in files)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
