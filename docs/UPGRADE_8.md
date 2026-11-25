# Upgrade to AVA 8.0

**Start the 8.0 upgrade from v7.7.5.** If you run an older version, follow the [v7.7.5 upgrade procedure](INSTALLATION.md#upgrade-to-v775-existing-checkout), then check that it can still answer a call. Repeat the checks below for the published 8.0 release. Until 8.0 is published, stay on v7.7.5.

Allow about 10–30 minutes for recovery-copy preparation, 20–60 minutes or longer for the update, and 5–10 minutes for verification and an approved test call. Large copies or the first Local AI build can take longer. If any step is unclear or fails, stop and [get upgrade help](../README.md#community-and-support). Keep credentials and private logs out of public help requests.

A **checkout** is the installation's source-code directory. A **Compose project** is the group of containers Docker manages as this installation. An **override** is an extra Compose settings file. Use the same installation, project and settings files throughout; another copy can show the right version while the actual phone service remains unchanged. If a command needs `sudo` and you are already logged in as root, omit `sudo`; minimal root installations may not provide it.

## Before you start

1. Open a terminal on the server running AVA, then enter `cd /absolute/path/to/AVA`, replacing the path. Run `pwd -P` and `git rev-parse HEAD`. Record the absolute installation path and 40-character source commit privately.
2. Run `git status --short --untracked-files=all --ignored`. Save this inventory and local commits using the [recovery-copy procedure](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). The list includes ignored settings; do not paste their contents or private patches into chat.
3. Run `docker compose ps` and `docker compose ls`. Record this installation's services and project name. The standard v7.7.5 project is `asterisk-ai-voice-agent`; a custom installation may differ. Keep any extra Compose files, including `docker-compose.override.yml`, in every matching command. The recovery scripts identify storage for you: a standard v7.7.5 installation has no separate Docker-managed named volumes, so its saved named-volume list is empty.
4. Run `docker version --format '{{.Server.Version}}'`. **For the v7.7.5 → 8.0 upgrade, upgrade Docker to 23 or later first if this reports an older version.** Follow the [Docker prerequisite steps below](#if-docker-is-older-than-23), then repeat this check. The 8.0 browser updater refuses an older/unverified version; the installed 7.x updater may start without that protection. Do not rely on a CLI self-update to add a check to a job already started by 7.x.
5. Run `docker info --format '{{.DockerRootDir}}'`. This prints where Docker stores images on its server. Run `df -h . /PATH/PRINTED/BY/THAT/COMMAND`, replacing the second path. Read the **Avail** column for both the installation and image storage. If Docker runs on another server, measure there; your laptop's free space does not count.
6. Run `free -h` on that Linux server. Read available RAM and free swap; swap is disk space Linux can use when RAM is full. Review the planning numbers below. Add the resources named by a refusal before retrying; do not delete images needed for recovery.
7. Pause new calls using the [FreePBX steps below](#pause-new-calls), then wait for existing calls to end. The updater can observe call activity but cannot stop new callers arriving. On a separate inference server, also stop work from every engine using it; see [separate-server limits](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).
8. Follow [Make and test a recovery copy](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). Run the published tag's `scripts/ava-upgrade-backup.sh` with `--install ABS --backup ABS --dry-run`, replacing both `ABS` values with the confirmed installation and a new private recovery path outside it. The procedure explains how to obtain the script without changing the installed source. The dry run shows what will be copied and any refusal; it does not stop services or create the recovery copy.
9. After reviewing that plan, replace `--dry-run` with `--apply` using the same script and paths and answer its interactive confirmation. It stops writers, copies the full installation and required separate storage, records exact images, generates its recovery files and verifies the copy. Do not hand-create a volume list, project name or image settings file. A configuration download or the updater's smaller backup is not a substitute. Follow the script's result; if it fails, keep calls paused and use its recovery instructions.
10. Complete the recovery procedure's source, database, account, image and checksum checks. Compare the saved Agent and History records with the original inventory. Restart only the services that were previously running, as instructed, leaving new calls paused.
11. Open **System → Updates** and record the current version/commit. When the update starts, also record its **Job:** ID and time. There is no reliable “Started by: AVA 7.7.5” label. These records identify the first job started on 7.x; the destination shown as Target does not identify which updater started it.

### Capacity numbers to check

| Selected build | Docker image-storage planning allowance | Example refusal |
| --- | --- | --- |
| Engine + Admin | 12 GiB free | 11 GiB is below this allowance. |
| Engine + Admin + Local AI | 28 GiB free | 27 GiB is below this allowance. |
| Local AI memory | At least 8 GiB of available RAM + free swap; at least 3.5 GiB installed RAM | 7 GiB available, or less than 3.5 GiB installed RAM, is insufficient. |

Also allow at least 2 GiB for snapshots, or twice their measured inputs if larger. Add this to the image allowance when both use the same disk: the minimum engine + Admin example is then 14 GiB, not 12 GiB. Larger databases, simultaneous work and different builds need more. Meeting one number does not prove that the complete check or a call will succeed. The 8 GiB memory check applies when Local AI is selected, even if that service was stopped. [How AVA calculates capacity](UPDATER_PREFLIGHT.md)

### If Docker is older than 23

1. Make and verify the private recovery copy before changing server packages. Keep calls paused during package maintenance.
2. Read `cat /etc/os-release` to identify the Linux distribution. Follow Docker's official upgrade instructions for [Debian](https://docs.docker.com/engine/install/debian/#upgrade-docker-engine) or [Ubuntu](https://docs.docker.com/engine/install/ubuntu/#upgrade-docker-engine), using its package-repository method. For another distribution, use [Docker's matching platform guide](https://docs.docker.com/engine/install/) or [get upgrade help](../README.md#community-and-support). Do not use removal instructions that delete Docker data.
3. Run `docker version --format '{{.Server.Version}}'` again. It must report 23 or later before this 7.7.5 → 8.0 route continues. Check `docker compose version` and `docker buildx version` too; repair a missing build tool before updating AVA.
4. Confirm the existing AVA services still run with `docker compose ps`, then return to the preview. The installed 7.7.5 CLI does not provide `agent update-preflight`; this guide does not depend on whether its default CLI self-update happens to supply a newer binary. Run that check only after `agent update-preflight --help` confirms it exists.

### Pause new calls

1. In FreePBX, open **Connectivity → Inbound Routes** and select the route that currently sends calls to AVA. Record its current **Set Destination** choice privately.
2. Change that destination to an existing staffed ring group or voicemail that you have agreed to use during maintenance. Select **Submit**, then **Apply Config**. Do not invent a destination or change another route. If unrelated FreePBX changes are pending, have them reviewed before applying configuration.
3. Wait for existing AVA calls to finish. Keep this temporary destination during the update or restore and the technical checks.
4. Once those checks pass, use the agreed quiet test window: return to the same route, restore its recorded destination, **Submit** and **Apply Config**, then place the approved test call. This controlled test briefly opens the real route; do not start another update during it.
5. If the call fails, put the temporary destination back, **Submit** and **Apply Config**, and [get upgrade help](../README.md#community-and-support). Keep the normal route only after the call verifies the intended agent and two-way audio.

## If you changed AVA's files

On v7.7.5, the preview can leave off the first letter of an edited filename. Compare it with `git status --short --untracked-files=all --ignored`. The 8.0 correction preserves original paths; names that are not UTF-8 can still appear replaced in JSON. Keep the actual files and Git inventory in the recovery copy.

| If you changed… | What the updater does | What you should do |
| --- | --- | --- |
| `config/ai-agent.yaml` | Moves supported operator differences into `config/ai-agent.local.yaml` and returns the base file to release defaults. Empty-map/deletion choices may need review. | Compare effective settings afterwards; keep the original copy. |
| `.env`, `config/ai-agent.local.yaml`, `config/users.json`, `contexts/` | Restores these protected operator settings after the source update. | Verify the effective settings afterwards; a copied file alone does not prove they are active. |
| Tracked code, `docker-compose.yml` or a `Dockerfile` | **retain** reapplies edits only when they fit. On conflict, release code can run while edits remain in Git's saved-changes record (a **stash**). | Review what is actually running. Move an intended deployment change into a reviewed extra Compose file where possible, or stop and [get upgrade help](../README.md#community-and-support). An edited engine Dockerfile needs review before the 8.0 build. |
| Untracked/ignored files, custom providers/tools, extra Compose files or local commits | The tracked-edit policy and updater backup do not cover every file. Local commits can prevent a normal update. | Keep the complete recovery copy. Use the review route below instead of forcing the source to change. |
| Databases, Knowledge, recordings or private state outside the installation | A directory copy alone cannot capture unmapped storage. | Follow the separate-storage conditions in the recovery procedure. A **bind mount** is a host directory supplied to a container; a **named volume** is storage managed separately by Docker. Both need their actual location identified. |

**ask** asks what to do with edits; **retain** saves and tries to reapply them; **overwrite** discards tracked code edits; **abort** stops when local edits exist. Prefer retain after reviewing the inventory. None is a complete backup or permission to overwrite unmentioned files. Retain does not resolve commits already made by an assistant: local commits plus new release commits can produce **diverged**, which the fast-forward-only updater refuses.

To inspect saved changes, run `git stash list`. Match the job's time/message, then use `git stash show --stat STASH_ID` and `git stash show -p STASH_ID > /PRIVATE/RECOVERY/PATH/stash-review.patch` with that exact ID and an existing private destination. The patch may contain secrets. Do not blindly run `git stash pop` or apply it to running services. If the record is unclear, [get upgrade help](../README.md#community-and-support).

## Route 1: Updates in the browser

1. Sign in as an administrator and open **System → Updates**. Select **Check updates**, then **Stable (latest release tag)** under **Select Target + Preview**. Check the displayed version. If you still need v7.7.5 and Stable shows something newer, select v7.7.5 explicitly through the host CLI route.
2. Read **Will rebuild**, **Will restart**, **Skipped** and the changed files. Check that `ai_engine` is listed under **Will rebuild**; 8.0 needs its rebuilt image, including the new dependencies. Keep Admin selected for the normal paired upgrade. Resolve file/resource errors; do not enable the active-call override for routine upgrades.
3. Select **Proceed**, review the target and services, and confirm once. Keep the job ID. If the connection drops, reopen **Recent Runs → Follow job** to check whether that same job is still working.
4. Follow it to a result, then verify the installation below. A job started on 7.7.5 still uses 7.7.5's controls; it does not gain the new 8.0 retry, review or recovery controls halfway through.

## Route 2: Host CLI

1. Open the confirmed installation directory as its normal operator. Run `agent update --help` to check this binary's options.
2. Run `agent update --plan --plan-json --ref v7.7.5` for the first leg, or substitute the exact published 8.0 tag for the next leg. Here **ref** means the named release being selected. Read the target, edits, rebuilds, restarts and warnings. This checks Git state; it does not build or apply.
3. When `agent update-preflight --help` confirms the current binary has the command, run `agent update-preflight --services ai_engine,admin_ui`, adding `local_ai_server` only if selected by the preview. This is a resource/permission check, not an update. It does not exist in the installed 7.7.5 binary. The Docker prerequisite above applies before the 8.0 leg regardless of CLI self-update.
4. Apply the same reviewed target with `agent update --ref <published-tag> --local-changes=retain --include-ui=true`, replacing `<published-tag>` before running. If anything changed since the preview, review again. [CLI options and recovery](CLI_TOOLS_GUIDE.md#safe-updates)

## Route 3: Review a customized installation

Use this route when an assistant changed code, the installation has local commits, storage moved, or the normal updater refuses. It begins with read-only review, not a command that overwrites the installation.

1. Keep the full recovery copy and private file inventory. Run `git remote -v`, `git log --oneline origin/main..HEAD` and `git status --short --untracked-files=all --ignored` from the confirmed installation. Do not share a remote URL containing a credential. If `origin/main` is absent or not the actual upstream, stop and [get upgrade help](../README.md#community-and-support).
2. Once the release is published, run `git fetch origin tag <published-8.0-tag>`, replacing the placeholder. This obtains the release without switching the installed source. Run `git rev-list --left-right --count HEAD...<published-8.0-tag>` and `git diff --stat HEAD <published-8.0-tag>`. Two nonzero counts mean both sides have their own commits. For example, two local commits and three release commits show `2 3`; a normal fast-forward update cannot combine them.
3. Review each local change against the release in a separate working copy. Move a supported deployment change from an edited Compose file or engine Dockerfile into a reviewed extra Compose file, or stop for a specific migration plan. Do not run `git reset --hard`, force checkout or blindly pull over local work. A custom code port needs its own tests; the **retain** option cannot resolve committed history.
4. Use the [installation/build procedure](INSTALLATION.md) only after that plan identifies the exact source, extra Compose files, storage and selected services. Explicit `-f` options stop Docker from automatically loading `docker-compose.override.yml`; include that file explicitly when needed. Build before replacing services and check for calls again afterwards. There is no universal apply command for an unknown fork or storage layout.
5. Verify the source, actual images, settings and records below before reopening calls. Replacing source without building can leave new code using old dependencies. For an otherwise standard installation at zero calls, the engine repair is `docker compose up -d --build ai_engine`; a custom installation needs the exact extra files from its reviewed plan.

## Check the result before reopening calls

1. Replace `<published-tag>` with the selected release name before running `git rev-parse <published-tag>^{commit}`, then run `git rev-parse HEAD`. They should identify the reviewed source, accounting for an explicitly reviewed custom code port.
2. Run `docker compose ps` and `docker compose images`. For exact IDs, run `docker inspect --format '{{.Name}} {{.Image}}' $(docker compose ps -q)`. You should see the intended services and their running `sha256:` image IDs. Use the original project and all extra Compose files. Compare with the saved IDs after a restore; a healthy old container does not prove the update replaced it.
3. Sign in and compare Agents, active/default choices, greetings, prompts, tools and Call History with the recovery inventory. Check base and local settings together. Confirm that tools meant to stay off remain denied.
4. Review Knowledge health if used, then follow the [controlled phone-test step](#pause-new-calls) to temporarily restore the real route and perform the approved call. Container health, a build result or a Local AI warning is not proof of call readiness. Leave the normal route in place only if that test succeeds; otherwise return to the temporary destination.

## If something goes wrong

| What you see | What to do next |
| --- | --- |
| Disk, memory, build-tool or job-directory refusal | Follow the measured message and [capacity guide](UPDATER_PREFLIGHT.md). Repair the named resource or permissions; do not make the directory world-writable, delete recovery images, or use a general Docker cleanup. |
| Local-file conflict or **diverged** | Preserve the original files and stash. Use Route 3 and [get upgrade help](../README.md#community-and-support); do not force checkout or run a partly merged tree. |
| **First job started on 7.7.5:** build failed | Keep the failed job log and recovery copy. The 7.7.5 page has no **Retry the build** or **Review a normal update**. Confirm the job stopped, fix the space/memory/build error named in its log, then start the same selected update again through its normal preview and confirmation. This is a new update attempt. If the running state is uncertain, use the verified restore script below instead. **Do not press that first job's Rollback button.** |
| **Job started on 8.0:** build failed, existing runtime unchanged | Use **Retry the build** only if offered on that failed run. After three failed retries, investigate the cause. Keep its saved build record. [Failed-build recovery](UPDATER_RECOVERY.md#failed-builds-and-unhealthy-replacement-services) |
| **Job started on 8.0:** replacement unhealthy or uncertain | Establish which services are running and that the previous updater stopped. **Review a normal update** opens a fresh preview; it does not repair the runtime by itself. If that control is absent, keep the evidence and [get upgrade help](../README.md#community-and-support). |
| Job appears stuck | Follow that same job. Use the [cancellation procedure](UPDATER_RECOVERY.md) only if the installed version offers it. Cancellation does not kill a working updater or restore source/data. Leave locks and saved jobs in place. |
| 7.x says stash conflict after build failure | Read the end of the log: configuration restoration may have succeeded before the build failed. Preserve the stash and diagnose the actual build error. [7.x recovery](MIGRATION.md#if-an-older-web-updater-reports-a-stash-conflict-during-an-image-build) |

### Go back to the previous version

1. Keep new calls paused. Decide whether to restore the older data or retain newer records. The complete restore preserves the newer installation for review; it does not merge databases.
2. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Match your saved **Job:** ID and start time to **Recent Runs**. Its Target is the intended destination, not proof of the updater version that started it. If you cannot identify it, [get upgrade help](../README.md#community-and-support).
3. Follow the [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) using the published tag's `scripts/ava-restore-7x.sh --install ABS --backup ABS --dry-run`. Use the original installation path and the verified recovery copy. Read its plan; only after reviewing it replace `--dry-run` with `--apply` and answer its interactive confirmation. Do not hand-create project, volume or image-recovery files. Use this route after a successful upgrade too; a successful 8.0 run does not offer Rollback. If you use a Compose override, the restored 7.7.5 Admin can omit it when a restart fails its readiness check. Until you return to 8.0, use the host restart command printed by the restore tool. It names your project and lists each `-f` file in order.
4. For a job **started by 8.0**, use **Rollback** only on the newest eligible failed, cancelled or validation-failed run when offered. This does not include the first 7.x-started job. Older backups may be refused after re-upgrade. Keep them; do not move branches, edit job records or select an earlier job to bypass a refusal. If no action is offered, [get upgrade help](../README.md#community-and-support) and use the same verified-copy procedure.
5. Check the restored source and running image IDs, accounts, Agents and History. The restore must restore the saved image names as well as image IDs so a later service restart by 7.7.5 Admin cannot silently select the newer images. Follow the procedure's image comparison and authorized call test before reopening normal routing.

## What changes in 8.0

- **Home can show an upgrade checklist.** It appears for 30 days after a positively identified 7.x Agent-database upgrade. Fresh installations and unknown/older origins do not show it. “I have reviewed the agent settings” records the installation review; “Hide for all administrators” hides the card for everyone. Linking your own chat hides your personal step. Asterisk completion needs current connection, dialplan and self-test evidence; a checklist is not a call guarantee.
- **Agents own conversation text where safe.** Review greeting/prompt ownership in Agents rather than editing former Context defaults. Existing Agents are not updated by hand-editing old Context YAML. Hosted personas retain their provider ownership. [Migration details and retired keys](MIGRATION.md#agent-greeting-and-prompt)
- **Settings use Save Changes.** Pipeline selection waits for saving; Environment has a separate pending apply action for earlier changes. [UI changes](MIGRATION.md#admin-ui-changes)
- **Knowledge is optional and granted per Agent.** Configuration import preserves the installed vault; restoring notes requires deliberate extraction and adoption. Hosted ElevenLabs has additional limits. [Knowledge](knowledge.md)
- **AVA Bot and Ask AVA use the signed-in/linked person's permissions.** Ask AVA and typed Agent tests need supported same-host Admin/engine pairing; separate hosts are not qualified for them. Chat approval defaults on with installation-wide limits. [Bot operations](ava-bot.md#control-changes-from-a-direct-chat)
- **AVA Bot is optional and non-MIT** (Elastic License 2.0); it runs separately from MIT Core. Review [licensing](../README.md#licensing). To stop it in a standard installation, set `AVA_BOT_ENABLED=false` in the effective environment and run `bash scripts/optional-bot.sh` from the installation using its actual Compose settings. Verify it stopped. Turning off chat approval alone does not stop the bot container.

A fork, split-server installation, GPU host or remote PBX needs the recovery plan for that installation and a test through its actual call route. If that plan is missing, [get upgrade help](../README.md#community-and-support).
