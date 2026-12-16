"""Display-only observations. None of these are job control or rollback authority."""
import json
import os
import re
import stat
import subprocess
from datetime import datetime
from pathlib import Path


def admin_build():
    # This descriptor lives in the running image, outside the mounted checkout.
    from services import upgrade_prep_gate
    try:
        identity = upgrade_prep_gate.tool_identity()
    except (ImportError, RuntimeError, OSError, ValueError):
        return None
    if identity:
        return {"version": identity["release"], "head_sha": identity["commit"]}
    return None


def checkout(root, head):
    """Only label a checkout with a tag that points at this exact commit."""
    local = dict(branch="unknown", head_sha="unknown", describe="unknown")
    if not isinstance(head, str) or not re.fullmatch("[0-9a-f]{40}", head):
        return local
    local.update(head_sha=head, describe=head[:12])
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    for key, args in (
        ("branch", ["rev-parse", "--abbrev-ref", "HEAD"]),
        ("deployed_tag", ["describe", "--tags", "--exact-match", "--match", "v[0-9]*", head]),
    ):
        try:
            result = subprocess.run(
                ["git", "-c", f"safe.directory={root}", "-C", root, *args],
                env=env, capture_output=True, text=True, timeout=1.5,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            continue
        value = result.stdout.strip()
        if result.returncode or not value:
            continue
        if key == "branch":
            local[key] = "detached" if value == "HEAD" else value
        elif re.fullmatch(r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?", value):
            local[key] = local["describe"] = value
    return local


def cli_history(root, limit):
    """Read CLI results outside the web job spool. Never return arbitrary file fields."""
    items = []
    folder = Path(root) / ".ava-update-history"
    if folder.is_symlink():
        return []
    for path in folder.glob("cli-*.json"):
        if not re.fullmatch(r"cli-[0-9a-f]{32}", path.stem):
            continue
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                raw = stream.read(2049)
            if len(raw) > 2048:
                continue
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get("job_id") != path.stem
                    or value.get("origin") != "cli" or value.get("type") != "update"
                    or value.get("status") not in ("success", "failed", "checks_skipped")
                    or not all(re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", value[k]) for k in ("from_sha", "to_sha"))):
                continue
            times = [datetime.fromisoformat(value[k].replace("Z", "+00:00"))
                     for k in ("started_at", "finished_at")]
            if not all(t.tzinfo for t in times):
                continue
            item = {k: value[k] for k in ("job_id", "origin", "type", "status", "started_at",
                                          "finished_at", "from_sha", "to_sha")}
            item["private_backup"] = value.get("private_backup") is True
            if re.fullmatch(r"main|v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", value.get("ref", "")):
                item["ref"] = value["ref"]
            items.append((times[-1].timestamp(), item))
        except (KeyError, TypeError, ValueError, OSError, AttributeError, OverflowError, RecursionError):
            continue
    items.sort(key=lambda entry: entry[0], reverse=True)
    return [item for _, item in items[:limit]]
