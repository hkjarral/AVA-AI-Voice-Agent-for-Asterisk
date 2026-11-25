"""Exact failed-image-build retry binding; no effects or network access."""

import hashlib
import json
import os
from pathlib import Path
import stat
import re
from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Refusal(ValueError):
    pass


class RetryBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    target_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    checkout_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    pending_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    services_rebuild: list[Literal["ai_engine", "admin_ui", "local_ai_server"]] = Field(
        min_length=1, max_length=3
    )
    services_restart: list[Literal["ai_engine", "admin_ui", "local_ai_server"]] = Field(
        max_length=3
    )


def _read(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            item = os.fstat(stream.fileno())
            if not stat.S_ISREG(item.st_mode) or item.st_size > limit:
                raise Refusal("Build retry evidence is unavailable or too large.")
            raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise Refusal("Build retry evidence exceeds its limit.")
            return raw, json.loads(raw)
    except (OSError, ValueError) as e:
        raise Refusal(
            "Build retry evidence is unavailable. Use the normal update preview or inspect host recovery."
        ) from e


def validate(root, binding, head, *, current_job_id=None):
    root = Path(root)
    jobs = root / ".agent/updates/jobs"
    _, job = _read(jobs / (binding.source_job_id + ".json"), 256 * 1024)
    if not isinstance(job, dict):
        raise Refusal("The failed update record is malformed.")
    if (
        job.get("job_id") != binding.source_job_id
        or job.get("status") != "failed"
        or job.get("type") != "update"
    ):
        raise Refusal("Only the latest recorded failed update build can be retried.")
    evidence = job.get("build_failure")
    if not isinstance(evidence, dict):
        raise Refusal("This failure has no verified image-build evidence.")
    if any(
        evidence.get(key) is not True
        for key in ("old_services_healthy", "settings_match", "target_on_disk")
    ):
        raise Refusal(
            "The unchanged healthy installation was not verified. Build Retry is unavailable; inspect host recovery and the saved rollback source."
        )
    ancestor = job
    visited = {binding.source_job_id}
    failed_retries = 0
    while ancestor.get("retry") is not None:
        failed_retries += 1
        if failed_retries >= 3:
            raise Refusal(
                "Three failed build retries have been recorded. Stop retrying and inspect the update log; use Rollback only if its saved source is available."
            )
        try:
            prior = RetryBinding(**ancestor["retry"])
        except (ValueError, TypeError) as error:
            raise Refusal("The retry lineage cannot be verified.") from error
        if prior.source_job_id in visited or any(
            getattr(prior, key) != getattr(binding, key)
            for key in RetryBinding.model_fields
            if key != "source_job_id"
        ):
            raise Refusal("The retry lineage changed or is ambiguous.")
        visited.add(prior.source_job_id)
        _, ancestor = _read(jobs / (prior.source_job_id + ".json"), 256 * 1024)
        if (
            not isinstance(ancestor, dict)
            or ancestor.get("job_id") != prior.source_job_id
            or ancestor.get("status") != "failed"
            or ancestor.get("type") != "update"
        ):
            raise Refusal("The retry lineage is unavailable.")
        ancestor_evidence = ancestor.get("build_failure")
        if not isinstance(ancestor_evidence, dict) or any(
            ancestor_evidence.get(key) != getattr(binding, key)
            for key in RetryBinding.model_fields
            if key != "source_job_id"
        ):
            raise Refusal("The prior failed-build evidence changed.")
    expected = {
        key: evidence.get(key)
        for key in RetryBinding.model_fields
        if key != "source_job_id"
    }
    expected["source_job_id"] = binding.source_job_id
    if binding.model_dump() != expected:
        raise Refusal("The reviewed failed-build evidence changed. Review it again.")
    if head != binding.checkout_sha or binding.checkout_sha != binding.target_sha:
        raise Refusal(
            "The checkout no longer matches the failed build target. Use the normal update preview."
        )
    raw, pending = _read(jobs.parent / "pending-docker.json", 16384)
    if (
        not isinstance(pending, dict)
        or not re.fullmatch(r"[0-9a-f]{40}", str(pending.get("base_sha", "")))
        or (
            pending.get("checkout_sha")
            and not re.fullmatch(r"[0-9a-f]{40}", str(pending["checkout_sha"]))
        )
    ):
        raise Refusal("The pending build journal has no verified source identity.")
    if (
        hashlib.sha256(raw).hexdigest() != binding.pending_sha256
        or pending.get("version") != 1
        or pending.get("target_sha") != binding.target_sha
        or pending.get("rebuild") != binding.services_rebuild
        or pending.get("restart") != binding.services_restart
    ):
        raise Refusal(
            "The pending build journal was completed or superseded. Review the current update instead."
        )
    if (
        len(set(binding.services_rebuild)) != len(binding.services_rebuild)
        or len(set(binding.services_restart)) != len(binding.services_restart)
        or set(binding.services_rebuild) & set(binding.services_restart)
    ):
        raise Refusal("The recorded build components are ambiguous.")
    if (job.get("plan") or {}).get("new_sha") != binding.target_sha:
        raise Refusal("The failed update plan does not prove this exact target.")
    if not isinstance(job.get("started_at"), str):
        raise Refusal("The failed update chronology is unavailable.")
    try:
        source_time = datetime.fromisoformat(job["started_at"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        raise Refusal("The failed update chronology is unavailable.")
    if source_time.tzinfo is None:
        raise Refusal("The failed update chronology is unavailable.")
    own_found = current_job_id is None
    count = 0
    try:
        with os.scandir(jobs) as entries:
            for entry in entries:
                count += 1
                if not entry.name.endswith(".json"):
                    if count > 1000:
                        raise Refusal("Update history exceeds the bounded retry check.")
                    continue
                if count > 1000:
                    raise Refusal(
                        "Update history exceeds the bounded retry check. Use host recovery."
                    )
                if entry.name == binding.source_job_id + ".json":
                    continue
                _, other = _read(Path(entry.path), 256 * 1024)
                if not isinstance(other, dict):
                    raise Refusal("Update history is malformed.")
                if entry.name == str(current_job_id) + ".json":
                    if other.get("retry") != binding.model_dump() or other.get(
                        "status"
                    ) not in {"starting", "running"}:
                        raise Refusal(
                            "The retry job no longer matches its reservation."
                        )
                    own_found = True
                    continue
                if not isinstance(other.get("started_at"), str):
                    raise Refusal("Update history chronology is unavailable.")
                try:
                    when = datetime.fromisoformat(
                        other["started_at"].replace("Z", "+00:00")
                    )
                except (KeyError, TypeError, ValueError):
                    raise Refusal("Update history chronology is unavailable.")
                if when.tzinfo is None:
                    raise Refusal("Update history chronology is unavailable.")
                if when >= source_time:
                    raise Refusal(
                        "Another update or rollback superseded this failed build."
                    )
    except OSError as e:
        raise Refusal("Update history cannot be verified.") from e
    if not own_found:
        raise Refusal("The retry reservation is unavailable.")
    return job


def availability(root, job_id, head):
    try:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise Refusal("Invalid job identifier")
        _, job = _read(
            Path(root) / ".agent/updates/jobs" / (job_id + ".json"), 256 * 1024
        )
        if not isinstance(job, dict):
            raise Refusal("Malformed update record")
        evidence = job.get("build_failure") or {}
        if not isinstance(evidence, dict):
            raise Refusal("Malformed build evidence")
        binding = RetryBinding(
            source_job_id=job_id,
            **{
                k: evidence.get(k)
                for k in RetryBinding.model_fields
                if k != "source_job_id"
            }
        )
        validate(root, binding, head)
        return {"available": True, "reason": None, "binding": binding.model_dump()}
    except Refusal as error:
        return {"available": False, "reason": str(error), "binding": None}
    except (ValueError, TypeError):
        return {
            "available": False,
            "reason": "This is not the latest verifiable failed build for the current checkout and pending journal. Use the normal update preview or host recovery.",
            "binding": None,
        }


def require_remote_target(root, ref, target):
    import subprocess

    tag = re.fullmatch(r"v?(\d+\.\d+\.\d+)", ref)
    full = "refs/tags/v" + tag.group(1) if tag else "refs/heads/" + ref
    if not tag:
        try:
            branch = subprocess.run(
                [
                    "git",
                    "-c",
                    "safe.directory=" + str(root),
                    "-C",
                    str(root),
                    "rev-parse",
                    "--abbrev-ref",
                    "HEAD",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if branch.returncode or branch.stdout.strip() != ref:
                raise Refusal(
                    "The checkout branch changed after the failed build. Use a new normal update preview."
                )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Refusal(
                "The checkout branch cannot be verified. Use host recovery."
            ) from e
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "safe.directory=" + str(root),
                "-C",
                str(root),
                "ls-remote",
                "--exit-code",
                "origin",
                full,
                full + "^{}",
            ],
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            text=True,
            timeout=15,
        )
        lines = [line.split() for line in result.stdout.splitlines()]
        if (
            result.returncode
            or not 1 <= len(lines) <= 2
            or any(
                len(x) != 2
                or x[1] not in {full, full + "^{}"}
                or not re.fullmatch("[0-9a-f]{40}", x[0])
                for x in lines
            )
        ):
            raise Refusal(
                "The current update target cannot be verified. Check the Git connection, then review again."
            )
        refs = {name: sha for sha, name in lines}
        if refs.get(full + "^{}", refs.get(full)) != target:
            raise Refusal(
                "The requested ref moved after this build failed. Use a new normal update preview."
            )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refusal(
            "The current update target cannot be verified. Check the Git connection, then review again."
        ) from e


def validate_plan(binding, plan):
    if (
        plan.get("new_sha") != binding.target_sha
        or plan.get("old_sha") != binding.checkout_sha
        or plan.get("services_rebuild") != binding.services_rebuild
        or plan.get("services_restart") != binding.services_restart
        or plan.get("dirty") is not False
        or plan.get("would_checkout") is True
    ):
        raise Refusal(
            "The current preview differs from the failed build. Use a new normal update preview."
        )
    if (
        plan.get("active_calls_reachable") is not True
        or type(plan.get("active_calls")) is not int
        or plan["active_calls"] != 0
    ):
        raise Refusal(
            "Retry requires a reachable engine reporting zero active calls. Wait for calls to finish, or check the engine connection on Home, then review again."
        )
