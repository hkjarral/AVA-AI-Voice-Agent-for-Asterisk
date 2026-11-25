# Assist an existing installation's upgrade to 8.0

Read [the operator upgrade guide](UPGRADE_8.md) and applicable repository instructions first. Establish authorization for the actual deployment and service interruption. Do not assume that repository access authorizes an update, restore, package install or phone call.

## Establish the facts and recovery point

1. Identify the exact installation path, current source SHA/branch, installed `agent` version/help, Compose project/files, Docker context/daemon, actual service image IDs and topology. Inspect dirty, untracked and ignored custom files, local commits, environment/YAML overlays and configured database paths without exposing secrets. A checkout SHA is not a running-image identity.
2. Use v7.7.5 as the starting release for the 8.0 leg. Older installations first use their historical supported route to v7.7.5. Do not invent an unpublished 8.0 tag or describe historical tools as having current guards. Detached HEAD, diverged forks, no Git history and unsupported storage/layouts need a reviewed manual migration, not a force option.
3. Before either leg, arrange paused inbound routing and wait for current calls to finish. Follow [Make and test a recovery copy](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading): the versioned `ava-upgrade-backup.sh --install ABS --backup ABS --dry-run` checks the proposed installation and private recovery location; reviewed `--apply` requires interactive confirmation and stops writers before copying source, edits, configuration, SQLite stores, extra Compose files, private Admin state and images. Do not describe this procedure as an online backup or copy only SQLite main files while writers can still use journal files. The script generates recovery metadata; never hand-build it. The updater's smaller backup does not cover every custom file, volume or relocated store.

## Read the plan exactly

Run the installed binary's `agent update --help`, then `agent update --plan --plan-json --ref <exact-published-tag>` from the installation root. Substitute the reviewed tag. stdout is JSON; progress goes to stderr. Planning fetches refs and inspects state. Do not treat it as an offline/no-network operation or an authorization to apply.

Inventory local changes independently before planning. Run these commands from the confirmed installation checkout; they do not update source, images or configuration. The output files may contain passwords, private prompts and other sensitive data: keep them private, outside the checkout, and do not paste them into chat or commit them. The newly created directory avoids overwriting an earlier record.

```bash
umask 077
if upgrade_record="$(mktemp -d /tmp/ava-upgrade-review.XXXXXX)" && test -n "$upgrade_record"; then
git --version > "${upgrade_record:?}/git-version.txt" &&
git status --porcelain -z --untracked-files=all > "${upgrade_record:?}/local-files.nul" &&
git status --porcelain -z --ignored --untracked-files=all > "${upgrade_record:?}/local-and-ignored-files.nul" &&
git log --format=fuller origin/main..HEAD > "${upgrade_record:?}/local-commits.txt" &&
git diff --binary --full-index > "${upgrade_record:?}/unstaged.patch" &&
git diff --cached --binary --full-index > "${upgrade_record:?}/staged.patch" &&
printf 'Private inventory: %s\n' "$upgrade_record"
else
    printf '%s\n' 'Inventory directory was not created. Stop here.' >&2
fi
```

Check every command succeeded. If `origin/main` is absent or is not the installation's actual upstream, stop and ask the operator to confirm the upstream; do not fetch or substitute another branch silently. This comparison uses the currently recorded remote ref, not proof that it is current. `--porcelain` without a version suffix supports older Git; `-z` preserves filename bytes with NUL separators. Review these records with a NUL-aware tool rather than splitting on lines. The ignored inventory identifies paths but does not copy their contents. Patches omit untracked and ignored contents, databases and external stores: preserve those separately in the coherent recovery snapshot. Move the record to agreed durable private storage outside the checkout before proceeding; `/tmp` may be cleared.

Compare the filenames with the plan. In v7.7.5, an unstaged tracked edit may lose its leading character in the JSON display. The default plan omits untracked files, and ignored settings need a separate inventory. Keep the original paths in the recovery record without printing credentials. Plan JSON replaces invalid UTF-8 filename bytes with replacement characters; it is not a byte-exact filename inventory. If any name cannot be matched unambiguously, stop and use the NUL-delimited Git inventory with the operator before choosing a file policy. Do not rename or overwrite a file based only on its JSON display.

The v7.7.5 and 8.0 CLI plan uses these keys (Web adds its own evidence; do not assume identical envelopes):

| Keys | Decision |
| --- | --- |
| `repo_root`, `remote`, `ref`, `current_branch`, `target_branch`, `checkout`, `would_checkout` | Verify the actual installation and intended target; do not silently enable checkout switching. |
| `old_sha`, `new_sha`, `relation`, `code_changed`, `update_available` | Confirm immutable revision and fast-forward/equal/ahead/diverged state. Divergence is a refusal to resolve with the operator. |
| `dirty`, `local_changes`, `would_stash`, `would_overwrite`, `would_abort` | Explain exactly what happens to local edits. Choose retain or abort unless overwrite loss was explicitly authorized and separately backed up. |
| `no_stash`, `stash_untracked` | Confirm whether automatic saving of edits is disabled and whether untracked files are included. Neither setting includes ignored files. Do not change either without reviewing the independent inventory. |
| `local_file_count`, `local_files`, `local_files_truncated` | Account for displaced edits. A truncated list is not a full inventory. |
| `rebuild_mode`, `compose_changed`, `services_rebuild`, `services_restart`, `skipped_services` | Review only selected components, including optional Local AI. A rebuild list does not prove runtime readiness. |
| `changed_file_count`, `changed_files`, `changed_files_truncated`, `warnings` | Explain changes and outstanding limits; missing optional keys do not prove absence of risk. |

Do not invent `active_calls` in the CLI plan struct. Call-idle authority belongs to the normal runtime guards; a Web plan may separately report call evidence. Unknown/unreachable call state is not zero. Do not parse prose as a replacement for absent machine-readable authority.

Two local commits do not become uncommitted edits merely because an assistant created them. If the release also has new commits absent locally, `relation: diverged` means the fast-forward-only updater refuses; `--local-changes=retain` cannot merge that history. Use the [read-only custom-installation review](UPGRADE_8.md#route-3-review-a-customized-installation) and obtain a reviewed port. For an edited `docker-compose.yml` or engine Dockerfile, move a supported deployment change into a reviewed extra Compose file, or stop and [get upgrade help](../README.md#community-and-support). Never force the release over those changes. When explicit `-f` options are used, include `docker-compose.override.yml` explicitly if that installation needs it.

## Apply only the reviewed route

1. Show the operator target SHA/tag, affected services, local-edit policy, maintenance impact, backup location and recovery limits. The normal Web confirmation or explicitly authorized CLI apply follows the preview. Refresh if state changes. Do not handcraft internal retry bindings or approval tokens.
2. Preserve source edits before overwrite. Retain reapplies only clean changes; on conflict keep the saved stash intact and report exact paths. Do not leave a partial merge running, force checkout/reset, delete colliding files or blindly pop a stash. Never hand-edit migration markers, Agents rows or generated/migrated files to make an upgrade pass; use supported editors and migrations.
3. For the initial v7.7.5 → 8.0 leg, [upgrade Docker to 23 or later first](UPGRADE_8.md#if-docker-is-older-than-23) and verify the server version. The current Web guard does not exist in every historical 7.x updater. Do not assume the 7.7.5 CLI’s default self-update supplies it. `agent update-preflight` is an 8.0 capability: check its help before invoking it, using only the selected component set. [Capacity and rootless writer checks](UPDATER_PREFLIGHT.md)
4. Keep admission drained through build and replacement. Do not use `--rebuild none`, `--skip-check`, active-call overrides, ad hoc source-only mounts or a direct Compose command to evade a refusal. A legitimate custom/manual route requires its own reviewed backup, capacity and runtime checks.
5. If an HTTP response is lost, inspect the original durable job before any retry. A job started on 7.7.5 has neither **Retry the build** nor **Review a normal update**. Once it has stopped, fix the reported resource/build failure and begin a fresh normal update for the same reviewed target, or use the verified restore script when runtime is uncertain. Do not use its first 7.x-job Rollback button. Only the offered **Retry the build** resumes a positively verified unchanged failed-build binding. Changed/unhealthy/unknown runtime needs investigation and a fresh normal review. Never delete pending journals, remove locks, alter saved hashes, cancel live runners or prune running/recovery images.

## Verify and recover honestly

Compare source SHA, actual images and services after apply, failure, rollback and re-upgrade. Verify effective base/local settings, Agent text/tools, login and retained database records. Run normal health checks and only the authorized route/audio test before reopening calls. Avoid logging private configuration, prompts, numbers, tokens or backup contents.

Follow [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade), not improvised Git resets. The first historical 7.x rollback uses the independently verified off-checkout recovery snapshot; its mutable recovery branch is not an immutable authority. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade. The `ava-restore-7x.sh` procedure takes the confirmed absolute `--install` and `--backup` paths; dry-run is the default, and `--apply` requires interactive confirmation. Guarded rollback for jobs started by 8.0 is restricted to the newest eligible job when offered; never apply that rule to the first 7.x-started job. Missing metadata means unverifiable, not necessarily moved. Do not grant a successful job rollback eligibility or change branches to bypass a refusal.

A rollback rebuild is not proof of exact former image digest or database restoration. Preserve post-upgrade business records and obtain a deliberate data-restore decision before rewinding them. Configuration ZIP import is not a full-machine restore: installed Agents and Knowledge have specific preservation/adoption behavior. [Agent migration](MIGRATION.md#agent-greeting-and-prompt), [Knowledge restoration](knowledge-restore.md), [integration backups](INTEGRATION_BACKUPS.md).

Report the evidence and remaining limits separately. Source tests and one synthetic rehearsal do not qualify every topology. Never claim a successful call from health alone, a historical updater guarded, or the release published without verifying those facts. Do not expose private receipts in public documentation or make third-party/provider requests merely to complete an upgrade checklist.

## Stop and hand back

Stop before the next modifying action if any command fails, any preflight refuses, any conflict appears, any unexpected file or local commit is found, or the actual source, Docker server, runtime or backup cannot be established. A file the operator did not mention needs a keep/overwrite decision; do not infer consent from a general request to upgrade. Obtain explicit consent for each proposed overwrite after showing what would be lost and where its verified private backup is held. Keep private contents out of that summary. If a job already exists, report and follow that job rather than starting another.

Never delete `data/`, run `docker compose down -v` or `docker system prune`, use `--rebuild none` or `--skip-check` to proceed, force-reset the checkout, or edit FreePBX-managed files or anything under `/etc/asterisk` as part of this upgrade. Do not remove locks, journals, recovery images or saved edits to make a refusal disappear. Ask the operator to resolve the cause through the documented route. If that needs assistance, [get upgrade help](../README.md#community-and-support).

Hand back a short report with:

1. Installation path, source and running-image identities, intended target, and whether work stopped, completed or remains uncertain.
2. Local changes and commits found; what was kept and where it runs; what was overwritten only with consent; unresolved files and decisions.
3. Private recovery snapshot and diff-record locations, verification results, and exact saved stash reference if one exists. Do not print their contents or assume a stash exists.
4. The durable job ID/status, checks actually run and their results, remaining readiness limits, and the next action requiring the operator. Health alone does not prove a successful call.
