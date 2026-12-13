"""Local read-only evidence for a dependency batch or a release rehearsal."""

import argparse
from datetime import datetime, timezone
import difflib
import json
from pathlib import Path
import re
import subprocess
import sys

from scripts import check_release_docs, dependency_review

ROOT = Path(__file__).resolve().parents[1]
REPO = "hkjarral/AVA-AI-Voice-Agent-for-Asterisk"
URL = "https://github.com/" + REPO
VERSION = r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"


def run(*args):
    try:
        return subprocess.run(args, cwd=ROOT, text=True, capture_output=True, check=True,
                              timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(f"{args[0]} read failed") from None


def api(path):
    return json.loads(run("gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"))


def security():
    try:
        pages = json.loads(run("gh", "api", "--hostname", "github.com", "--paginate", "--slurp",
                               f"repos/{REPO}/dependabot/alerts?state=open&per_page=100"))
        if not pages or not all(isinstance(page, list) for page in pages):
            raise ValueError
        alerts = [alert for page in pages for alert in page]
        reasons = [f"[#{int(a['number'])}]({URL}/security/dependabot/{int(a['number'])}) "
                   + a["security_advisory"]["severity"] for a in alerts]
    except (RuntimeError, KeyError, TypeError, ValueError):
        return "BLOCKED — alert inventory unavailable. Obtain a current security disposition."
    if reasons:
        return "BLOCKED — review open alerts and any expiring exceptions. " + ", ".join(reasons)
    return "Zero open Dependabot alerts observed. Review dismissals and owner exceptions separately."


def dependencies(main):
    fields = "number,baseRefOid,baseRefName,headRefOid,isDraft,changedFiles,createdAt,statusCheckRollup"

    def batch():
        return json.loads(run("gh", "pr", "list", "--repo", "github.com/" + REPO,
                              "--state", "open", "--author", "app/dependabot", "--limit", "101",
                              "--json", fields))

    def revisions(items):
        return {p["number"]: (p["baseRefOid"], p["headRefOid"]) for p in items}

    prs = batch()
    if len(prs) > 100:
        raise RuntimeError("Queue exceeds the supported batch size")
    # Read the current upstream tree independently of local development changes.
    cache = {}

    def current(path):
        if path not in cache:
            cache[path] = run("git", "show", f"{main}:{path}")
        return cache[path]

    lines = dependency_review.queue(api, current, prs, main, URL)
    if revisions(prs) != revisions(batch()) or api("commits/main")["sha"] != main:
        raise RuntimeError("Main or PR revisions changed during collection. Refresh the batch.")
    return [f"Open Dependabot PRs — {len(prs)}", "", *lines]


def evidence(head):
    """Only report push runs and jobs observed for this SHA. Preserve skips and repeats."""
    data = api(f"actions/runs?head_sha={head}&event=push&per_page=100")
    runs = data["workflow_runs"]
    if len(runs) != data["total_count"]:
        raise RuntimeError("Incomplete workflow inventory")
    rows = []
    observed = set()
    for workflow in runs:
        if workflow["head_sha"] != head or workflow["event"] != "push":
            raise RuntimeError("Wrong workflow revision")
        run_id = int(workflow["id"])
        attempt = int(workflow["run_attempt"])
        data = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        jobs = data["jobs"]
        if len(jobs) != data["total_count"]:
            raise RuntimeError("Incomplete job inventory")
        name = dependency_review.check_name(workflow["name"])
        observed.add(name)
        result = workflow["conclusion"] or workflow["status"]
        if any(job["head_sha"] != head for job in jobs):
            raise RuntimeError("Wrong job revision")
        details = ", ".join(dependency_review.check_name(job["name"]) + " " +
                            (job["conclusion"] or job["status"]) for job in jobs)
        rows.append(f"- [{name}]({URL}/actions/runs/{run_id}) attempt {attempt} — {result}. "
                    + (details or "No job results."))
    for name in ("CI", "CodeQL", "Trivy"):
        if name not in observed:
            rows.append(f"- {name} — no matching push evidence")
    return rows


# Deliberately exclude source floors, test expectations, dates and migration policy.
REFERENCES = {
    "admin_ui/backend/main.py": r'^\s*version="(' + VERSION + r')",$',
    "src/__init__.py": r'^__version__ = "(' + VERSION + r')"$',
    "cli/cmd/agent/main.go": r'^\s*version\s*=\s*"(' + VERSION + r')-dev"',
    "Makefile": r'^VERSION \?=.*echo "(' + VERSION + r')-dev"',
    "scripts/update-recover.sh": r'^\s*AAVA_RECOVERY_REF=v(' + VERSION + r')$',
    "updater/upgrade-readiness.json": r'^\s*"target_version": "(' + VERSION + r')"',
}


def proposal(target):
    rows, patch = [], []
    for path, pattern in REFERENCES.items():
        source = (ROOT / path).read_text()
        matches = list(re.finditer(pattern, source, re.MULTILINE))
        if len(matches) != 1:
            rows.append(f"| {path} | BLOCKED, missing or ambiguous |")
            continue
        match = matches[0]
        status = "matches" if match[1] == target else "mismatch"
        rows.append(f"| {path} | {match[1]} ({status}) |")
        updated = source[:match.start(1)] + target + source[match.end(1):]
        patch.extend(difflib.unified_diff(source.splitlines(), updated.splitlines(),
                                          "a/" + path, "b/" + path, n=0, lineterm=""))
    return rows, patch


def release(head, target, previous):
    if not all(re.fullmatch(VERSION, v, re.ASCII) for v in (target, previous)):
        raise ValueError("Use numeric X.Y.Z versions")
    if tuple(map(int, previous.split("."))) >= tuple(map(int, target.split("."))):
        raise ValueError("Previous version must precede target")
    tag = "refs/tags/v" + previous
    prior = run("git", "rev-parse", "--verify", tag + "^{commit}").strip()
    run("git", "merge-base", "--is-ancestor", prior, head)
    log = run("git", "log", "--first-parent", "--format=%s", f"{prior}..{head}").splitlines()
    prs = [m[1] for line in log if (m := re.search(r"\(#(\d+)\)$", line))]
    linked = ", ".join(f"[#{n}]({URL}/pull/{n})" for n in prs)
    facts = json.loads((ROOT / "updater/upgrade-readiness.json").read_text())
    versions, patch = proposal(target)
    matrix = f"docs/baselines/golden/v{target}-validation-matrix.md"
    notes = f"docs/releases/v{target}.md"

    def document(path):
        if not run("git", "ls-tree", "--name-only", head, "--", path).strip():
            return "missing"
        return f"[present, verify revision]({URL}/blob/{head}/{path})"

    rows = []
    for flag in ([], ["--release"]):
        try:
            run(sys.executable, "scripts/check_release_docs.py", *flag)
            result = "passed"
        except RuntimeError:
            result = "BLOCKED, rerun for diagnostics"
        rows.append(f"| Release docs {' '.join(flag) or 'default'} on checkout | {result} |")
    changelog = (ROOT / "CHANGELOG.md").read_text()
    notes_source = check_release_docs.release_section(changelog, target)
    if not notes_source.strip():
        notes_source = check_release_docs.release_section(changelog, "Unreleased")
    dated = re.findall(r"^## \[" + re.escape(target) + r"\] - (\d{4}-\d\d-\d\d)$", changelog, re.M)
    return [
        f"## Rehearsal for v{target} — HOLD",
        f"Compared with [v{previous}]({URL}/compare/{prior}...{head}) at {prior}, a local ancestor.",
        f"First-parent commits {len(log)}. PR references from squash subjects — {linked or 'none'}.",
        "Use the changelog and these PRs to draft notes. Review attribution, migration and limitations.",
        "", "### Exact push observations", "", *evidence(head), "",
        "### Mandatory evidence", "", "| Item | Observed |", "|---|---|", *versions, *rows,
        f"| Target changelog date | {dated[0] if len(dated) == 1 else 'missing or ambiguous'} |",
        f"| Unreleased content | {check_release_docs.unreleased_has_content(changelog)} |",
        f"| Target notes | {document(notes)} |", f"| Target matrix | {document(matrix)} |",
        f"| Minimum source / CLI | {facts['min_source_version']} / {facts['cli_min_version']} |",
        f"| Account migration | {facts['account_migration']['state']} |", "",
        "Verify public tag ancestry, reviewed PR and merge tree, required checks, scans and exact-candidate "
        "real calls against the checklist. No runtime evidence imported.",
        "", "### Conditional checks and owner decisions", "",
        "Installation, supported upgrades, actual restore, provider and GPU qualifications require separate "
        "evidence where applicable. CI success grants no waiver.",
        "Tagging, assets, image digests, optional Bot outcome and installed readback are unverified here. "
        "Owner release decision outstanding.",
        "", "### Draft notes from the target or Unreleased section", "",
        notes_source.strip() or "No draft text found.", "", "### Advisory version preview", "",
        "No files changed. Review each edit and update independent expectations and dates separately.",
        "", "~~~diff", *patch, "~~~",
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("dependencies")
    rehearsal = commands.add_parser("release")
    rehearsal.add_argument("--target", required=True)
    rehearsal.add_argument("--previous", required=True)
    args = parser.parse_args()
    head = run("git", "rev-parse", "HEAD").strip()
    main_sha = api("commits/main")["sha"]
    report = [f"# Maintainer report · {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
              "", f"Upstream main {main_sha}. Read-only snapshot. Recheck before acting.", "", security(), ""]
    if args.mode == "dependencies":
        report.extend(dependencies(main_sha))
    else:
        def clean():
            if run("git", "status", "--porcelain") or run("git", "rev-parse", "HEAD").strip() != head:
                raise RuntimeError("A stable clean checkout is required for a release rehearsal")

        clean()
        report.append(f"Local candidate {head} · tree " + run("git", "rev-parse", "HEAD^{tree}").strip())
        report.extend(release(head, args.target, args.previous))
        clean()
    print("\n".join(report))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError, TypeError) as error:
        raise SystemExit("Incomplete report. Check inputs, repository history and GitHub read access. "
                         + (str(error) if isinstance(error, RuntimeError) else "")) from None
