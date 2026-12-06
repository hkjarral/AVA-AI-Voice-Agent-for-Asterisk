"""Fourth cold-reader follow-ups tied to real capacity/UI/Git contracts."""

import importlib.util
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def guide(name):
    return (ROOT / "docs" / name).read_text()


def test_ignored_inventory_and_future_build_space_are_explained_separately(tmp_path):
    text = guide("UPGRADE_8.md")
    assert "`!!`" in text and "ignored" in text
    assert "`M`" in text and "`A`" in text and "`??`" in text
    assert "command only lists" in text
    assert "required_bytes + 14 GiB" in text and "required_bytes + 30 GiB" in text
    assert "1 GiB = 1,073,741,824 bytes" in text
    spec = importlib.util.spec_from_file_location(
        "guide_capacity", ROOT / "cli/internal/updatepreflight/probe.py"
    )
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    g = 1024**3
    for services, expected, documented in [
        (["ai_engine", "admin_ui"], 11, 14),
        (["ai_engine", "admin_ui", "local_ai_server"], 27, 30),
    ]:
        assert (
            probe.requirements(services)["disk"]
            + probe.snapshot_allowance(str(tmp_path))
            == expected * g
        )
        # The manual pre-backup guide retains conservative headroom over the
        # released automatic build+snapshot floor, rather than promising less.
        assert expected <= documented


def test_saved_counts_point_to_actual_unfiltered_ui_totals():
    text = (
        guide("UPGRADE_8.md")
        .split("## Check the result before reopening calls", 1)[1]
        .split("## If something", 1)[0]
    )
    for phrase in [
        "operator-summary.json",
        "database_counts",
        "`agents`",
        "`call_records`",
        "Status · All",
        "Engine · All",
        "**Clear**",
        "All time",
        "all active filters",
        "transcript search",
        "Showing a–b of N",
    ]:
        assert phrase in text, phrase
    agents = (ROOT / "admin_ui/frontend/src/pages/AgentsPage.tsx").read_text()
    calls = (ROOT / "admin_ui/frontend/src/pages/CallHistoryPage.tsx").read_text()
    assert (
        "Status · All" in agents
        and "Engine · All" in agents
        and "{agents.length} agents" in agents
    )
    assert ">Clear<" in calls and "Showing {((page - 1) * pageSize + 1)" in calls
    assert "of {total.toLocaleString()}" in calls and "Math.min(page * pageSize, total)" in calls


def test_engine_only_command_saved_result_and_published_origin_are_explicit():
    for name in ["UPGRADE_8.md", "MIGRATION.md"]:
        text = guide(name)
        assert "recreates only `ai_engine`" in text
        assert (
            "host_engine_recreate_command" in text
            and ".ava-restore-*/result.json" in text
        )
    assert "https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git" in guide(
        "MIGRATION.md"
    )
    recovery = guide("UPDATER_RECOVERY.md").split("## Failed builds", 1)[0]
    assert "INSTALLATION.md#update-planner-recovery-including-issue-518" not in recovery
    assert "MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade" in recovery


def test_assistant_build_and_patch_checkpoints_precede_their_writes():
    text = guide("UPGRADE_8_FOR_AI_ASSISTANTS.md")
    assert (
        "variables defined in" in text
        and "MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading" in text
    )
    third = text.split("3. **Run preparation and the normal retain update", 1)[1].split(
        "4. **Adapt", 1
    )[0]
    assert third.index("Dockerfile checkpoint") < third.index(
        'agent update --ref "$RELEASE"'
    )
    fourth = text.split("4. **Adapt", 1)[1].split("5. **Rebuild", 1)[0]
    assert fourth.index("git var GIT_COMMITTER_IDENT") < fourth.index(
        'git am "$upgrade_record'
    )
    assert "committed" in fourth and "config/ai-agent.local.yaml" in fourth
    assert "do not apply that base-YAML change with `git am`" in fourth
    assert "readiness" in text and "between steps 3 and 5" in text
    assert "planning ranges" in guide("UPGRADE_8.md")


@pytest.fixture
def private_git_repo(tmp_path):
    repo = tmp_path / "private Git fixture"
    repo.mkdir()
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for key in [
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
    ]:
        env.pop(key, None)

    def git(*args, check=True):
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=check,
        )

    template = tmp_path / "empty-template"
    template.mkdir()
    git("init", "-q", "--template=" + str(template))
    git("symbolic-ref", "HEAD", "refs/heads/main")
    git("config", "user.useConfigOnly", "true")
    git("config", "user.name", "Synthetic Fixture")
    git("config", "user.email", "synthetic@example.invalid")
    (repo / ".gitignore").write_text(".env\ndata/\n")
    (repo / "tracked").write_text("original\n")
    git("add", ".")
    git("commit", "-qm", "synthetic baseline")
    return repo, git


def test_documented_short_status_distinguishes_ignored_from_real_edits(
    private_git_repo,
):
    repo, git = private_git_repo
    (repo / ".env").write_text("INVENTED_ONLY=true\n")
    (repo / "tracked").write_text("changed\n")
    (repo / "added").write_text("staged\n")
    git("add", "added")
    (repo / "untracked").write_text("new private file\n")
    before = git("rev-parse", "HEAD").stdout
    rows = git(
        "status", "--porcelain", "-z", "--untracked-files=all", "--ignored"
    ).stdout.split(b"\0")
    assert {row[:2] for row in rows if row} == {b"!!", b" M", b"A ", b"??"}
    assert git("rev-parse", "HEAD").stdout == before


def test_git_am_identity_gate_is_real_and_local_identity_is_not_invented(
    private_git_repo,
):
    repo, git = private_git_repo
    git("checkout", "-qb", "synthetic-authored")
    (repo / "tracked").write_text("approved synthetic change\n")
    git("commit", "-qam", "synthetic change")
    patch = repo.parent / "private-change.patch"
    patch.write_bytes(
        git("format-patch", "--binary", "--stdout", "HEAD~1..HEAD").stdout
    )
    git("checkout", "-q", "main")
    git("config", "--unset", "user.name")
    git("config", "--unset", "user.email")
    assert git("var", "GIT_COMMITTER_IDENT", check=False).returncode != 0
    assert git("am", str(patch), check=False).returncode != 0
    if (repo / ".git/rebase-apply").exists():
        git("am", "--abort")
    # Synthetic operator-approved local identity, never a global/root change.
    git("config", "user.name", "Synthetic Approved Committer")
    git("config", "user.email", "approved@example.invalid")
    assert git("var", "GIT_COMMITTER_IDENT").stdout.startswith(
        b"Synthetic Approved Committer <approved@example.invalid>"
    )
    git("am", str(patch))
    assert (repo / "tracked").read_text() == "approved synthetic change\n"
    assert (
        git("log", "-1", "--format=%cn <%ce>").stdout.strip()
        == b"Synthetic Approved Committer <approved@example.invalid>"
    )


def test_recovery_notice_guidance_matches_the_real_preview_and_selection_flags():
    backup = (ROOT / "scripts/upgrade_recovery/backup.py").read_text()
    migration = guide("MIGRATION.md")
    for field in [
        "engine_running_at_backup",
        "not_running_at_backup",
        "service_restore_notice",
        "absent_configured_images",
    ]:
        assert field in backup and field in migration
    assert "restore will not start it" in migration
    assert (
        "before upgrading" in migration.lower()
        and "automatically deletes or substitutes" in migration
    )
    section = migration.split("### If an interrupted backup refuses a new copy", 1)[
        1
    ].split("### If an old job", 1)[0]
    assert section.count('--accept-interrupted-backup "$RECORD"') == 2
    for phrase in [
        "64-character",
        "new, unused path",
        "complete historical proof",
        "does not bypass",
        "does not start",
    ]:
        assert phrase in section, phrase
    operator = guide("UPGRADE_8.md")
    assert "this dry run" in operator and "does not cancel another job" in operator


def test_home_recovery_note_matches_current_verified_notice():
    text = guide("UPDATER_RECOVERY.md")
    home = (ROOT / "admin_ui/frontend/src/pages/home/Home.tsx").read_text()
    assert (
        "Engine recovery needs attention" in text
        and "Engine recovery needs attention" in home
    )
    for phrase in [
        "Home does not run",
        "save first",
        "pause/drain",
        "Connection Check",
        "Review Docker Services",
        "no verified command",
    ]:
        assert phrase in text, phrase
