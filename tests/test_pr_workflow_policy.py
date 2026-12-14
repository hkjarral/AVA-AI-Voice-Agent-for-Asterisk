import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
CONCURRENT_WORKFLOWS = (
    "ci.yml",
    "codeql.yml",
    "block-dev-artifacts.yml",
    "catalog-url-check.yml",
    "trivy.yml",
    "local-ai-gpu-build.yml",
    "regression-hardening.yml",
)


def _load_yaml(path: Path) -> dict:
    # BaseLoader preserves GitHub's `on` key instead of treating it as a YAML
    # 1.1 boolean and is sufficient for these structural policy assertions.
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_pr_workflows_cancel_superseded_runs() -> None:
    workflows = ROOT / ".github" / "workflows"
    for filename in CONCURRENT_WORKFLOWS:
        workflow = _load_yaml(workflows / filename)
        concurrency = workflow["concurrency"]
        assert "github.event_name" in concurrency["group"]
        assert "github.event.pull_request.number || github.ref" in concurrency["group"]
        assert concurrency["cancel-in-progress"] == "true"


def test_ci_has_fast_draft_and_final_validation_gate() -> None:
    workflow = _load_yaml(ROOT / ".github" / "workflows" / "ci.yml")

    pull_request = workflow["on"]["pull_request"]
    assert "labeled" in pull_request["types"]
    assert "ready_for_review" in pull_request["types"]

    image_condition = workflow["jobs"]["image-size"]["if"]
    assert "full-ci" in image_condition
    assert "github.event.pull_request.draft == false" in image_condition
    assert "github.event.action != 'labeled'" not in image_condition

    gate = workflow["jobs"]["pr-gate"]
    assert gate["name"] == "PR gate"
    assert set(gate["needs"]) == {
        "changes",
        "docs-check",
        "build",
        "admin-backend-tests",
        "admin-frontend-tests",
        "image-size",
        "cli-cross-compile",
    }
    assert "full-ci" in gate["env"]["FINAL_VALIDATION_REQUIRED"]
    assert gate["env"]["CODE_CHANGED"] == "${{ needs.changes.outputs.code }}"

    # Docs-only changes skip the heavy jobs; the classifier and the release
    # documentation check run on every change.
    for job in ("build", "admin-backend-tests", "admin-frontend-tests", "image-size", "cli-cross-compile"):
        assert "changes" in workflow["jobs"][job]["needs"]
        assert "needs.changes.outputs.code == 'true'" in workflow["jobs"][job]["if"]
    assert "if" not in workflow["jobs"]["docs-check"]


def test_path_scoped_docker_workflows_wait_for_final_validation() -> None:
    workflows = ROOT / ".github" / "workflows"
    for filename, job_name in (
        ("trivy.yml", "scan"),
        ("local-ai-gpu-build.yml", "build-gpu-image"),
    ):
        workflow = _load_yaml(workflows / filename)
        pull_request = workflow["on"]["pull_request"]
        assert "labeled" in pull_request["types"]
        assert "ready_for_review" in pull_request["types"]

        condition = workflow["jobs"][job_name]["if"]
        assert "full-ci" in condition
        assert "github.event.pull_request.draft == false" in condition
        assert "github.event.action != 'labeled'" not in condition


def test_coderabbit_reviews_one_draft_checkpoint_then_pauses() -> None:
    config = _load_yaml(ROOT / ".coderabbit.yaml")
    auto_review = config["reviews"]["auto_review"]

    assert auto_review["enabled"] == "true"
    assert auto_review["drafts"] == "true"
    assert auto_review["auto_incremental_review"] == "true"
    assert auto_review["auto_pause_after_reviewed_commits"] == "1"


def test_targeted_codex_review_separates_untrusted_request_and_credentials() -> None:
    workflow = _load_yaml(ROOT / ".github" / "workflows" / "codex-review.yml")
    request = _load_yaml(ROOT / ".github" / "workflows" / "codex-review-request.yml")
    assert set(workflow["on"]) == {"workflow_run", "workflow_dispatch"}
    assert request["on"]["pull_request"]["types"] == ["labeled"]
    assert "Codex request #{0} {1}" in request["run-name"]
    assert request["run-name"].endswith("}}")
    assert workflow["permissions"] == request["permissions"] == {}
    assert "secrets." not in str(request)
    assert "checkout" not in str(request)
    assert "default_branch" in workflow["jobs"]["resolve"]["if"]
    assert workflow["jobs"]["review"]["permissions"]["pull-requests"] == "read"
    assert workflow["jobs"]["publish"]["permissions"]["pull-requests"] == "write"
    assert "secrets." not in str(workflow["jobs"]["publish"])
    assert "always()" not in str(workflow["jobs"]["publish"])
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["with"]["ref"] == "${{ github.sha }}"
                assert step["with"]["persist-credentials"] == "false"


def _ci_shell(job):
    workflow = _load_yaml(ROOT / ".github/workflows/ci.yml")
    return workflow["jobs"][job]["steps"][-1]["run"]


def _fixture_env():
    # Both the test setup and the workflow shell run Git. Inherited repository
    # paths, index overrides and hooks must never redirect fixture operations.
    return {"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def _git(repo, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=ci@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, env=_fixture_env(), text=True,
    ).strip()


def _classify(repo, base, after, **overrides):
    output = repo / "classification"
    output.write_text("")
    env = dict(_fixture_env(), RUNNER_TEMP=str(repo), GITHUB_OUTPUT=str(output),
               BASE_SHA=base, AFTER_SHA=after, HEAD_SHA="", EVENT_NAME="push", FORCE_FULL="false")
    env.update(overrides)
    subprocess.run(["bash", "-c", _ci_shell("changes")], cwd=repo, env=env, check=True)
    return output.read_text().strip()


def test_fixture_ignores_callers_git_environment(tmp_path, monkeypatch):
    caller = tmp_path / "caller"
    fixture = tmp_path / "fixture"
    caller.mkdir()
    fixture.mkdir()
    _git(caller, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(caller / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(caller))
    monkeypatch.setenv("GIT_INDEX_FILE", str(caller / ".git/index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(caller / ".git/objects"))

    _git(fixture, "init", "-q")
    assert (fixture / ".git").is_dir()
    _git(fixture, "commit", "-qm", "base", "--allow-empty")
    base = _git(fixture, "rev-parse", "HEAD")
    (fixture / "GOVERNANCE.md").write_text("Policy")
    _git(fixture, "add", "GOVERNANCE.md")
    _git(fixture, "commit", "-qm", "prose")
    head = _git(fixture, "rev-parse", "HEAD")
    assert _classify(fixture, base, head) == "code=false"
    assert not (caller / ".git/index").exists()
    assert not (caller / ".git/objects" / head[:2] / head[2:]).exists()


def test_classify_tested_merge_and_pushes(tmp_path):
    # Exercise the real workflow with immutable commits, including a rename
    # from a product input to an otherwise safe documentation path.
    def commit(message):
        _git(tmp_path, "add", "--", "docs", "GOVERNANCE.md")
        _git(tmp_path, "commit", "-qm", message)
        return _git(tmp_path, "rev-parse", "HEAD")

    _git(tmp_path, "init", "-q", "-b", "base")
    docs = tmp_path / "docs"
    docs.mkdir()
    schema = docs / "contract.json"
    schema.write_text("{}")
    guide = tmp_path / "GOVERNANCE.md"
    guide.write_text("Original")
    base = commit("initial")
    _git(tmp_path, "checkout", "-qb", "topic")
    guide.write_text("Revised")
    head = commit("prose")
    _git(tmp_path, "checkout", "-q", "base")
    _git(tmp_path, "merge", "--no-ff", "-qm", "merge", head)
    merge = _git(tmp_path, "rev-parse", "HEAD")
    assert _classify(tmp_path, base, merge, EVENT_NAME="pull_request", HEAD_SHA=head) == "code=false"
    assert _classify(tmp_path, base, merge, EVENT_NAME="pull_request", HEAD_SHA=base) == "code=true"
    assert _classify(tmp_path, head, merge, EVENT_NAME="pull_request", HEAD_SHA=head) == "code=true"
    assert _classify(tmp_path, base, merge, FORCE_FULL="true") == "code=true"
    assert _classify(tmp_path, merge, merge) == "code=true"
    assert _classify(tmp_path, "0" * 40, merge) == "code=true"
    assert _classify(tmp_path, base, merge, EVENT_NAME="workflow_dispatch") == "code=true"
    schema.rename(docs / "MILESTONE_HISTORY.md")
    renamed = commit("rename")
    assert _classify(tmp_path, merge, renamed) == "code=true"


def test_prose_list_and_contract_consumers(tmp_path):
    policy = _load_yaml(ROOT / ".github/workflows/regression-hardening.yml")
    prose = policy["on"]["push"]["paths-ignore"]
    assert prose and all((ROOT / path).is_file() for path in prose)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-qm", "base", "--allow-empty")
    base = _git(tmp_path, "rev-parse", "HEAD")
    for name in prose:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Docs")
        _git(tmp_path, "add", "--", name)
    _git(tmp_path, "commit", "-qm", "prose")
    head = _git(tmp_path, "rev-parse", "HEAD")
    assert _classify(tmp_path, base, head) == "code=false"
    for name in ("docs/local-ai-server/protocol.schema.json", "docs/api/v1.md", "docs/ava-bot.md",
                 "admin_ui/frontend/src/content/call-ava.md", "docs/call-ava.md", "README.md",
                 "docs/releases/v8.0.0.md", "docs/new.md", "src/engine.py", "GOVERNANCE.md\nother.md"):
        assert name not in prose
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Changed")
        _git(tmp_path, "add", "--", name)
        _git(tmp_path, "commit", "-qm", "add contract")
        candidate = _git(tmp_path, "rev-parse", "HEAD")
        assert _classify(tmp_path, head, candidate) == "code=true", name
        head = candidate


@pytest.mark.parametrize("code,changes,job,image,final,expected", [
    ("false", "success", "skipped", "skipped", "true", 0),
    ("", "success", "skipped", "skipped", "true", 1),
    ("invalid", "success", "success", "success", "true", 1),
    ("false", "failure", "skipped", "skipped", "true", 1),
    ("false", "success", "cancelled", "skipped", "true", 1),
    ("true", "success", "skipped", "success", "true", 1),
    ("true", "success", "success", "skipped", "true", 1),
    ("true", "success", "success", "skipped", "false", 0),
    ("true", "success", "success", "success", "true", 0),
])
def test_pr_gate_outcomes(tmp_path, code, changes, job, image, final, expected):
    env = dict(os.environ, CODE_CHANGED=code, CHANGES_RESULT=changes, DOCS_RESULT="success",
               BUILD_RESULT=job, BACKEND_RESULT=job, FRONTEND_RESULT=job, CLI_RESULT=job,
               IMAGE_SIZE_RESULT=image, FINAL_VALIDATION_REQUIRED=final,
               GITHUB_STEP_SUMMARY=str(tmp_path / "summary"))
    result = subprocess.run(["bash", "-c", _ci_shell("pr-gate")], cwd=tmp_path, env=env)
    assert result.returncode == expected


def test_main_push_retains_recovery_checks_and_profiles_both_suites():
    workflows = ROOT / ".github/workflows"
    ci = _load_yaml(workflows / "ci.yml")
    fallback = _load_yaml(workflows / "regression-hardening.yml")
    assert ci["on"]["push"] == {"branches": ["main", "release/*"]}
    assert fallback["on"]["push"]["branches"] == ["release/*"]
    assert "workflow_dispatch" in fallback["on"]

    def commands(workflow, job):
        return [step["run"].strip() for step in workflow["jobs"][job]["steps"] if "run" in step]

    root = commands(ci, "build")
    shadow = commands(fallback, "python")
    probes = "pytest -q cli/internal/updatepreflight/probe_test.py cli/internal/updatepreflight/external_storage_test.py"
    assert root.count(probes) == 1

    def coverage_suite(group):
        assert "python scripts/ci_coverage_summary.py" in group
        suite, = (step for step in group if step.startswith("pytest ") and step != probes)
        assert "--cov-fail-under=26.5" in suite and "--cov-report=json" in suite
        return suite

    assert coverage_suite(root).replace(" --durations=30", "") == coverage_suite(shadow)
    assert any("--durations=30" in step for step in root)
    assert any("--durations=30" in step for step in commands(ci, "admin-backend-tests"))
    assert set(commands(fallback, "docker-build")) <= set(commands(ci, "image-size"))
    assert set(commands(fallback, "cli")) <= set(commands(ci, "cli-cross-compile"))
    frontend = commands(ci, "admin-frontend-tests")
    assert {"npm ci", "npm test", "npm run build"} <= set(frontend)


@pytest.mark.parametrize("percent, expected", [(59, "below"), (60, "meets"), (73, "meets")])
def test_local_coverage_target_is_reporting_only(tmp_path, percent, expected):
    (tmp_path / "coverage.json").write_text(json.dumps({"totals": {"percent_covered": percent}}))
    (tmp_path / ".coveragerc").write_text("[report]\nfail_under = 60\n")
    report = tmp_path / "summary"
    subprocess.run([sys.executable, str(ROOT / "scripts/ci_coverage_summary.py")], cwd=tmp_path,
                   env=dict(os.environ, GITHUB_STEP_SUMMARY=str(report)), check=True)
    assert f"{expected} the local coverage target of 60%" in report.read_text()
