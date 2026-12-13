import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _drop_to_project_owner_body(runner: str) -> str:
    start_marker = "drop_to_project_owner() {\n"
    end_marker = '\n}\n\ndrop_to_project_owner "$@"'
    start = runner.index(start_marker) + len(start_marker)
    end = runner.index(end_marker, start)
    return runner[start:end]


def _run_rollback_body(runner: str) -> str:
    start_marker = "run_rollback() {\n"
    end_marker = "\n}\n\nmain() {"
    start = runner.index(start_marker) + len(start_marker)
    end = runner.index(end_marker, start)
    return runner[start:end]


def _run_update_body(runner: str) -> str:
    start_marker = "run_update() {\n"
    end_marker = "\n}\n\nrun_rollback() {"
    start = runner.index(start_marker) + len(start_marker)
    end = runner.index(end_marker, start)
    return runner[start:end]


def test_active_call_probe_keeps_stdin_open_for_embedded_python() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    assert """docker exec -i "$1" python3 - <<'PY'""" in runner


def test_rollback_active_call_probe_failures_abort_without_override() -> None:
    """Rollback must not recreate services when active-call state is unknown."""
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    start = runner.index("guard_rollback_active_calls() {\n")
    end = runner.index("\n}\n\ninstall_agent_if_needed()", start)
    guard = runner[start:end]

    probe_failure_start = guard.index('if [ "${rc}" -ne 0 ]; then')
    probe_failure_end = guard.index("\n  fi", probe_failure_start)
    probe_failure = guard[probe_failure_start:probe_failure_end]
    parse_failure_start = guard.index(
        'if ! [[ "${active_calls}" =~ ^[0-9]+$ ]]; then'
    )
    parse_failure_end = guard.index("\n  fi", parse_failure_start)
    parse_failure = guard[parse_failure_start:parse_failure_end]

    assert 'if is_truthy "${FORCE_ACTIVE_CALLS}"; then' in guard
    assert "AAVA_UPDATE_FORCE_ACTIVE_CALLS=true" in probe_failure
    assert "AAVA_UPDATE_FORCE_ACTIVE_CALLS=true" in parse_failure
    assert "return 1" in probe_failure
    assert "return 1" in parse_failure


def test_updater_drops_to_the_project_owner_before_writing() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    dockerfile = (ROOT / "updater" / "Dockerfile").read_text(encoding="utf-8")

    assert 'project_uid="$(stat -c \'%u\' "${PROJECT_ROOT}")"' in runner
    assert (
        'exec gosu "${user_name}" /usr/bin/env HOME="${user_home}" "$0" "$@"'
        in runner
    )
    assert 'user_home="$(getent passwd "${project_uid}"' not in runner
    assert 'find "${user_home}"' not in runner
    assert 'mktemp -d /tmp/aava-updater-home.XXXXXXXXXX' in runner
    assert 'chown "${project_uid}:${project_gid}" "${user_home}"' in runner
    assert 'chmod 0700 "${user_home}"' in runner
    assert "user_home=/tmp" not in runner
    assert 'getent group "${project_gid}" 2>/dev/null' in runner
    assert "|| true" in runner
    assert "gosu" in dockerfile


def test_updater_refuses_privileged_legacy_state_repair() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    drop_body = _drop_to_project_owner_body(runner)

    reexec = 'exec gosu "${user_name}" /usr/bin/env HOME="${user_home}" "$0" "$@"'
    ownership_scan = (
        'find "${PROJECT_ROOT}/.agent" ! -uid "${project_uid}" -print -quit'
    )
    privileged_agent_repair = re.compile(
        r"^\s*(?:chown|chmod|install|mkdir)\b[^\n]*\.agent",
        re.MULTILINE,
    )
    assert not privileged_agent_repair.search(drop_body)
    assert ownership_scan in drop_body
    assert "use host CLI recovery" in drop_body
    assert drop_body.index(ownership_scan) < drop_body.index(reexec)
    assert drop_body.index("mktemp -d /tmp/aava-updater-home") < drop_body.index(reexec)
    assert '[ -L "${PROJECT_ROOT}/.agent" ]' in drop_body


def test_updater_fails_closed_when_any_git_metadata_owner_differs() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    drop_body = _drop_to_project_owner_body(runner)

    symlink_guard = '[ -L "${PROJECT_ROOT}/.agent" ]'
    root_owner_return = 'if [ "${project_uid}" = "0" ]; then'
    ownership_scan = (
        'find "${git_metadata_root}" ! -uid "${project_uid}" -print -quit'
    )
    mixed_owner_check = '[ -n "${git_metadata_path}" ]'
    mixed_owner_start = drop_body.index(f"if {mixed_owner_check}; then")
    mixed_owner_end = drop_body.index("\n      fi", mixed_owner_start)
    mixed_owner_branch = drop_body[mixed_owner_start:mixed_owner_end]
    assert ownership_scan in drop_body
    assert mixed_owner_check in drop_body
    assert "return 2" in mixed_owner_branch
    assert "return 0" not in mixed_owner_branch
    assert "files such as FETCH_HEAD" in drop_body
    assert "running project-controlled updater state operations as root" in drop_body
    assert "updater will remain root" not in drop_body
    assert drop_body.index(symlink_guard) < drop_body.index(root_owner_return)
    assert drop_body.index(symlink_guard) < mixed_owner_start
    assert mixed_owner_end < drop_body.index(
        'exec gosu "${user_name}" /usr/bin/env HOME="${user_home}" "$0" "$@"'
    )


def test_updater_resolves_worktree_gitdirs_before_scanning_ownership() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    drop_body = _drop_to_project_owner_body(runner)

    worktree_gitdir = "rev-parse --absolute-git-dir"
    common_gitdir = "rev-parse --path-format=absolute --git-common-dir"
    ownership_scan = (
        'find "${git_metadata_root}" ! -uid "${project_uid}" -print -quit'
    )
    loop_start = drop_body.index('for git_metadata_root in "${git_metadata_roots[@]}"; do')
    loop_end = drop_body.index("\n    done", loop_start)
    scan_loop = drop_body[loop_start:loop_end]
    assert worktree_gitdir in drop_body
    assert common_gitdir in drop_body
    assert 'git_metadata_roots=("${git_dir}")' in drop_body
    assert 'git_metadata_roots+=("${git_common_dir}")' in drop_body
    assert ownership_scan in scan_loop
    assert drop_body.index(worktree_gitdir) < loop_start
    assert drop_body.index(common_gitdir) < loop_start


def test_updater_fails_closed_on_mixed_owned_tracked_paths_only() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    drop_body = _drop_to_project_owner_body(runner)

    assert 'ls-files -z >"${tracked_list}"' in drop_body
    assert 'tracked_path="${PROJECT_ROOT}/${tracked_relative}"' in drop_body
    assert 'tracked_parent="${tracked_path%/*}"' in drop_body
    assert 'tracked_parent="${tracked_parent%/*}"' in drop_body
    assert 'dirname "${tracked_path}"' not in drop_body
    assert '[ -L "${tracked_parent}" ]' in drop_body
    assert 'tracked parent ${tracked_parent} is a symlink' in drop_body
    assert '[ -e "${tracked_parent}" ]' in drop_body
    assert drop_body.index('[ -L "${tracked_parent}" ]') < drop_body.index(
        'stat -c \'%u\' "${tracked_parent}"'
    )
    assert drop_body.index('[ -L "${tracked_parent}" ]') < drop_body.index(
        'stat -c \'%u\' "${tracked_path}"'
    )
    assert "differs from tracked path owner UID" in drop_body
    assert "differs from tracked parent owner UID" in drop_body
    assert "untracked runtime/operator data is intentionally out" in drop_body
    assert 'find "${PROJECT_ROOT}"' not in drop_body


def test_updater_normalizes_project_root_without_losing_path_bytes() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    assert '[ "${PROJECT_ROOT%/}" != "${PROJECT_ROOT}" ]' in runner
    assert 'PROJECT_ROOT="${PROJECT_ROOT%/}"' in runner
    assert 'PROJECT_ROOT="$(realpath' not in runner


def test_shell_parent_walk_preserves_newlines_and_terminates() -> None:
    script = r'''set -euo pipefail
PROJECT_ROOT=/tmp/aava-repo///
while [ "${PROJECT_ROOT}" != "/" ] && [ "${PROJECT_ROOT%/}" != "${PROJECT_ROOT}" ]; do
  PROJECT_ROOT="${PROJECT_ROOT%/}"
done
[ "${PROJECT_ROOT}" = /tmp/aava-repo ]
tracked_path=$'/tmp/aava-repo/dir\n/file'
tracked_parent="${tracked_path%/*}"
[ "${tracked_parent}" = $'/tmp/aava-repo/dir\n' ]
iterations=0
while [ "${tracked_parent}" != "${PROJECT_ROOT}" ]; do
  tracked_parent="${tracked_parent%/*}"
  iterations=$((iterations + 1))
  [ "${iterations}" -lt 10 ]
done
'''

    subprocess.run(["bash", "-c", script], check=True)


def test_updater_makes_container_mount_parents_traversable_before_drop() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    drop_body = _drop_to_project_owner_body(runner)

    traversal = 'chmod a+x "${parent_dir}"'
    reexec = 'exec gosu "${user_name}" /usr/bin/env HOME="${user_home}" "$0" "$@"'
    loop_start = drop_body.index('while [ "${parent_dir}" != "/" ]; do')
    loop_end = drop_body.index("\n  done", loop_start)
    traversal_loop = drop_body[loop_start:loop_end]
    assert 'parent_dir="$(dirname "${PROJECT_ROOT}")"' in drop_body
    assert traversal in traversal_loop
    assert 'parent_dir="$(dirname "${parent_dir}")"' in traversal_loop
    assert loop_end < drop_body.index(reexec)


def test_updater_image_embeds_the_requested_cli_version() -> None:
    dockerfile = (ROOT / "updater" / "Dockerfile").read_text(encoding="utf-8")
    release_workflow = (ROOT / ".github" / "workflows" / "release-images.yml").read_text(
        encoding="utf-8"
    )

    assert "ARG AAVA_CLI_VERSION=dev" in dockerfile
    assert "-X main.version=${AAVA_CLI_VERSION}" in dockerfile
    assert "AAVA_CLI_VERSION=${{ steps.meta.outputs.version }}" in release_workflow


def test_release_admin_ui_uses_repo_root_and_manual_runs_checkout_the_tag() -> None:
    release_workflow = (ROOT / ".github" / "workflows" / "release-images.yml").read_text(
        encoding="utf-8"
    )

    assert "release_ref:" in release_workflow
    assert (
        "ref: ${{ github.event_name == 'workflow_dispatch' "
        "&& inputs.release_ref || github.ref }}" in release_workflow
    )
    assert (
        "RELEASE_REF: ${{ github.event_name == 'workflow_dispatch' "
        "&& inputs.release_ref || github.ref_name }}" in release_workflow
    )
    assert "context: .\n          file: ./admin_ui/Dockerfile" in release_workflow


def test_nested_runtime_databases_are_ignored() -> None:
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")

    assert "data/**/*.db" in gitignore
    assert "data/**/*.db-wal" in gitignore
    assert "data/operator/.migration.lock" in gitignore


def test_rollback_does_not_stash_untracked_runtime_state() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    assert "status --porcelain --untracked-files=no" in runner
    assert 'stash push -m "aava rollback ${JOB_ID}"' in runner
    assert 'stash push -u -m "aava rollback ${JOB_ID}"' not in runner


def test_rollback_stashes_untracked_files_only_when_they_block_checkout() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    conflict_check = 'grep -qi "untracked working tree files would be overwritten"'
    fallback_stash = (
        'stash push -u \\\n'
        '          -m "aava rollback ${JOB_ID} untracked checkout conflicts"'
    )
    assert conflict_check in runner
    assert fallback_stash in runner
    assert runner.index(conflict_check) < runner.index(fallback_stash)


def test_existing_service_probe_requires_complete_bound_inventory() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    start = runner.index("compose_existing_services() {\n")
    end = runner.index("\n}\n", start)
    helper = runner[start:end]
    assert "bound_compose ps --services --all" in helper
    assert "||" not in helper
    assert "docker compose ps --services -a" not in helper


def test_partial_update_rollback_uses_pre_update_running_service_snapshot() -> None:
    """A stopped/removed service must remain a recovery target after failure."""
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    update = _run_update_body(runner)
    rollback = _run_rollback_body(runner)

    capture = 'pre_update_running_services="$(compose_running_services)"'
    update_command = '"${BUILTIN_AGENT}" update -v'
    assert capture in update
    assert "pre_update_running_services: $pre_update_running_services" in update
    assert update.index(capture) < update.index(update_command)

    assert 'has_pre_update_running_services=true' in rollback
    assert "mapfile -t recovery_running_svcs" in rollback
    assert 'targets=("${recovery_running_svcs[@]}")' in rollback
    assert 'for r in "${recovery_running_svcs[@]}"; do' in rollback
    assert 'running_svcs_now' not in rollback


def test_rollback_snapshots_existing_services_before_matching_local_ai() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    rollback = _run_rollback_body(runner)

    snapshot = 'if ! bind_compose_selection || ! rollback_existing_services="$(compose_existing_services)"; then'
    snapshot_match = (
        'if grep -Fxq "local_ai_server" <<<"${rollback_existing_services}" \\'
    )
    assert snapshot in rollback
    assert snapshot_match in rollback
    assert 'compose_existing_services | grep -Fxq "local_ai_server"' not in rollback
    assert rollback.index(snapshot) < rollback.index(snapshot_match)


def test_rollback_service_discovery_failures_cannot_report_success() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    rollback = _run_rollback_body(runner)

    assert 'compose_existing_services || true' not in rollback
    assert 'if ! running_services_snapshot="$(compose_running_services)"; then' in rollback
    assert 'if ! existing_services_snapshot="$(compose_existing_services)"; then' in rollback
    assert "could not discover existing Compose services before rollback" in rollback
    assert "could not discover running Compose services during rollback" in rollback
    assert "could not discover existing Compose services during rollback" in rollback
    assert 'write_job_state "failed" "2"' in rollback


def test_rollback_never_reconciles_a_fully_stopped_stack_with_compose_up() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    rollback = _run_rollback_body(runner)

    assert "Reconciling stopped services with built images" not in rollback
    assert 'bound_compose up -d --remove-orphans --no-build "${safe_targets[@]}"' not in rollback
    assert '[ "${#targets[@]}" -gt 0 ]; then' in rollback
    assert 'bound_compose up -d --no-build --pull never "${targets[@]}"' in rollback


def test_rollback_builds_every_existing_stopped_target_without_starting_it() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    rollback = _run_rollback_body(runner)

    assert 'build_only_services+=("${svc}")' in rollback
    assert 'bound_compose_build "${build_only_services[@]}"' in rollback
    assert 'filtered_rebuild_services+=("${svc}")' in rollback
    assert 'rebuild_services=("${filtered_rebuild_services[@]}")' in rollback
    filters = rollback[rollback.index("filtered_rebuild_services=()") : rollback.index('rebuild_services=("${filtered_rebuild_services[@]}")')]
    assert 'if [ "${svc}" = "local_ai_server" ]; then' not in filters
    assert rollback.index('bound_compose_build "${build_only_services[@]}"') < rollback.index(
        'bound_compose up -d --no-build --pull never "${rebuild_services[@]}"'
    )


def test_rollback_builds_before_reconcile_and_archives_pending_only_on_success() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")
    rollback = _run_rollback_body(runner)
    build = 'bound_compose_build "${rebuild_services[@]}"'
    reconcile = 'bound_compose up -d --no-build --pull never "${targets[@]}"'
    archive = 'mv -- "${UPDATES_DIR}/pending-docker.json"'
    assert rollback.index(build) < rollback.index(reconcile) < rollback.index(archive)
    assert rollback.count("guard_rollback_active_calls") == 2
    dockerfile = (ROOT / "updater" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=docker-plugins /out/ /usr/libexec/docker/cli-plugins/" in dockerfile
    assert "RUN docker buildx version && docker compose version" in dockerfile
    assert "COPY cli/internal/buildpolicy/compose-build.sh /usr/local/bin/aava-compose-build" in dockerfile


def test_source_built_cli_is_written_as_the_project_owner() -> None:
    runner = (ROOT / "updater" / "run.sh").read_text(encoding="utf-8")

    assert '--user "$(id -u):$(id -g)"' in runner
    assert "-e GOCACHE=/tmp/go-build" in runner
    assert "-e GOMODCACHE=/tmp/go-mod" in runner


def test_cancelled_runner_guard_refuses_before_any_update_or_restore(tmp_path):
    runner = (ROOT / 'updater/run.sh').read_text()
    start = runner.index('guard_cancelled_job() {\n')
    end = runner.index('\n}\n', start) + 3
    guard = runner[start:end]
    jobs = tmp_path / 'jobs'; jobs.mkdir()
    job_id = 'a' * 32
    marker = jobs / (job_id + '.json')
    marker.write_text('{"status":"cancelled","pre_update_sha":"preserved"}')
    script = guard + '\nJOBS_DIR="$1";JOB_ID="$2";guard_cancelled_job\n'
    result = subprocess.run(['bash', '-e', '-c', script, 'fixture', str(jobs), job_id], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'cancelled' in result.stderr
    assert 'preserved' in marker.read_text()
    for body in [_run_update_body(runner), _run_rollback_body(runner)]:
        assert body.index('acquire_job_control') < body.index('JOB_STARTED_AT=')
