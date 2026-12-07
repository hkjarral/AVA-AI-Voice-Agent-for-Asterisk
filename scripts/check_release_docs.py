#!/usr/bin/env python3
"""Fail when current-release documentation disagrees with CHANGELOG.md."""

from __future__ import annotations

import ast
from datetime import date
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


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


def release_section(changelog: str, version: str) -> str:
    """Return the body of one release's section; a heading inside a code fence never ends it."""
    lines: list[str] = []
    active = False
    fence: tuple[str, int] | None = None
    for line in changelog.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1] and not marker[2].strip():
                fence = None
        elif marker:
            fence = (marker[1][0], len(marker[1]))
        elif line.startswith("## "):
            if active:
                break
            active = re.match(r"^## \[" + re.escape(version) + r"\]", line) is not None
            continue
        if active:
            lines.append(line)
    return "\n".join(lines)


def recovery_help_ref_ok(script: str, latest: str, has_unreleased: bool) -> bool:
    """Require one actual help assignment, not a pin hidden in a source comment."""
    help_blocks = re.findall(r"^usage\(\) \{\n[ \t]*cat <<'USAGE'\n(.*?)^USAGE[ \t]*$", script,
                             flags=re.MULTILINE | re.DOTALL)
    if len(help_blocks) != 1:
        return False
    refs = re.findall(r"^[ \t]*AAVA_RECOVERY_REF=([^\s]+)[ \t]*$", help_blocks[0], flags=re.MULTILINE)
    return refs == [f"v{latest}"] or (has_unreleased and refs == ["REPLACE_WITH_VERIFIED_RELEASE_OR_RC_TAG"])


def declared_version(raw, read_metadata):
    """Resolve only a literal or the declared src version, without executing code."""
    tree = ast.parse(raw)
    values = [key.value for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI'
              for key in node.keywords if key.arg == 'version']
    if len(values) != 1:
        raise ValueError('ambiguous application version')
    value = values[0]
    if isinstance(value, ast.Name) and value.id == '__version__':
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == 'src'
                   for alias in node.names if alias.name == '__version__' and alias.asname is None]
        if len(imports) != 1 or any(isinstance(node, ast.Name) and node.id == '__version__' and isinstance(node.ctx, ast.Store) for node in ast.walk(tree)):
            raise ValueError('unverified application version binding')
        metadata = ast.parse(read_metadata())
        assignments = [node for node in metadata.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
        if len(assignments) != 1 or len(assignments[0].targets) != 1:
            raise ValueError('ambiguous source version')
        value = assignments[0].value
    text = getattr(value, 's', getattr(value, 'value', None)) if isinstance(value, getattr(ast, 'Str', getattr(ast, 'Constant', ()))) else None
    if not isinstance(text, str) or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', text) is None:
        raise ValueError('unverified application version')
    return text


def source_version() -> str | None:
    """Read the declared application version without importing application code."""
    try:
        raw = read("admin_ui/backend/main.py")
        if len(raw.encode("utf-8")) > 256 * 1024:
            return None
        def metadata():
            raw = read("src/__init__.py")
            if len(raw.encode("utf-8")) > 4096:
                raise ValueError("source version metadata is too large")
            return raw
        return declared_version(raw, metadata)
    except (OSError, ValueError, SyntaxError, RecursionError):
        return None


POST_PUBLICATION_FIELDS = (
    "GHCR ai-engine index digest", "GHCR local-ai-server index digest",
    "GHCR admin-ui index digest", "GHCR updater index digest",
    "CLI tag workflow URL", "Images tag workflow URL",
)


def pending(value: str) -> bool:
    return re.search(r"<<[^>]*>>|<PENDING(?:[_:>])|\bTBD\b|\bREPLACE_WITH_[A-Z0-9_]+\b", value, re.IGNORECASE) is not None


def publication_notes(text: str, release_date: str, *, published: bool) -> None:
    """One bounded, closed section may defer only facts produced by tag builds."""
    if len(text.encode("utf-8")) > 65536:
        raise ValueError("release notes exceed the supported size")
    sections = list(re.finditer(r"^## Post-publication verification[ \t]*$", text, re.MULTILINE))
    if len(sections) != 1:
        raise ValueError("release notes require exactly one Post-publication verification section")
    start = sections[0]
    following = re.search(r"^#{1,2} ", text[start.end():], re.MULTILINE)
    end = start.end() + following.start() if following else len(text)
    body = text[start.end():end]
    before = text[:start.start()] + text[end:]
    if pending(before):
        raise ValueError("pre-publication release notes still contain pending facts")
    metadata = {}
    for name in ("Release date", "Source commit", "Security disposition"):
        values = re.findall(r"^- " + re.escape(name) + r": (.+)$", before, re.MULTILINE)
        if len(values) != 1 or not values[0].strip() or len(values[0].encode("utf-8")) > 2048:
            raise ValueError("release notes require date, source commit and security disposition before publication")
        metadata[name] = values[0].strip().strip("`")
    try:
        date.fromisoformat(metadata["Release date"])
    except ValueError:
        raise ValueError("release notes require a valid release date") from None
    if metadata["Release date"] != release_date:
        raise ValueError("release note date must match the dated CHANGELOG heading")
    if re.fullmatch(r"[0-9a-f]{40}", metadata["Source commit"]) is None:
        raise ValueError("release notes require the full reviewed source commit")
    if re.match(r"(?:pending|unknown|unavailable|not finalized|not yet)(?:\b|$)", metadata["Security disposition"], re.IGNORECASE):
        raise ValueError("release notes require a finalized security disposition")
    facts = {}
    for line in body.splitlines():
        if not line.strip():
            continue
        row = re.fullmatch(r"- ([A-Za-z0-9 -]+): (.+)", line)
        if row is None or row[1] not in POST_PUBLICATION_FIELDS or row[1] in facts:
            raise ValueError("post-publication section allows only the six named build facts")
        facts[row[1]] = row[2].strip().strip("`")
    if set(facts) != set(POST_PUBLICATION_FIELDS):
        raise ValueError("post-publication section requires four image digests and two tag workflow URLs")
    for name, value in facts.items():
        if not published and value == "<<TBD: " + name + ">>":
            continue
        if pending(value):
            raise ValueError("post-publication facts are incomplete or contain a misplaced placeholder")
        if name.endswith("digest"):
            if re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
                raise ValueError("published image digests must use sha256 and 64 lowercase hex characters")
        else:
            url = urlsplit(value)
            if (url.scheme != "https" or url.netloc != "github.com" or url.query or url.fragment
                    or re.fullmatch(r"/[^/]+/[^/]+/actions/runs/[1-9][0-9]*(?:/attempts/[1-9][0-9]*)?", url.path) is None):
                raise ValueError("published tag workflow URLs must be HTTPS github.com Actions run URLs")


def main(*, release: bool = False, verify_published: bool = False) -> int:
    release = release or verify_published
    changelog = read("CHANGELOG.md")
    headings = re.findall(
        r"^## \[(\d+\.\d+\.\d+)\] - (Unreleased|\d{4}-\d{2}-\d{2})[ \t]*$",
        changelog, flags=re.MULTILINE,
    )
    if not headings:
        print("release-docs: CHANGELOG.md has no versioned release", file=sys.stderr)
        return 1
    candidates = [version for version, date in headings if date == "Unreleased"]
    if candidates and (len(candidates) != 1 or candidates[0] != source_version() or headings[0][0] != candidates[0]):
        print("release-docs: an Unreleased candidate must uniquely match the source version", file=sys.stderr)
        return 1
    if release and (candidates or unreleased_has_content(changelog)):
        print("release-docs: publication requires a dated release and no unreleased changes", file=sys.stderr)
        return 1
    releases = [version for version, _ in headings]
    latest = releases[0]
    if release:
        if pending(release_section(changelog, latest)):
            print("release-docs: the current CHANGELOG release section still contains pending facts", file=sys.stderr)
            return 1
        notes = ROOT / "docs" / "releases" / f"v{latest}.md"
        if not notes.is_file():
            print("release-docs: current release notes are missing", file=sys.stderr)
            return 1
        try:
            with notes.open("rb") as stream:
                raw_notes = stream.read(65537)
            if len(raw_notes) > 65536:
                raise ValueError("release notes exceed the supported size")
            publication_notes(raw_notes.decode("utf-8"), headings[0][1], published=verify_published)
        except ValueError as error:
            print(f"release-docs: {error}", file=sys.stderr)
            return 1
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
        # First-hop instructions bootstrap the pinned target CLI; an older
        # installed CLI must not be presented as an equivalent direct route.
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
    actual_version = source_version()
    if actual_version != latest:
        failures.append(f"admin_ui/backend/main.py (src/__init__.py for imported metadata): OpenAPI release version must equal {latest!r}; resolved {actual_version!r}")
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
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--release", action="store_true", help="Require final pre-publication metadata; allow only named post-build facts to remain pending.")
    modes.add_argument("--verify-published", action="store_true", help="Also require final GHCR index digests and GitHub tag-workflow URLs.")
    arguments = parser.parse_args()
    raise SystemExit(main(release=arguments.release, verify_published=arguments.verify_published))
