"""Compare dependency data from fixed GitHub revisions without installing PR content."""

import base64
from collections import Counter
import json
import re

from scripts.root_test_requirements import MANIFESTS, entries, union

PACKAGE = "admin_ui/frontend/package.json"
LOCK = "admin_ui/frontend/package-lock.json"
PIP = {*MANIFESTS, "local_ai_server/requirements.txt", "local_ai_server/requirements-base.txt",
       "admin_ui/backend/tests/requirements-mcp.txt", "ava_bot/requirements.txt",
       "ava_bot/harness/requirements.txt", "tests/agent_evals/requirements.txt"}


def manifest(api, path, revision):
    data = api(f"contents/{path}?ref={revision}")
    if data["type"] != "file" or data["encoding"] != "base64" or data["size"] > 1_000_000:
        raise ValueError("Unsupported manifest")
    return base64.b64decode(data["content"]).decode()


def direct(path, content):
    if path == PACKAGE:
        data = json.loads(content)
        return {f"{section}/{key}": value for section in ("dependencies", "devDependencies")
                for key, value in data.get(section, {}).items()}
    result = {}
    for name, line in entries(content):
        if name in result:
            raise ValueError("Multiple constraints require manual review")
        result[name] = line
    return result


def safe(value):
    # Limit display to short package specs and check names. Exclude URL requirements.
    if not isinstance(value, str) or not re.fullmatch(r"[@a-zA-Z0-9_./+~=^,<>\[\] -]{1,100}", value):
        return "(inspect diff)"
    return value


def check_name(value):
    return value if re.fullmatch(r"[a-zA-Z0-9_. /(),-]{1,120}", value) else "(other check)"


def lock_changes(before, after):
    old, new = (json.loads(s)["packages"] for s in (before, after))
    changed = [k for k in old.keys() | new.keys() if k and old.get(k) != new.get(k)]
    versions = sum(old.get(k, {}).get("version") != new.get(k, {}).get("version") for k in changed)
    missing = sum(k in new and not new[k].get("integrity") for k in changed)
    return f"lock entries changed {len(changed)}, version/add/remove {versions}, missing integrity {missing}"


def compare(api, current, pr):
    """Compare the PR delta against current main, never the entire stale branch."""
    head = pr["headRefOid"]
    diff = api(f"compare/{pr['baseRefOid']}...{head}")
    ancestor = diff["merge_base_commit"]["sha"]
    files = diff["files"]
    if not files or len(files) != pr["changedFiles"] or len(files) >= 300:
        return "blocked", ["incomplete comparison"], set()

    notes, packages = [], set()
    manifests = {path: current(path) for path in MANIFESTS}
    review = False
    identical = True
    conflicting_base = False
    for item in files:
        path = item["filename"]
        if item["status"] != "modified" or path not in PIP | {PACKAGE, LOCK}:
            notes.append("review workflow permissions and artifacts" if path.startswith(".github/workflows/")
                         else "inspect additional files")
            review = True
            continue
        before = manifest(api, path, ancestor)
        after = manifest(api, path, head)
        now = current(path)
        identical &= now == after
        if now != before and now != after:
            notes.append(f"{path} diverged on main")
            review = True
        if path == LOCK:
            notes.append(lock_changes(before, after))
            continue
        old, new, live = (direct(path, s) for s in (before, after, now))
        changes = []
        for name in sorted(old.keys() | new.keys()):
            if old.get(name) == new.get(name):
                continue
            if live.get(name) not in (old.get(name), new.get(name)):
                conflicting_base = True
            packages.add(name)
            target = safe(new.get(name, "removed"))
            base = safe(live.get(name, "absent"))
            changes.append(f"{safe(name)} {base} → {target}" if path == PACKAGE else f"{base} → {target}")
            if name in new:
                live[name] = new[name]
            else:
                live.pop(name, None)
        if path in MANIFESTS:
            manifests[path] = "\n".join(live.values())
        notes.append(f"{path} " + (", ".join(changes) or "inspect non-version changes"))
    if "piper-tts" in packages:
        notes.append("owner license hold, check both Dockerfiles")
        return "owner decision", notes, packages
    if conflicting_base:
        return "manual comparison", notes + ["changed dependency diverged on main"], packages
    try:
        union(manifests)
    except ValueError as exc:
        return "needs paired fix", notes + [str(exc).replace("|", "and")], packages
    if review:
        return "manual comparison", notes, packages
    if identical:
        return "possible duplicate", notes, packages
    return "verify resolution", notes, packages


def queue(api, current, prs, main, url):
    lines = [
        "## Dependency decisions",
        f"Review [tracker #220]({url}/issues/220) before any disposition. Compare current main → proposed.",
        "Gate observations can include prior runs. No approval, installation or compatibility claim.",
        "Check Python 3.11 root/dev/Admin and each runtime separately. Use Node 22 and a frozen frontend install.",
        "Review licenses, native wheels, model pins and workflow permissions as applicable.",
        "",
    ]
    overlap = Counter()
    for pr in prs:
        number = pr["number"]
        gates = sorted({c.get("conclusion") or "pending" for c in pr["statusCheckRollup"]
                        if c.get("name") == "PR gate"})
        status = ", ".join(gates) or "missing"
        failures = sorted({check_name(c["name"]) for c in pr["statusCheckRollup"]
                           if c.get("name") and c.get("conclusion") == "FAILURE"})
        base = pr["baseRefOid"]
        stale = base != main or pr["baseRefName"] != "main"
        try:
            decision, notes, packages = compare(api, current, pr)
        except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            decision, notes, packages = "blocked", ["manifest comparison unavailable"], set()
        overlap.update(packages)
        if failures:
            notes.insert(0, "observed failures — " + ", ".join(failures))
        if stale or pr["isDraft"] or gates != ["SUCCESS"] or failures:
            notes.insert(0, "hold for current-base final checks")
        lines.extend([
            f"### [#{number}]({url}/pull/{number}) · {decision}",
            f"Opened {pr['createdAt'][:10]} · base {base} · head {pr['headRefOid']} · PR gate {status}",
            "",
            *[f"- {note}" for note in notes],
            "",
        ])
    repeats = [safe(k) for k, n in sorted(overlap.items()) if n > 1]
    lines.append("Overlapping direct updates across PRs — " + (", ".join(repeats) or "none observed"))
    return lines
