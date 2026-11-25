# Upgrade to AVA 8.0

**If you run 7.x, the starting point for this upgrade is v7.7.5.** For an older installation, update to v7.7.5 first and check that it can still answer a call. Then repeat the checks below for the published 8.0 release. Until 8.0 is published, stay on v7.7.5. [7.x migration notes](MIGRATION.md#v774-to-v775)

Allow a quiet window for both the build and the service restart. Build time depends on the images, available memory and which layers are already on the server. Your installed updater controls that step. A 7.x updater still uses its original recovery rules.

## Before you start

Allow about 10–30 minutes for backup preparation, 20–60 minutes or longer for the update, and 5–10 minutes for checks and an approved test call. Large data copies or a first Local AI build can take much longer. Keep calls routed elsewhere until verification succeeds. You can follow these steps yourself if you manage the server; otherwise use **your server administrator**.

1. Open a terminal on the Docker host and enter the installation directory: `cd /absolute/path/to/AVA`. Run `pwd` and `git rev-parse HEAD`. You will see its absolute directory and a 40-character source commit. Record both privately. Do not use a different checkout just because it shows the same version.
2. Record local files: `git status --short --untracked-files=all --ignored`. Save the inventory and local commits using the [recovery-copy commands](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). The list includes ignored settings; do not paste credentials or private patches into chat.
3. Record running services: `docker compose ps`. You will see service names and whether they are running. Use the same project, environment and extra Compose files as the existing installation. If these are unfamiliar, stop for your server administrator rather than create another project.
4. Check Docker: `docker version --format '{{.Server.Version}}'`. **8.0 browser updates and rollback will refuse Docker older than 23.** Upgrade Docker or use the host CLI route only when its checks pass. The older 7.x browser updater may start without this protection.
5. Check free disk on the actual Docker host: `docker info --format '{{.DockerRootDir}}'` shows the image-storage directory. Run `df -h . /PATH/PRINTED/BY/THAT/COMMAND`, replacing that path. You will see available space for the installation and images. A remote Docker server or separate disk needs its own measurement; your laptop's free disk is not the server's.
6. Check memory on the Linux Docker host: `free -h`. You will see available memory and swap. A selected local provider can require a Local AI build even if its service was not running. Review the [capacity guide](UPDATER_PREFLIGHT.md); resolve a refusal by adding suitable resources, not deleting recovery images or bypassing checks.
7. Use the PBX's normal routing controls to prevent new calls, then wait for current calls to finish. The updater checks activity but cannot keep new calls from arriving. On a separate inference server, stop work from every consuming engine too; see [separate-server limits](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).
8. Make the [complete recovery copy](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). Follow its numbered commands to stop writers, copy the **entire installation** including `.git`, `.env`, user code, `config/`, `data/` and credentials, save private named volumes and exact images, and test the copy. Keep it outside the installation. It produces the exact inputs for the restore procedure below. A configuration download or the updater's smaller backup is not a substitute.
9. Check the saved source, SQLite integrity, original Agent/History records, accounts and archive checksums using that procedure. You should see successful checks and the expected records in the copy. Stop if anything is missing or a custom storage path is uncertain. Restart only the previously running services as instructed, leaving new calls paused.
10. Open **System → Updates** and record the current version/commit. Record that version before applying; as soon as the update starts, record the **Job:** ID and its timestamp. The browser does **not** provide a reliable “Started by: AVA 7.7.5” label: keep this record to recognise that first 7.x-started job later. The target shown in a run is the destination, not the version that started it.

## If you changed AVA's files

On v7.7.5, the preview can leave off the first letter of an edited filename. Compare it with `git status --short --untracked-files=all --ignored` before choosing what to keep. The 8.0 correction preserves the original paths; filenames that are not UTF-8 can still appear replaced in JSON. Keep the actual files and Git inventory in the recovery copy.

| If you changed… | What the updater does | What you should do |
| --- | --- | --- |
| `config/ai-agent.yaml` | Moves supported operator differences into `config/ai-agent.local.yaml` and returns the base file to the release's defaults. Empty-map/deletion choices may need review. | Compare your effective settings after upgrade; keep the original copy. |
| `.env`, `config/ai-agent.local.yaml`, `config/users.json`, `contexts/` | Restores these protected operator settings after the source update. | Back them up independently and verify them afterwards; a successful file copy does not prove the effective settings. |
| Tracked application code, `docker-compose.yml` or a `Dockerfile` | With **retain**, reapplies edits only when they fit. On a conflict it can continue with release code while your edits remain in Git's saved-changes record (called a **stash**). | Review which code is actually running. Conflicting Compose/build edits may exist only in that record, not in the active release. A customized engine Dockerfile can break the 8.0 build. |
| Untracked/ignored files, custom providers/tools, extra Compose files or local commits | Not all are covered by the updater's backup or the normal tracked-edit policy. An untracked name can block a new release file. | Keep the full recovery copy and inventory. Stop for a fork/custom-layout review instead of forcing checkout. |
| Database, Knowledge, recordings or private state outside the installation | The default directory copy cannot capture an unmapped external path or volume. | Follow the separate-storage conditions in the backup procedure before proceeding. |

**ask** asks what to do with local edits (an unattended run may stop); **retain** saves and tries to reapply them; **overwrite** deliberately discards tracked code edits; **abort** stops when local edits are present. Prefer retain after reviewing the inventory. None is a complete backup or permission to overwrite unmentioned files.

To inspect saved changes after a conflict, run `git stash list`. Match its timestamp/message to the job log, record that exact stash ID, then use `git stash show --stat STASH_ID` and `git stash show -p STASH_ID > /PRIVATE/RECOVERY/PATH/stash-review.patch` with the recorded ID. The patch is private and may contain secrets. Do not blindly run `git stash pop` or apply it to running services. Ask your server administrator about untracked entries or ambiguous records.

## Route 1: Updates in the browser

1. Sign in as an administrator and open **System → Updates**. Select **Check updates**, then **Stable (latest release tag)** under **Select Target + Preview**. Check the version shown. If you still need v7.7.5 and Stable shows a newer release, use the host CLI steps to select v7.7.5 explicitly.
2. Read **Will rebuild**, **Will restart**, **Skipped** and the changed files. Keep the Admin update selected for the normal paired upgrade. Resolve local-change choices and resource errors. Do not enable the active-call override for routine upgrades.
3. Select **Proceed**, review the exact target and service list in the confirmation, and confirm once. Keep the job ID. If the page loses its connection, reopen **Recent Runs → Follow job** to see whether work is still running.
4. Follow that job until it shows a result. Continue with the checks below even when it reports success. For a job started on 7.x, use that version's controls and the recovery warning below; newer controls may be absent.

## Route 2: Host CLI

1. On the server, open the installation directory as its normal operator. Check `agent update --help` for the **installed** binary's options. v7.7.5 supports the plan and local-change policy below; older versions may differ.
2. Run `agent update --plan --plan-json --ref v7.7.5` for the first update, or replace the ref with the exact published 8.0 tag for the next leg. Read the target, local changes, rebuilds, restarts and warnings. A plan checks available version names with Git; it is not a build or apply.
3. On the 8.0 CLI, run `agent update-preflight --services ai_engine,admin_ui`, adjusting the list to the plan and adding `local_ai_server` only when selected. This command is not available in the installed 7.x binary. Resolve its refusal rather than bypassing it.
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
| Disk, memory, image-builder or job-directory refusal | Follow the measured message and [preflight guide](UPDATER_PREFLIGHT.md). Repair only the affected environment/directory for the normal writers; do not make the checkout world-writable or prune recovery images. |
| Local changes or checkout conflict | Preserve the saved stash and original files; review the reported conflict with your administrator. Do not force checkout or restore a partly merged tree into service. |
| Build failed, source already advanced | Running images may still be old. Keep the failed update and its saved build details. Open the failed run and use **Retry the build** if AVA offers it. It is capped after three failed retries. [Failed-build recovery](UPDATER_RECOVERY.md#failed-builds-and-unhealthy-replacement-services) |
| Replacement unhealthy or runtime uncertain | Check which services are running and whether the earlier updater has stopped. **Review a normal update** lets you see a fresh plan before you decide whether to run it. |
| Starting/running job appears stuck | Follow the same job. Use the [cancellation procedure](UPDATER_RECOVERY.md) only when offered. Cancellation does not kill a runner or roll back. Leave the saved update and its lock files in place. |
| 7.x updater says stash conflict after build failure | Read the end of the log: configuration restoration may have succeeded before the build failed. Preserve the stash and diagnose the build, including memory. [7.x recovery](MIGRATION.md#if-an-older-web-updater-reports-a-stash-conflict-during-an-image-build) |

### Go back to the previous version

1. Keep new calls paused. Decide whether to restore the older accounts/data or retain newer records. The complete fallback preserves the newer directory and volumes for review; it does not merge old and new databases.
2. **Do not press Rollback on the first job started while AVA was 7.x**, even if that button appears. Match your saved **Job:** ID with the run you started on 7.x; in **Recent Runs**, use the **When** and **Branch** columns to locate it. **Follow job** is available for a running/stale job, not every completed row. Its Target is the version it tried to install; neither that target nor the current version card proves which updater started it. If the record is missing, stop for your server administrator.
3. Use the [numbered supervised restore](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the exact recovery copy made above. It verifies the recorded source first, stops writers, preserves the entire newer installation, restores the old source/configuration/data and private volumes separately, loads the saved images, and checks the result. Use this path after a successful upgrade too: a successful 8.0 run does not offer a Rollback button.
4. For an update started by 8.0, **Rollback** may be offered only on the newest eligible failed, cancelled or validation-failed run. Older backups can be refused after re-upgrade because their saved source no longer matches. Keep those backups; do not move branches, edit job records or choose an earlier job to make recovery run. If no action is offered, use your server administrator and the same verified-copy procedure.
5. Before reopening calls, confirm the expected version/commit in Updates, exact running image IDs, original Agent settings, accounts and Call History. Make the approved test call and verify its route/audio/result. Neither a working browser nor source restoration proves telephone service. [Recovery limits](INTEGRATION_BACKUPS.md)

## What changes in 8.0

- **Home can show an upgrade checklist.** It appears for the first 30 days only when AVA can positively identify a 7.x Agent-database upgrade. Fresh installations, older upgrades and installations whose origin cannot be established do not show it. “I have reviewed the agent settings” records the review for the installation; “Hide for all administrators” hides the card for everyone. Linking your own chat hides only your personal link step. Asterisk completion needs current connected, dialplan and self-test evidence; a checklist is not a call-readiness guarantee.
- **Agents own conversation text where safe.** Review greeting/prompt ownership in Agents rather than editing former Context defaults. Existing Agents are not updated by hand-editing old Context YAML. Hosted personas retain their provider ownership. [Migration details and retired keys](MIGRATION.md#agent-greeting-and-prompt)
- **Settings use Save Changes.** Pipeline selection is staged until saved; Environment has a separate pending apply action for earlier changes. [UI changes](MIGRATION.md#admin-ui-changes)
- **Knowledge is optional and granted per Agent.** Check that `ai_engine` is listed under **Will rebuild**; the updater rebuilds it for the required dependencies. Configuration import preserves the installed vault; separate note restoration requires extraction and deliberate adoption, not a ZIP import overwrite. Hosted ElevenLabs setup has additional limits. [Knowledge](knowledge.md)
- **AVA Bot and Ask AVA use the signed-in/linked person's permissions.** Ask AVA and typed Agent tests require the supported same-host Admin/engine pairing; separate-host deployments are not qualified for them. Chat approval is on by default and has installation-wide limits; review it before linking a channel. [Bot operations](ava-bot.md#control-changes-from-a-direct-chat)
- **AVA Bot is optional and non-MIT** (Elastic License 2.0); the default-enabled component runs separately from MIT Core. Review [licensing](../README.md#licensing) and the bot controls before enabling channels. To stop it in the standard Compose installation, set `AVA_BOT_ENABLED=false` in the effective installation environment and run `bash scripts/optional-bot.sh` from that checkout. The helper stops only `ava_bot`; use your actual Compose environment/override. Verify it is stopped. Turning off chat approval alone does not stop the bot container.

For a fork, split-server installation, GPU host or remote PBX, keep the recovery plan for that installation and verify a call through its actual route before returning it to service.
