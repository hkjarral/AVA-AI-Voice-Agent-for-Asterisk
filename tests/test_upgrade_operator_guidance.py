"""Operator procedures must be finishable with the released recovery interface."""

from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def document(name):
    return (ROOT / "docs" / name).read_text()


def test_standard_operator_can_discover_install_and_keep_terminal_alive():
    text = document("UPGRADE_8.md")
    assert "com.docker.compose.project.working_dir" in text
    assert "sudo -i" in text and "id -u" in text
    assert "tmux new -s ava-upgrade" in text and "tmux attach -t ava-upgrade" in text
    assert "Call History" in text


def test_backup_instructions_define_locations_capacity_and_confirmations():
    text = (
        document("MIGRATION.md")
        .split("### Make and test a recovery copy before upgrading", 1)[1]
        .split("### Rollback after", 1)[0]
    )
    for value in [
        "TOOLS=",
        "INSTALL=",
        "BACKUP=",
        "mkdir",
        "required_bytes",
        "available_bytes",
        "CALLS BLOCKED AND FINISHED",
        "operator-summary.json",
        "legacy_login_count",
    ]:
        assert value in text, value
    assert text.index(
        'ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --apply'
    ) < text.index(
        'ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run'
    )


def test_restore_pauses_before_preview_and_compares_saved_summary():
    text = (
        document("MIGRATION.md")
        .split("### Rollback after an upgrade or re-upgrade", 1)[1]
        .split("### Update resource", 1)[0]
    )
    assert text.index("Pause") < text.index("--dry-run")
    assert (
        'ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --check-restored'
        in text
    )
    for key in [
        "source_commit",
        "running_service_images",
        "database_counts",
        "legacy_login_count",
        'cd "$INSTALL"',
        "recovery.json",
        "post-upgrade",
    ]:
        assert key in text, key
    assert "copy and save" in text.lower() and "printed host command" in text.lower()
    assert "8.0" in text and "recovered" in text


def test_assistant_divergence_route_finishes_and_apply_belongs_to_operator():
    text = document("UPGRADE_8_FOR_AI_ASSISTANTS.md")
    for value in [
        "git format-patch",
        "git checkout -b",
        "git am",
        "operator in their own terminal",
        "CALLS BLOCKED AND FINISHED",
        "printed host command",
        "calls are still paused",
    ]:
        assert value in text, value
    assert "Dockerfile" in text and "conflict" in text


def test_docker_package_upgrade_requires_fresh_backup_and_no_old_docker_apply_route():
    text = document("UPGRADE_8.md")
    assert re.search(r"fresh.*backup.*after.*Docker", text, re.I | re.S)
    assert "then return to the preview" not in text
    text = document("MIGRATION.md")
    assert "The older-Docker host path was verified" not in text


def test_recovery_bash_examples_parse_on_bash():
    text = (
        document("MIGRATION.md")
        .split("### Make and test a recovery copy before upgrading", 1)[1]
        .split("### Update resource", 1)[0]
    )
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        result = subprocess.run(
            ["bash", "-n"], input=block, text=True, capture_output=True
        )
        assert result.returncode == 0, result.stderr


def test_interrupted_restore_explains_backout_before_another_restore():
    text = document("MIGRATION.md")
    for value in [
        "interrupted_restore",
        "BACK OUT",
        "backed_out",
        "tmux",
        "transaction.json",
    ]:
        assert value in text, value
    section = text.split("### If a recovery command was interrupted", 1)[1].split(
        "### Common recovery refusals", 1
    )[0]
    assert (
        section.index("--dry-run")
        < section.index("BACK OUT")
        < section.index("fresh restore")
    )


def test_stale_job_exception_is_exact_opt_in_on_both_modes():
    text = document("MIGRATION.md")
    section = text.split("### If an old job blocks restore", 1)[1].split(
        "### Common recovery refusals", 1
    )[0]
    assert section.count('--accept-stale-job "$JOB"') == 2
    for value in ["10 quiet minutes", "stopped", "locks", "does not cancel", "32"]:
        assert value in section, value


def test_assistant_patch_commands_parse_without_forcing_history():
    text = (
        document("UPGRADE_8_FOR_AI_ASSISTANTS.md")
        .split("## Finish a diverged installation", 1)[1]
        .split("## Apply only", 1)[0]
    )
    assert "git reset --hard" not in text and "git checkout --force" not in text
    for block in re.findall(r"```bash\n(.*?)```", text, re.S):
        result = subprocess.run(
            ["bash", "-n"], input=block, text=True, capture_output=True
        )
        assert result.returncode == 0, result.stderr


def test_documented_patch_split_preserves_original_branch_and_dirty_edits(tmp_path):
    """Exercise the Git-only sequence; no updater, Docker or application run."""
    repo = tmp_path / "private repo"
    repo.mkdir()
    record = tmp_path / "private record"
    record.mkdir(mode=0o700)

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], stderr=subprocess.PIPE, text=True
        ).strip()

    git("init", "-q")
    git("symbolic-ref", "HEAD", "refs/heads/main")
    git("config", "user.name", "Synthetic Fixture")
    git("config", "user.email", "fixture@example.invalid")
    for name, value in [
        ("version", "7.7.5"),
        ("custom", "baseline"),
        ("operator", "original"),
    ]:
        (repo / name).write_text(value + "\n")
    git("add", ".")
    git("commit", "-qm", "baseline")
    git("tag", "v7.7.5")
    git("checkout", "-qb", "release")
    (repo / "version").write_text("8.0\n")
    git("commit", "-qam", "release")
    git("tag", "v8.0.0")
    git("checkout", "-q", "main")
    (repo / "custom").write_text("local committed behavior\n")
    git("commit", "-qam", "private local change")
    original = git("rev-parse", "HEAD")
    (repo / "operator").write_text("private uncommitted edit\n")
    git("merge-base", "--is-ancestor", "v7.7.5", "HEAD")
    assert not git("rev-list", "--merges", "v7.7.5..HEAD")
    git(
        "format-patch",
        "--binary",
        "--full-index",
        "--output-directory",
        str(record),
        "v7.7.5..HEAD",
    )
    git("stash", "save", "ava-before-8 tracked edits")
    before = git("rev-parse", "refs/stash")
    git("checkout", "-qb", "upgrade-v775", "v7.7.5")
    git("stash", "apply", before)
    # Git portion of normal retain update, deliberately separate from application qualification.
    git("stash", "save", "synthetic retain")
    retain = git("rev-parse", "refs/stash")
    git("merge", "--ff-only", "v8.0.0")
    git("stash", "apply", retain)
    git("stash", "save", "ava-after-8 retained tracked edits")
    after = git("rev-parse", "refs/stash")
    for patch in sorted(record.glob("*.patch")):
        git("am", str(patch))
    git("stash", "apply", after)
    assert git("rev-parse", "main") == original
    assert (repo / "custom").read_text() == "local committed behavior\n"
    assert (repo / "operator").read_text() == "private uncommitted edit\n"
    assert (repo / "version").read_text() == "8.0\n"
    assert "operator" in git("status", "--porcelain")


def test_tool_refusals_point_to_the_same_operator_help_route():
    from pathlib import Path

    tools = Path(__file__).resolve().parents[1] / "scripts/upgrade_recovery"
    for module in ("backup.py", "restore.py", "common.py"):
        content = (tools / module).read_text().lower()
        assert "ask your server administrator" not in content
        assert "administrator-reviewed" not in content
        assert "community and support" in content


def test_service_recovery_guide_does_not_offer_failing_settings_as_a_remedy():
    text=document('UPDATER_RECOVERY.md').split('## When a settings restart is recovered',1)[1]
    for phrase in ['settings remain saved','inspection command','Undo','Do not run','forward recreate','failed','unavailable']:
        assert phrase in text,phrase
