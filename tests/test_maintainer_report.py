"""Offline evidence checks. No GitHub credentials, external commands or package installs."""

import base64
import json

import pytest

from scripts import dependency_review as deps
from scripts import maintainer_report as report
from scripts.root_test_requirements import MANIFESTS, TEST_OVERRIDES


def pull():
    return {"number": 7, "baseRefName": "main", "baseRefOid": "base", "headRefOid": "head",
            "changedFiles": 1, "createdAt": "2026-01-01", "isDraft": False,
            "statusCheckRollup": [{"name": "PR gate", "conclusion": "SUCCESS"}]}


def batch(old, new, live, *, pr=None):
    root, dev, admin = MANIFESTS
    fixed = "\n".join(pair[0] for pair in TEST_OVERRIDES.values()) + "\n"
    inputs = {root: fixed + live, dev: "client==2", admin: "\n".join(p[1] for p in TEST_OVERRIDES.values())}

    def api(path):
        if path == "compare/base...head":
            return {"merge_base_commit": {"sha": "fork"},
                    "files": [{"filename": root, "status": "modified"}]}
        assert path in ("contents/requirements.txt?ref=fork", "contents/requirements.txt?ref=head")
        data = (fixed + (new if path.endswith("head") else old)).encode()
        return {"type": "file", "encoding": "base64", "content": base64.b64encode(data), "size": len(data)}

    return "\n".join(deps.queue(api, inputs.__getitem__, [pr or pull()], "main", report.URL))


def test_only_apply_the_proposed_changes_to_current_main():
    result = batch("client==1\nlib==1", "client==1\nlib==2", "client==2\nlib==1")
    assert "lib==1 → lib==2" in result and "needs paired fix" not in result
    assert "hold for current-base" in result
    assert "diverged" in batch("lib==1", "lib==2", "lib==3")


def test_conflicting_update_and_owner_hold_survive_green_gate():
    assert "needs paired fix" in batch("client==2", "client==3", "client==2")
    assert "owner decision" in batch("piper-tts==1", "piper-tts==2", "piper-tts==1")
    assert "possible duplicate" in batch("lib==1", "lib==2", "lib==2")


def test_incomplete_comparison_and_untrusted_values():
    assert "blocked" in batch("a", "b", "a", pr={**pull(), "changedFiles": 2})
    assert "injected" not in batch("tool==1", "tool @ https://injected.invalid/pkg", "tool==1")
    assert "blocked" in batch("tool==1", "-r injected.txt", "tool==1")


def test_lockfile_delta_counts_transitive_entries_and_missing_integrity():
    before = {"packages": {"": {}, "node_modules/a": {"version": "1", "integrity": "old"}}}
    after = {"packages": {"": {"name": "x"}, "node_modules/a": {"version": "1", "integrity": "new"},
                          "node_modules/a/node_modules/b": {"version": "2"}}}
    assert deps.lock_changes(json.dumps(before), json.dumps(after)) == (
        "lock entries changed 2, version/add/remove 1, missing integrity 1"
    )


def test_queue_revision_change_invalidates_report(monkeypatch):
    snapshots = iter([[], [pull()]])
    monkeypatch.setattr(report, "run", lambda *a: json.dumps(next(snapshots)))
    with pytest.raises(RuntimeError, match="changed during"):
        report.dependencies("main")


@pytest.mark.parametrize("payload,expected", [
    ([[]], "Zero open"), ([], "BLOCKED"), ({"message": "permission denied"}, "BLOCKED"),
    ([[], [{"number": 5, "security_advisory": {"severity": "critical"}}]], "BLOCKED"),
])
def test_security_does_not_infer_no_alerts_from_unavailable_results(monkeypatch, payload, expected):
    monkeypatch.setattr(report, "run", lambda *args: json.dumps(payload))
    assert report.security().startswith(expected)


def test_job_results_include_skips_missing_work_and_attempt(monkeypatch):
    run = {"head_sha": "abc", "event": "push", "run_attempt": 2, "id": 11, "name": "CI",
           "conclusion": "success"}
    data = {"actions/runs?head_sha=abc&event=push&per_page=100": {"total_count": 1, "workflow_runs": [run]},
            "actions/runs/11/attempts/2/jobs?per_page=100": {
                "total_count": 1, "jobs": [{"name": "build (cli)", "conclusion": "skipped", "head_sha": "abc"}]}}
    monkeypatch.setattr(report, "api", data.__getitem__)
    text = "\n".join(report.evidence("abc"))
    assert "attempt 2" in text and "build (cli) skipped" in text and "Trivy — no matching" in text
    run["head_sha"] = "stale"
    with pytest.raises(RuntimeError, match="Wrong workflow"):
        report.evidence("abc")


def test_preview_is_read_only_and_excludes_migration_policy():
    originals = {path: (report.ROOT / path).read_bytes() for path in report.REFERENCES}
    rows, patch = report.proposal("99.99.99")
    assert "admin_ui/backend/main.py" in originals
    assert len(rows) == len(originals) and all("mismatch" in row for row in rows)
    assert sum("99.99.99" in line for line in patch) == len(rows)
    assert "min_source_version" not in "\n".join(patch)
    assert all((report.ROOT / path).read_bytes() == content for path, content in originals.items())


@pytest.mark.parametrize("target", ["--help", "9.1.2/../../file", "8.0.0"])
def test_bad_release_arguments_stop_before_git(target):
    with pytest.raises(ValueError):
        report.release("sha", target, "8.0.0")


def test_rehearsal_keeps_previous_release_and_unpublished_target_separate(monkeypatch):
    def invoke(*args):
        if "--release" in args:
            raise RuntimeError("not dated")
        if "rev-parse" in args:
            return "previous"
        if "log" in args:
            return "Test change (#123)"
        return ""

    monkeypatch.setattr(report, "run", invoke)
    monkeypatch.setattr(report, "evidence", lambda head: ["CI success"])
    text = "\n".join(report.release("abc", "99.99.99", "1.0.0"))
    for required in ("HOLD", "CI success", "[#123]", "Release docs default on checkout | passed",
                     "Release docs --release on checkout | BLOCKED", "Target matrix | missing",
                     "Target notes | missing", "No runtime evidence imported"):
        assert required in text


def test_release_refuses_dirty_checkout_before_reporting(monkeypatch):
    monkeypatch.setattr(report.sys, "argv", ["report", "release", "--target", "8.0.1", "--previous", "8.0.0"])
    monkeypatch.setattr(report, "security", lambda: "unknown")
    monkeypatch.setattr(report, "api", lambda path: {"sha": "abc"})
    monkeypatch.setattr(report, "run", lambda *args: "dirty" if "status" in args else "abc")
    with pytest.raises(RuntimeError, match="clean checkout"):
        report.main()
