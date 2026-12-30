# Assist an existing installation's upgrade to 8.0

Read [the operator upgrade guide](UPGRADE_8.md) and applicable repository instructions first. Establish authorization for the actual deployment and service interruption. Do not assume that repository access authorizes an update, restore, package install or phone call.

## Establish the facts and recovery point

1. Identify the exact installation path, current source SHA/branch, installed `agent` version/help, Compose project/files, Docker context/daemon, actual service image IDs and topology. Inspect dirty, untracked and ignored custom files, local commits, environment/YAML overlays and configured database paths without exposing secrets. A checkout SHA is not a running-image identity.
2. Before changing either installation, arrange paused inbound routing and wait for current calls to finish.
3. **For a patch update from 8.0.0, 8.0.1, 8.0.2, 8.0.3 or 8.0.4**, obtain an [installation-specific recovery plan](BACKUP_8.md) and follow the [patch procedure](MIGRATION.md#v800-to-v805). Full 8.0 recovery remains unqualified. Skip the 7.x preparation and recovery-copy steps below. Continue at [Read the plan exactly](#read-the-plan-exactly).

### Major upgrade from 7.x only

1. For a major upgrade from 7.x, use **7.7.7** as the starting release. On 7.7.6 or older, use **Updates → Advanced → `release/7.7` → 7.7.7**, then run **Prepare for 8.0**. Older Stable pages may offer 8.0 directly; do not use that offer to skip preparation. Read [the two upgrade situations](UPGRADE_8.md#1-if-you-are-on-776-or-older), including the manual checks for an installation already updated straight to 8.0. Do not invent an unpublished 8.0 tag or describe historical tools as having current guards. Detached HEAD, diverged forks, no Git history and unsupported storage/layouts need a reviewed manual migration, not a force option.
2. In the installation path, check `stat -c '%u:%g %a %n' data`, and `data/upgrade-prep` the same way only when `test -e data/upgrade-prep` succeeds (it does not exist before the first preparation). On a standard rootful `install.sh` layout `data/` carries the Asterisk group; `agent prepare-8` in 8.0.0 then shows every server item **Not checked** and `agent update` refuses with `Preparation is unavailable`. For CLI 8.0.5, preserve the verified installer layout and check that both directories have the same user and group. For CLI 8.0.0 only, apply the [data directory group steps](UPGRADE_8.md#data-directory-group) (`chgrp 1000 data`, and `data/upgrade-prep` if present) before preparing; change nothing else. With Admin 8.0.0 in an LXC container with lxcfs, use the host CLI route, because the web preflight misreads memory ([#986](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/986)).
3. While still on 7.7.7, a backup is recommended and advisory. First agree the recovery plan with the operator. Without a verified copy, explain: "You have not verified a backup. If the upgrade fails, you may not be able to go back." If the operator chooses the verified-copy route, follow [Make and test a recovery copy](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading): the versioned `ava-upgrade-backup.sh --install ABS --backup ABS --dry-run` checks the proposed installation and private recovery location; reviewed `--apply` must be handed to the operator in their own terminal, inside tmux or screen. The operator, not the assistant, types `CALLS BLOCKED AND FINISHED` and the exact installation path. It stops services that write data before copying source, edits, configuration, SQLite stores, extra Compose files, private Admin state and images. Do not describe this procedure as an online backup or copy only SQLite main files while services can still write journal files. The script generates recovery metadata; never hand-build it. The updater's smaller backup does not cover every custom file, volume or relocated store. Save `$BACKUP/operator-summary.json`, then require the restore script's `--dry-run` to pass on that copy while still on 7.7.7 before calling it a verified recovery path. Use the `TOOLS`, `INSTALL` and `BACKUP` variables defined in the linked recovery-copy procedure in `MIGRATION.md`, original local Docker daemon and root/rootless shell. A package upgrade requires a fresh backup afterwards; do not assume its Docker daemon ID survived. Review the saved running/stopped service set: restore resumes only services running at backup and will not start an engine that was stopped or missing. Review absent configured image aliases before upgrade; if 8.0 creates one, restore refuses rather than automatically deleting or substituting the newer image. Arrange the compatible image recovery plan first.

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

The 7.7.7 and 8.0 CLI plans use these keys (Web adds its own evidence; do not assume identical envelopes):

| Keys | Decision |
| --- | --- |
| `repo_root`, `remote`, `ref`, `current_branch`, `target_branch`, `checkout`, `would_checkout` | Verify the actual installation and intended target; do not silently enable checkout switching. |
| `old_sha`, `new_sha`, `relation`, `code_changed`, `update_available` | Confirm immutable revision and fast-forward/equal/ahead/diverged state. Divergence is a refusal to resolve with the operator. |
| `dirty`, `local_changes`, `would_stash`, `would_overwrite`, `would_abort` | Explain exactly what happens to local edits. Choose retain or abort unless overwrite loss was explicitly authorized and separately backed up. |
| `no_stash`, `stash_untracked` | Confirm whether automatic saving of edits is disabled and whether untracked files are included. Neither setting includes ignored files. Do not change either without reviewing the independent inventory. |
| `local_file_count`, `local_files`, `local_files_truncated` | Account for displaced edits. A truncated list is not a full inventory. |
| `rebuild_mode`, `compose_changed`, `services_rebuild`, `services_restart`, `skipped_services` | Review only selected components, including optional Local AI. A rebuild list does not prove call readiness. |
| `changed_file_count`, `changed_files`, `changed_files_truncated`, `warnings` | Explain changes and outstanding limits; missing optional keys do not prove absence of risk. |

Do not invent `active_calls` in the CLI plan struct. Call-idle authority belongs to the normal running-service checks; a Web plan may separately report call evidence. Unknown/unreachable call state is not zero. Do not parse prose as a replacement for absent machine-readable authority.

Two local commits do not become uncommitted edits because an assistant created them. `relation: diverged` means the fast-forward-only updater cannot combine that history. Follow the complete sequence below instead of forcing the source. A **port** here means adapting a local code change to the new release, not a network port. A custom repository, or fork, may need a different base; stop for the operator if the limited sequence below does not fit.

## Finish a diverged installation

Steps 2 and 4 temporarily change source files mounted into the running engine when you check out the baseline, apply the stash and apply the patches. This is expected within this sequence. Keep calls paused throughout. Only the planned update in step 3 and rebuild in step 5 may replace services. If a container restarts between steps, stop and establish which source and image it is running before continuing. Verify readiness after the step 5 rebuild and its checks.

This is a maintenance procedure for local commits based on **v7.7.7**, not permission to overwrite arbitrary code. First complete the 7.7.7 update and preparation. Changes based on 7.7.6 or older need a separate reviewed port to 7.7.7 before this sequence; do not merely change their base tag. Keep calls paused and agree the recovery plan first. A claimed verified-copy recovery path needs its successful restore dry run. Keep the original branch, commits, patches and exact stash IDs until final verification. Use the existing private `$upgrade_record` directory from the inventory above, moved to durable storage; set `upgrade_record` to that new absolute directory before using the commands below. A Dockerfile change needs explicit review of the new dependencies and build path: it cannot be transferred into a Compose override as a text edit. Stop and ask the operator for an approved adaptation, or an override `build:` section selecting the reviewed Dockerfile/context; do not silently build an older Dockerfile with 8.0 source.

1. **Export committed changes without changing source.** Confirm the real upstream and fetched published tags. Run the following from `$INSTALL`. The ancestor check must succeed; the merge check must print nothing. A different base or merge commits requires a reviewed plan instead of this patch sequence.

   ```bash
   cd "$INSTALL" &&
   git rev-parse HEAD > "$upgrade_record/original-head.txt" &&
   git symbolic-ref --short HEAD > "$upgrade_record/original-branch.txt" &&
   git merge-base --is-ancestor v7.7.7 HEAD &&
   git rev-list --merges v7.7.7..HEAD &&
   git format-patch --binary --full-index --output-directory "$upgrade_record/local-commits" v7.7.7..HEAD
   ```

   Inspect the exported patch names and compare them with the local-commit inventory. Patches can contain credentials; never print them into chat. Stop and ask the operator to approve the exact adaptation and temporary switch before the next modifying action.

2. **Preserve tracked uncommitted edits separately, then start a new branch at v7.7.7.** If tracked staged/unstaged edits exist, use the two stash commands below and record that exact ID. If none exist, skip both commands; do not record an unrelated old stash. This tracked-only stash does not preserve untracked or ignored files; retain them in the agreed private recovery copy before changing source.

   ```bash
   git stash save "ava-before-8 tracked edits" &&
   git rev-parse refs/stash > "$upgrade_record/tracked-stash-id.txt"
   ```

   Create a new branch; this keeps the original branch and its local commits intact and avoids the old tag updater's detached-HEAD refusal:

   ```bash
   git checkout -b "upgrade-v776-$(date -u +%Y%m%dT%H%M%SZ)" v7.7.7
   ```

   If you created the tracked-edit stash, reapply **that exact stash**, retaining the stash record:

   ```bash
   git stash apply "$(cat "$upgrade_record/tracked-stash-id.txt")"
   ```

   Stop on any conflict or unexpected untracked-file collision. Do not force checkout, drop a stash or run a partially merged installation. Review the resulting dirty files; committed custom changes are now held as exported patches, while only the pre-existing uncommitted edits are available for the normal updater's retain policy.

3. **Run preparation and the normal retain update, before reapplying committed patches.** Run `agent prepare-8` on the 7.7.7 installation and resolve the reported items. The update checks fresh state again before admission. Set `RELEASE` to the exact published tag already verified. The operator reviews and authorizes the update separately. On this temporary branch select the tag, not the old divergent branch:

   ```bash
   RELEASE=v8.0.5
   agent update --plan --plan-json --ref "$RELEASE" --local-changes=retain --include-ui=true
   ```

   **Dockerfile checkpoint — before apply:** inspect retained working-tree Dockerfile edits and the exported Dockerfile patches against the selected 8.0 build requirements. A retained old Dockerfile can omit the new dependencies even when the source advances. Stop here until the operator approves a compatible Dockerfile or reviewed override `build:` path; do not defer that decision until after this build. Exported patches not yet reapplied still need review before their later build.

   Confirm engine and Admin rebuild selection, Docker 23+, capacity, zero calls and original Compose settings. Allow the operator guide's 20–60 minutes or longer for this apply; that is a planning range, not a job timeout. The operator then runs:

   ```bash
   agent update --ref "$RELEASE" --local-changes=retain --include-ui=true
   ```

   Follow that job to completion. Inspect the actual source, images and saved edits. If retain reported a conflict or left changes only in a stash, stop; do not silently continue with custom behavior missing. The engine may fail readiness **between steps 3 and 5** when saved configuration references custom code that has not been reapplied yet. This is still not ready for calls. Do not skip checks: stop at that result, record the exact cause and source/images, verify the job has ended, and obtain the operator's approval before continuing the reviewed adaptation. Other or unexplained failures require a separate recovery decision.

4. **Adapt the exported commits one at a time.** `git am` needs a clean tracked working tree. If retained uncommitted edits are present, temporarily stash them again and record the new exact ID:

   ```bash
   git stash save "ava-after-8 retained tracked edits" &&
   git rev-parse refs/stash > "$upgrade_record/retained-stash-id.txt"
   ```

   First run `git var GIT_COMMITTER_IDENT` and review the committer name/email privately. Git may guess an identity, and a root shell may have none. If it is missing or not operator-approved, stop and arrange an approved repository-local identity; do not invent one or change global/root Git settings silently.

   Port approved settings from **committed `config/ai-agent.yaml` edits** into the effective `config/ai-agent.local.yaml` using the reviewed settings workflow; do not apply that base-YAML change with `git am`. Compare release defaults and the local overlay together. If a patch mixes base YAML with code, stop and have that adaptation split/reviewed before applying either part. Do not hand-edit Agents rows or migration markers.

   Review each numbered code patch against 8.0, then run `git am` on **one actual reviewed filename at a time**. For example, replace the filename below with the first file actually exported; do not run it unchanged:

   ```bash
   git am "$upgrade_record/local-commits/0001-reviewed-change.patch"
   ```

   Stop immediately on conflict or failed tests and hand the exact files and decision back to the operator. Do not continue to later patches or resolve conflict markers by guessing. After all approved patches pass their tests, reapply the exact retained-edit stash if you created one:

   ```bash
   git stash apply "$(cat "$upgrade_record/retained-stash-id.txt")"
   ```

   Again stop on conflict. Keep both stash records. A successful patch application is not proof that the custom behavior or dependencies work.

5. **Rebuild the adapted source and finish verification.** Patch review in step 4 has no dependable duration. Budget another build (20–60 minutes or longer) plus the operator guide's 5–10-minute result/test-call checks here; do not count the intermediate update as final verification. Review the normal update plan again with all installed/selected images rebuilt, accounting for Local AI capacity when selected:

   ```bash
   agent update --plan --plan-json --ref "$RELEASE" --local-changes=retain --include-ui=true --rebuild=all
   ```

   It should report the adapted local branch ahead of the release, not diverged; the normal updater keeps those local commits. Confirm the full original Compose files, selected services and reviewed Dockerfile/build settings. Only after the operator approves that plan:

   ```bash
   agent update --ref "$RELEASE" --local-changes=retain --include-ui=true --rebuild=all
   ```

   Verify the actual custom source commit, rebuilt image IDs, original Agent/History/login settings and intended custom behavior. Use the operator's quiet test window, require two-way audio and its new **Call History** record, then report what remains paused. A refusal, missing rebuild, failed test or unknown image is a stop-and-ask point, not permission to use `--skip-check` or a base-file Compose command.

## Apply only the reviewed route

1. Show the operator target SHA/tag, affected services, local-edit policy, maintenance impact, backup location and recovery limits. The normal Web confirmation or explicitly authorized CLI apply follows the preview. For both recovery scripts, hand `--apply` to the operator in their own terminal: the assistant must not type the call-drain or restore phrase on their behalf. Refresh if state changes. Do not handcraft internal retry bindings or approval tokens.
2. Preserve source edits before overwrite. Retain reapplies only clean changes; on conflict keep the saved stash intact and report exact paths. Do not leave a partial merge running, force checkout/reset, delete colliding files or blindly pop a stash. Never hand-edit migration markers, Agents rows or generated/migrated files to make an upgrade pass; use supported editors and migrations.
3. For the initial 7.7.7 → 8.0 update, [upgrade Docker to 23 or later first](UPGRADE_8.md#if-docker-is-older-than-23) and verify the server version. The current checks do not exist in every historical 7.x updater, so complete the 7.7.7 step first. Confirm the executing tool with `agent version`; do not assume its default self-update has already replaced it. The 7.7.7 `agent update-preflight` command checks the selected component set; confirm its help before invoking it. [Capacity and rootless writer checks](UPDATER_PREFLIGHT.md)
4. Keep new calls paused and existing calls finished throughout the build and replacement. Do not use `--rebuild none`, `--skip-check`, active-call overrides, ad hoc source-only mounts or a direct Compose command to evade a refusal. A legitimate custom/manual route needs a reviewed recovery plan, capacity and running-service checks. Backup remains advisory; disclose the recovery limits if none is verified.
5. If an HTTP response is lost, inspect the original durable job before any retry. A job started on 7.7.5 has neither **Retry the build** nor **Review a normal update**. Once it has stopped, fix the reported resource/build failure and begin a fresh normal update for the same reviewed target, or use the verified restore script when running services are uncertain. Do not use its first 7.x-job Rollback button. Only the offered **Retry the build** resumes a positively verified unchanged failed-build binding. Changed, unhealthy or unknown running services needs investigation and a fresh normal review. Never delete pending journals, remove locks, alter saved hashes, cancel live runners or prune running/recovery images.

## Verify and recover honestly

Compare source SHA, actual images and services after apply, failure, rollback and re-upgrade. Verify effective base/local settings, Agent text/tools, login and retained database records. Run normal health checks and only the authorized route/audio test before reopening calls. Avoid logging private configuration, prompts, numbers, tokens or backup contents.

Follow [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade), not improvised Git resets. The first historical 7.x rollback uses the independently verified off-checkout recovery snapshot; its mutable recovery branch is not an immutable authority. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade. The `ava-restore-7x.sh` procedure takes the confirmed absolute `--install` and `--backup` paths; dry-run is the default, and `--apply` requires interactive confirmation. Guarded rollback for jobs started by 8.0 is restricted to the newest eligible job when offered; never apply that rule to the first 7.x-started job. Missing metadata means unverifiable, not necessarily moved. Do not grant a successful job rollback eligibility or change branches to bypass a refusal.

A rollback rebuild is not proof of exact former image digest or database restoration. Preserve post-upgrade business records and obtain a deliberate data-restore decision before rewinding them. Configuration ZIP import is not a full-machine restore: installed Agents and Knowledge have specific preservation/adoption behavior. [Agent migration](MIGRATION.md#agent-greeting-and-prompt), [Knowledge restoration](knowledge-restore.md), [integration backups](INTEGRATION_BACKUPS.md).

The CI recovery rig checks Admin identity and lifecycle within 8.0 and refusal of a 7.7.7 → 8.0 update without Prepare. The 7.7.7 → 8.0 hop itself was qualified once, on 2026-12-06, on the maintainer's FreePBX 17 test installation: `v7.7.7` → `v8.0.0-rc4` (`072938b0`, the exact code of `v8.0.0`), with Prepare for 8.0 recordable, a verified recovery copy and restore dry run, the update job finishing with exit 0 and `agent doctor` reporting no failures. The record is in the [8.0 validation matrix](baselines/golden/v8.0.0-validation-matrix.md#upgrade-and-operator-qualification). That is one installation and one topology; it does not qualify the installation in front of you. Live calls made on it after the hop are recorded in the matrix's [provider table](baselines/golden/v8.0.0-validation-matrix.md#provider--transport-calls): Deepgram, OpenAI Realtime, Google Live and the ElevenLabs agent passed; the local hybrid pipeline failed to start media on two calls and is an open finding.

Report the evidence and remaining limits separately. Source tests and one synthetic rehearsal do not qualify every topology. Never claim a successful call from service health alone, a historical updater guarded, or the release published without verifying those facts. Do not expose private receipts in public documentation or make third-party/provider requests merely to complete an upgrade checklist.

## Stop and hand back

Stop before the next modifying action if any command fails, any preflight refuses, any conflict appears, any unexpected file or local commit is found, or the actual source, Docker server, running services or backup cannot be established. A file the operator did not mention needs a keep/overwrite decision; do not infer consent from a general request to upgrade. Obtain explicit consent for each proposed overwrite after showing what would be lost and where its verified private backup is held. Keep private contents out of that summary. If a job already exists, report and follow that job rather than starting another.

Never delete `data/`, run `docker compose down -v` or `docker system prune`, use `--rebuild none` or `--skip-check` to proceed, force-reset the checkout, or edit FreePBX-managed files or anything under `/etc/asterisk` as part of this upgrade. Do not remove locks, journals, recovery images or saved edits to make a refusal disappear. Ask the operator to resolve the cause through the documented route. If that needs assistance, [get upgrade help](../README.md#community-and-support).

Hand back a short report with:

1. Installation path, source and running-image identities, intended target, and whether work stopped, completed or remains uncertain.
2. Local changes and commits found; what was kept and where it runs; what was overwritten only with consent; unresolved files and decisions.
3. Private recovery snapshot, tools folder (`TOOLS`) and diff-record locations, `operator-summary.json` and `--check-restored` results, and exact saved stash reference if one exists. Do not print their contents or assume a stash exists.
4. The durable job ID/status, checks actually run and their results, remaining readiness limits, and the next action requiring the operator. Health alone does not prove a successful call.

The hand-back must include the **printed host command** and whether **calls are still paused**. After a 7.7.5 restore, logins created only on 8.0 stop working. The historical Admin can drop a custom override during recovery from failed engine readiness; until back on 8.0 use the full generated host command, including any restored-volume override, rather than that Admin restart. Follow [the restore comparison](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) using `bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --check-restored`; do not claim source/image/count or account equivalence from a successful HTTP response alone.
