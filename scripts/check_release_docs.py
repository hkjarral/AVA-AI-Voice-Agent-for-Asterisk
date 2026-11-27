#!/usr/bin/env python3
"""Fail when current-release documentation disagrees with CHANGELOG.md."""

from __future__ import annotations

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")



def unreleased_has_content(changelog: str) -> bool:
    """Ignore comments, headings and link definitions when detecting draft changes."""
    visible = re.sub(r"<!--(?:.*?-->|.*\Z)", "", changelog, flags=re.DOTALL)
    active = False
    content = False
    fence: tuple[str, int] | None = None
    for line in visible.splitlines():
        stripped = line.strip()
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
            elif active and stripped:
                content = True
            continue
        if marker:
            fence = (marker[1][0], len(marker[1]))
            continue
        if line.startswith("## "):
            if active:
                break
            active = bool(re.fullmatch(r"## \[Unreleased\][ \t]*", line))
            continue
        if (active and stripped and not re.match(r"^#{1,6}(?:\s|$)", stripped)
                and not re.match(r"^\[[^]]+\]:", stripped)
                and not re.fullmatch(r"(?:[-*_]\s*){3,}", stripped)):
            content = True
    return content


def recovery_help_ref_ok(script: str, latest: str, has_unreleased: bool) -> bool:
    """Require one actual help assignment, not a pin hidden in a source comment."""
    help_blocks = re.findall(r"^usage\(\) \{\n[ \t]*cat <<'USAGE'\n(.*?)^USAGE[ \t]*$", script,
                             flags=re.MULTILINE | re.DOTALL)
    if len(help_blocks) != 1:
        return False
    refs = re.findall(r"^[ \t]*AAVA_RECOVERY_REF=([^\s]+)[ \t]*$", help_blocks[0], flags=re.MULTILINE)
    return refs == [f"v{latest}"] or (has_unreleased and refs == ["REPLACE_WITH_VERIFIED_RELEASE_OR_RC_TAG"])


def main() -> int:
    changelog = read("CHANGELOG.md")
    releases = re.findall(
        r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}\s*$",
        changelog,
        flags=re.MULTILINE,
    )
    if not releases:
        print("release-docs: CHANGELOG.md has no dated release", file=sys.stderr)
        return 1

    latest = releases[0]
    latest_major, latest_minor, _ = (int(part) for part in latest.split("."))
    previous_train = next(
        (
            ".".join(version.split(".")[:2])
            for version in releases[1:]
            if tuple(map(int, version.split(".")[:2])) != (latest_major, latest_minor)
        ),
        None,
    )
    latest_train = f"{latest_major}.{latest_minor}"
    latest_anchor = latest.replace(".", "")

    checks: list[tuple[str, str, str]] = [
        ("README.md", f"version-{latest}-blue", "version badge"),
        ("src/__init__.py", f'__version__ = "{latest}"', "shared release version"),
        ("admin_ui/backend/main.py", "from src import __version__", "shared Admin version import"),
        ("admin_ui/backend/main.py", "version=__version__,", "OpenAPI release version"),
        (
            "README.md",
            f"docs/INSTALLATION.md#upgrade-to-v{latest_anchor}-existing-checkout",
            "current upgrade-guide link",
        ),
        ("docs/INSTALLATION.md", f"Guide (v{latest_train})", "guide title"),
        (
            "docs/INSTALLATION.md",
            f"## Upgrade to v{latest} (Existing Checkout)",
            "upgrade heading",
        ),
        ("docs/INSTALLATION.md", f"agent update --ref v{latest}", "pinned CLI command"),
        ("docs/INSTALLATION.md", f"AAVA_RECOVERY_REF=v{latest}", "pinned recovery command"),
        ("docs/MIGRATION.md", f"to v{latest}", "current migration section"),
        (
            "SECURITY.md",
            f"| {latest_train}.x   | :white_check_mark:",
            "current supported release train",
        ),
        ("docs/ROADMAP.md", f"**Latest Stable**: v{latest}", "roadmap release status"),
        (
            "docs/contributing/README.md",
            f"**Latest Stable Version:** {latest}",
            "contributor release status",
        ),
        ("scripts/README.md", f"--ref v{latest}", "recovery-script example"),
        ("docs/CLI_TOOLS_GUIDE.md", f"agent update --ref v{latest}", "CLI release example"),
        (
            "docs/README.md",
            f"baselines/golden/v{latest}-validation-matrix.md",
            "release validation-matrix link",
        ),
    ]
    if previous_train:
        checks.append(
            (
                "SECURITY.md",
                f"| {previous_train}.x   | :white_check_mark:",
                "previous supported release train",
            )
        )

    failures: list[str] = []
    cache: dict[str, str] = {}
    for path, expected, label in checks:
        content = cache.setdefault(path, read(path))
        if expected not in content:
            failures.append(f"{path}: missing {label}: {expected!r}")

    if not recovery_help_ref_ok(read("scripts/update-recover.sh"), latest, unreleased_has_content(changelog)):
        failures.append(
            "scripts/update-recover.sh: recovery help must pin the latest release; "
            "the exact verified-tag placeholder is allowed only while [Unreleased] contains changes"
        )

    migration_heading = next(
        (
            line.strip()
            for line in read("docs/MIGRATION.md").splitlines()
            if line.startswith("## ")
        ),
        "",
    )
    if f"v{latest}" not in migration_heading or "unreleased" in migration_heading.lower():
        failures.append(
            "docs/MIGRATION.md: first migration section must name the current release "
            "without marking it unreleased"
        )

    matrix = ROOT / "docs" / "baselines" / "golden" / f"v{latest}-validation-matrix.md"
    if not matrix.is_file():
        failures.append(f"missing current release validation matrix: {matrix.relative_to(ROOT)}")

    if failures:
        print("release documentation is inconsistent:", file=sys.stderr)
        for failure in failures:
            print(f"- {failure}", file=sys.stderr)
        return 1

    print(
        f"release-docs: v{latest} is consistent across upgrade, migration, "
        "support, roadmap, recovery, and validation documentation"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
