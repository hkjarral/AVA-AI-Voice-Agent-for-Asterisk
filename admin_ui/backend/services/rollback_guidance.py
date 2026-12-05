"""Plain rollback guidance from bounded, dated local job metadata; no authority."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat


def date(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except ValueError:
        return None


def newest_update(root=None, jobs=None):
    try:
        if jobs is None:
            jobs = []
            total_bytes = 0
            with os.scandir(Path(root) / ".agent/updates/jobs") as entries:
                for count, entry in enumerate(entries):
                    if count >= 1000:
                        return None
                    if not re.fullmatch(r"[0-9a-f]{32}\.json", entry.name):
                        continue
                    fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, "rb") as stream:
                        item = os.fstat(stream.fileno())
                        if not stat.S_ISREG(item.st_mode) or item.st_size > 256 * 1024:
                            return None
                        raw = stream.read(256 * 1024 + 1)
                    if len(raw) > 256 * 1024:
                        return None
                    total_bytes += len(raw)
                    if total_bytes > 4 * 1024 * 1024:
                        return None
                    parsed = json.loads(raw)
                    if (
                        not isinstance(parsed, dict)
                        or parsed.get("job_id") != entry.name[:-5]
                    ):
                        return None
                    jobs.append(parsed)
        selected = None
        for job in jobs:
            if not isinstance(job, dict):
                return None
            if job.get("type") not in (None, "update") or job.get(
                "rollback_from_job_id"
            ):
                continue
            identifier = job.get("job_id")
            when = date(job.get("started_at")) or date(job.get("finished_at"))
            if (
                not isinstance(identifier, str)
                or not re.fullmatch(r"[0-9a-f]{32}", identifier)
                or when is None
            ):
                return None
            if selected is None or when > selected["when"]:
                selected = {
                    "job_id": identifier,
                    "when": when,
                    "date": when.strftime("%Y-%m-%d %H:%M UTC"),
                }
            elif when == selected["when"] and identifier != selected["job_id"]:
                return None
        return selected
    except (OSError, ValueError, TypeError):
        return None


def refusal(job, kind, newest=None):
    identifier = job.get("job_id")
    identifier = (
        identifier
        if isinstance(identifier, str) and re.fullmatch(r"[0-9a-f]{32}", identifier)
        else "shown in Updates"
    )
    newer = newest if newest and newest["job_id"] != identifier else None
    previous = date(job.get("started_at")) or date(job.get("finished_at"))
    if kind == "head":
        text = "The restore stopped because AVA cannot verify the version now checked out. Keep calls stopped until recovery is verified."
    elif kind == "mismatch" and newer and previous and newer["when"] > previous:
        text = "This backup is from before a later update, so AVA will not restore it on top of the newer version."
    elif kind == "mismatch":
        text = "This backup no longer matches its saved version, so AVA will not restore it on top of the current version."
    else:
        text = "AVA cannot verify which version this backup belongs to, so it will not restore it."
    label = f" ({newer['date']}; job ID {newer['job_id']})" if newer else ""
    return (
        text
        + f"\n1. Open Updates and use Rollback on the newest update{label} if it is offered. If it is unavailable, do not choose an older backup instead.\n2. Keep this backup and contact support with job ID {identifier} if you need it."
    )


def main():
    import sys

    root, identifier, kind = sys.argv[1:4]
    job = {"job_id": identifier}
    if re.fullmatch(r"[0-9a-f]{32}", identifier):
        try:
            fd = os.open(
                Path(root) / ".agent/updates/jobs" / (identifier + ".json"),
                os.O_RDONLY | os.O_NOFOLLOW,
            )
            with os.fdopen(fd, "rb") as stream:
                item = os.fstat(stream.fileno())
                raw = (
                    stream.read(256 * 1024 + 1)
                    if stat.S_ISREG(item.st_mode) and item.st_size <= 256 * 1024
                    else b""
                )
            stored = json.loads(raw)
            if isinstance(stored, dict):
                job = {**stored, "job_id": identifier}
        except (OSError, ValueError, TypeError):
            pass
    print(refusal(job, kind, newest_update(root)))


if __name__ == "__main__":
    main()
