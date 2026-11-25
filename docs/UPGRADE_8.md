# Upgrade to AVA 8.0

**If you run 7.x, the starting point for this upgrade is v7.7.5.** For an older installation, update to v7.7.5 first and check that it can still answer a call. Then repeat the checks below for the published 8.0 release. Until 8.0 is published, stay on v7.7.5. [7.x migration notes](MIGRATION.md#v774-to-v775)

Allow a quiet window for both the build and the service restart. Build time depends on the images, available memory and which layers are already on the server. Your installed updater controls that step. A 7.x updater still uses its original recovery rules.

## Before you start

1. Identify the installation directory, current version, Docker server and running services. Have the person who manages the server record `git rev-parse HEAD`, `git status --short`, `docker context show` and `docker compose ps`, and the image ID of each running container. For each container listed by Compose, the server administrator can read its image ID with `docker inspect --format '{{.Image}}' CONTAINER`, replacing `CONTAINER` with its name. A version displayed in the browser alone does not identify the running engine image.
2. Set a maintenance window. Prevent new calls using your PBX's routing controls and let current calls finish. AVA checks call activity but does not reserve a call-free window. On a separate inference server, drain every consuming engine; see [split-server update limits](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).
3. Save a private recovery copy **outside the checkout**: source revision and local edits, configuration and secrets, actual database paths using SQLite’s backup facility or a verified backup taken with writers stopped, Compose overrides, and the private Admin volume. Record matching image IDs and retain recovery images. Have the server administrator restore the copy in a separate location and check the restored records before continuing. A browser backup download requires your current password; protect the downloaded archive as private data. Keep that recovery copy alongside the updater’s smaller backup. [Backup boundaries](INTEGRATION_BACKUPS.md)
4. Check disk and memory on the Docker host. Local AI may need a build even if its service was not running. The [capacity guide](UPDATER_PREFLIGHT.md) explains how AVA measures what this build needs. Expand storage or add suitable memory/swap when needed. Keep running images, rollback images and backups.
5. Web updates and rollback need **Docker 23 or later**. Upgrade Docker if necessary, or use the host CLI when its checks pass. The host CLI passed this check on rootless Docker 20.10.24 with overlay2. The older 7.x Web updater can start without making this check.

## If you changed AVA's files

On v7.7.5, the preview can leave off the first letter of an edited filename. Ask the server administrator to compare its list with `git status --short --untracked-files=all` before choosing what to keep. Record ignored local settings and custom files separately.

Keep settings and data separate from source edits in your recovery inventory. Include `.env`, base/local YAML, Compose files and overrides, custom tools/providers, untracked files and fork commits. An automatic backup does not cover every custom file or volume.

Prefer **Retain local changes**. Cleanly applicable tracked edits return on the new version. If they conflict, the saved stash retains them; inspect the named files before restoring anything. Do not apply the whole stash blindly onto a running installation. A failed checkout can leave tracked edits saved in a stash even though the old checkout remains.

**Overwrite local code changes** deliberately discards tracked source edits; it is not a lossless source backup. Make and verify your independent copy first. Untracked files can block checkout when a new release introduces the same path. Divergent forks, detached HEAD and installations without Git history need an installation administrator's reviewed migration, not a forced checkout. Keep the original installation intact until replacement and recovery are verified.

## Route 1: Updates in the browser

1. Sign in as an administrator and open **System → Updates**. Select **Check updates**, then **Stable (latest release tag)** under **Select Target + Preview**. Check the version shown. If you still need v7.7.5 and Stable shows a newer release, use the host CLI steps to select v7.7.5 explicitly.
2. Read **Will rebuild**, **Will restart**, **Skipped** and the changed files. Keep the Admin update selected for the normal paired upgrade. Resolve local-change choices and resource errors. Do not enable the active-call override for routine upgrades.
3. Select **Proceed**, review the exact target and service list in the confirmation, and confirm once. Keep the job ID. If the page loses its connection, reopen **Recent Runs → Follow job** to see whether work is still running.
4. Follow that job until it shows a result. Continue with the checks below even when it reports success. On a historical first leg, use that version's controls and the recovery limits below; newer labels and guards may be absent.

## Route 2: Host CLI

1. On the server, open the installation directory as its normal operator. Check `agent update --help` for the **installed** binary's options. v7.7.5 supports the plan and local-change policy below; older versions may differ.
2. Run `agent update --plan --plan-json --ref v7.7.5` for the first leg, or replace the ref with the exact published 8.0 tag for the next leg. Read the target, local changes, rebuilds, restarts and warnings. A plan fetches Git refs; it is not a build or apply.
3. On a guarded CLI, run `agent update-preflight --services ai_engine,admin_ui`, adjusting the list to the plan and adding `local_ai_server` only when selected. This command is not available in historical 7.x binaries. Resolve its refusal rather than bypassing it.
4. Apply the same reviewed target with `agent update --ref <published-tag> --local-changes=retain --include-ui=true`. Replace `<published-tag>` before running. If anything changed since the plan, stop and review again. [CLI options and recovery](CLI_TOOLS_GUIDE.md#safe-updates)

## Route 3: Manual migration with a server administrator

1. Use this route for unsupported/custom layouts, relocated databases, a fork or missing Git history. Inventory actual mounts and take coherent backups of the configured stores. Keep the original source, images and private state recoverable.
2. Prepare the exact published source separately, review differences and map your supported configuration and data into it. Resolve custom-code conflicts before starting it. Do not use `git reset --hard`, forced checkout or a blind `git pull` over local work.
3. Have the administrator review the selected services and use the [installation/build procedure](INSTALLATION.md) with your actual Compose files. Build replacements before recreation and check call activity again before changing runtime services. A manual Git/Compose sequence bypasses the updater's backup, approval, resource and recovery checks; it has no equivalent automatic safety guarantee.
4. Verify source, actual images, effective settings and retained records before reopening calls. A source bind mount plus recreation without a build can run new code with old dependencies. At zero active calls, the normal engine repair in a standard installation is `docker compose up -d --build ai_engine`; custom Compose layouts need their matching invocation.

## Check the result before reopening calls

1. Compare the intended commit with `git rev-parse HEAD`, and inspect actual container/image IDs and `docker compose ps`. A working old UI or an unchanged healthy container does not prove replacement succeeded.
2. Sign in, review Home's connection checks, open existing Agents and Call History, and compare effective greetings, prompts, selected tools and routing with your saved inventory. Review base and local overrides together. For a tool that should stay off, open the agent’s tool settings and confirm that access is still denied.
3. Review Knowledge health if used, then perform your approved phone-route/audio test. A healthy container, successful build or Local AI models warning is not proof of model or call readiness. Resume routing only after these checks pass.

## If something goes wrong

| What you see | What to do next |
| --- | --- |
| Disk, memory, Buildx or job-directory refusal | Follow the measured message and [preflight guide](UPDATER_PREFLIGHT.md). Repair only the affected environment/directory for the normal writers; do not make the checkout world-writable or prune recovery images. |
| Local changes or checkout conflict | Preserve the saved stash and original files; review the reported conflict with your administrator. Do not force checkout or restore a partly merged tree into service. |
| Build failed, source already advanced | Running images may still be old. Keep the failed update and its saved build details. Open the failed run and use **Retry the build** if AVA offers it. It is capped after three failed retries. [Failed-build recovery](UPDATER_RECOVERY.md#failed-builds-and-unhealthy-replacement-services) |
| Replacement unhealthy or runtime uncertain | Check which services are running and whether the earlier updater has stopped. **Review a normal update** lets you see a fresh plan before you decide whether to run it. |
| Starting/running job appears stuck | Follow the same job. Use the [cancellation procedure](UPDATER_RECOVERY.md) only when offered. Cancellation does not kill a runner or roll back. Leave the saved update and its lock files in place. |
| Historical updater says stash conflict after build failure | Read the end of the log: configuration restoration may have succeeded before the build failed. Preserve the stash and diagnose the build, including memory. [Historical recovery](MIGRATION.md#if-an-older-web-updater-reports-a-stash-conflict-during-an-image-build) |

### Go back to the previous version

1. Keep new calls paused. Save any calls, account changes or settings created since the upgrade. Restoring older data can erase newer records.
2. **If the original updater was 7.x**, have the server administrator follow the [supervised rollback procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) using the verified copy kept outside the installation. This also applies when the first upgrade failed before changing the source. The old job’s Rollback button can point to a version that has since changed.
3. **On the guarded 8.0 updater**, open the newest run. A failed, cancelled or validation-failed update can offer **Rollback** when AVA can verify its backup. A successful run does not offer this action. Check the version and backup shown. If the action is missing, keep the job ID and ask your server administrator to follow the supervised procedure. Selecting an earlier run can restore the wrong version.
4. Verify the running images, configuration, existing agents and call history, then place an approved test call. Automatic rollback does not restore every database, external action or exact image. Consult the [recovery limits](INTEGRATION_BACKUPS.md) before restoring any data.

## What changes in 8.0

- **Agents own conversation text where safe.** Review greeting/prompt ownership in Agents rather than editing former Context defaults. Existing Agents are not updated by hand-editing old Context YAML. Hosted personas retain their provider ownership. [Migration details and retired keys](MIGRATION.md#agent-greeting-and-prompt)
- **Settings use Save Changes.** Pipeline selection is staged until saved; Environment has a separate pending apply action for earlier changes. [UI changes](MIGRATION.md#admin-ui-changes)
- **Knowledge is optional and granted per Agent.** Rebuild the engine for its dependencies. Configuration import preserves the installed vault; separate note restoration requires extraction and deliberate adoption, not a ZIP import overwrite. Hosted ElevenLabs setup has additional limits. [Knowledge](knowledge.md)
- **AVA Bot and Ask AVA use the signed-in/linked person's permissions.** Ask AVA and typed Agent tests require the supported same-host Admin/engine pairing; separate-host deployments are not qualified for them. Chat approval is on by default and has installation-wide limits; review it before linking a channel. [Bot operations](ava-bot.md#control-changes-from-a-direct-chat)
- **AVA Bot is optional and non-MIT** (Elastic License 2.0); the default-enabled component runs separately from MIT Core. Review [licensing](../README.md#licensing) and the bot controls before enabling channels. To stop it in the standard Compose installation, set `AVA_BOT_ENABLED=false` in the effective installation environment and run `bash scripts/optional-bot.sh` from that checkout. The helper stops only `ava_bot`; use your actual Compose environment/override. Verify it is stopped. Turning off chat approval alone does not stop the bot container.

For a fork, split-server installation, GPU host or remote PBX, keep the recovery plan for that installation and verify a call through its actual route before returning it to service.
