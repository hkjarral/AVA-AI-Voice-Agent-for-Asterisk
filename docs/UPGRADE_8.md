# Upgrade to AVA 8.0

**Start the 8.0 upgrade from AVA 7.7.7.** Update to 7.7.7, run **Prepare for 8.0**, then select the exact published 8.0 release or RC tag. A direct jump from 7.7.6 or older is not the supported path. Until 8.0 is available, stay on 7.7.7.

## 1. If you are on 7.7.6 or older

1. Sign in as an administrator and open **System → Updates → Advanced**.
2. Select `release/7.7`, review the preview and update to **7.7.7**. Keep the same installation and wait until the update finishes; verify its version and the agreed test call before planning the next update. See the [7.7.7 upgrade and recovery guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.7/docs/UPGRADE_7_7_6.md).
3. In the updated **Updates** page, select **Check updates** once before opening **Prepare for 8.0**. Review its report, then use the [CLI route](#route-2-host-cli) for the 7.7.7 → 8.0 upgrade because of the settings-check limitation below. A backup is recommended and advisory. If none is verified, AVA warns: "You have not verified a backup. If the upgrade fails, you may not be able to go back."
4. If the page says **"AVA 8.0 is not available yet."**, stay on 7.7.7 and check later. When the intended 8.0 release or RC is published and preparation allows it, follow **Before you start** and the browser or CLI route below, then review the fresh check immediately before confirming that exact target.

**Agents and settings is advisory in 8.0.0.** It can show **Not checked** on standard configurations with inline `${VAR}` credential keys or local `${LOCAL_WS_URL}` endpoints; this check will be corrected in 8.0.1. AVA validates settings when it starts; if it cannot start, restore with the verified recovery copy. The shipped 7.7.7 Admin **Prepare for 8.0** page cannot pass this item. Use the supported CLI route from 7.7.7: `agent prepare-8 --ref v8.0.0`, then, after backup and preview, `agent update --ref v8.0.0`. Replace the tag throughout when selecting a different published 8.0 release or RC.

On 7.7.7, select **Check updates** once before opening **Prepare for 8.0**. This builds the source updater helper image; without it Prepare can say **“AVA 8.0 is not available yet.”** A host upgraded to 7.7.7 only through the CLI does not already have this helper. This makes target information available; it does not remove the 7.7.7 settings-check limitation or make the browser major-upgrade route supported.

**Older Updates pages may offer 8.0 directly under Stable. Choose release/7.7 first.** Do not use that older Stable offer to skip 7.7.7 and preparation.

## 2. If you already updated straight to 8.0

Do not reinstall 7.7.7 over the running 8.0 data just to get the preparation check. Keep the current version and installed images, the original update job and any pre-upgrade recovery copy. Check the installation below; if a check fails, use the matching recovery/help route rather than forcing another update.

On an installation running 8.0, the administrator checklist appears when AVA cannot verify a completed, prepared upgrade from 7.7.7. Its notice is:

> AVA could not verify the 7.7.7 preparation for this upgrade. Calls keep working. Check these items now.

AVA recognizes a historical preparation record only with its matching successful upgrade job and source/target identity; normal expiry or later configuration changes do not invalidate that completed transition. The notice is advisory and does not stop calls or certify their health. Use the checks below even when no notice is shown. **Mark as checked** saves an acknowledgement for your administrator account; it does not repair settings, change migration state or run a test call. The checklist activates when the running version is 8.0; it stays inactive on 7.7.7.

| Item | Check and concrete next action |
| --- | --- |
| **Server and storage** | Check Docker, Compose, disk and memory using [the prerequisites below](#before-you-start) and the [capacity guide](UPDATER_PREFLIGHT.md). Resolve unavailable tools or insufficient capacity before another update. |
| **Installation access** | Open a fresh update preview and review any ownership refusal. Follow [Update file ownership](#update-file-ownership) for the named problem; do not make files world-writable or change owners in bulk. If the installation or owner cannot be established, get help before changing it. |
| **People and sign-in** | Verify the intended administrator can sign in, review access in **Users**, and follow the selected release's account-migration notes. A readable older account file is not proof that conversion occurred. If access is lost, keep the private account data and [get help](../README.md#community-and-support) before replacing it. |
| **Agents and settings** | In **Agents**, review active/default Agents, their provider or pipeline, greetings, prompts and tool access. Fix missing providers, conflicting identifiers and credential warnings in the AVA admin pages. Compare retained Agents and History using [Check the result](#check-the-result-before-reopening-calls); do not hand-edit database rows or migration markers. |
| **Active calls** | Review current engine and PBX call state. An unreachable count is not zero. Before any further update, restore or restart, [pause new calls and let current calls finish](#pause-new-calls). Use the agreed test window to confirm the intended Agent and two-way audio before treating the upgrade as ready. |
| **Backup** | Locate the pre-upgrade recovery copy and its verification result, if one exists. A new 8.0 backup cannot recreate pre-upgrade data. Backup remains advisory; without a verified copy, restoration may be unavailable. Use [the verified restore procedure](#go-back-to-the-previous-version) only with its matching recovery evidence, and preserve newer records before considering a restore. |
| **AVA 8.0 release** | Match the current source and actual running images to the chosen published release or RC. Follow that release's prerequisites and account notes. If the source, images or release cannot be identified, keep the job and version evidence and [get upgrade help](../README.md#community-and-support) before another change. |

A passed checklist or acknowledgement is not a successful phone test. For help, share the version, job ID, failed item and redacted error through [Community and support](../README.md#community-and-support). Keep credentials, private logs, caller data and recovery copies out of public requests. If service is impaired, keep the agreed maintenance destination while you investigate; use the existing [verified recovery route](#go-back-to-the-previous-version), not an improvised Git reset.

Use these **planning ranges**, not a timeout or a promise of service downtime:

| Stage | Time to allow |
| --- | --- |
| Inventory, capacity and maintenance-route review | No fixed duration; finish the checks before changing services. |
| Recovery-copy preparation, steps 8–10 below | About 10–30 minutes for a small copy; large data, models or images take longer. |
| Browser or CLI update apply | About 20–60 minutes or longer; a first Local AI build can take longer. Follow the same job to a terminal result. |
| Customized code adaptation | No reliable estimate; review and test each change separately. |
| Result checks and the agreed test call | About 5–10 minutes, longer if a check fails. |
| Restore, if needed | About 10–30 minutes for a small copy, longer for image loading or large data. |

These are preparation budgets, not measured performance guarantees; storage, cached images, available memory and manual review affect the duration. If any step is unclear or fails, stop and [get upgrade help](../README.md#community-and-support). Keep credentials and private logs out of public help requests.

A **checkout** is the installation's source-code directory. A **preview** is the proposed update shown before confirmation; **preflight** means the checks before changes begin. A **Compose project** is the group of containers Docker manages as this installation. An **override** is an extra Compose settings file. A **named volume** is storage Docker manages separately from the installation directory. Use the same installation, project and settings files throughout; another copy can show the right version while the actual phone service remains unchanged.

## Before you start

On a standard root-managed installation, run `id -u`: `0` means you already have a root shell. Otherwise run `sudo -i`, then check `id -u` again. Omit `sudo` inside that root shell. Enter it **before** setting `INSTALL`, `TOOLS` and `BACKUP`, making the temporary tools directory, or downloading/checking/extracting the asset; keep all these steps and backup/restore in that same root shell. Reset confirmed absolute paths there because `sudo -i` does not carry earlier shell variables. The tools must be owned by the account that runs them, or the backup completes but cannot publish its verification record. The recovery tools must preserve file owners. **For a rootless Docker installation, keep its original user and local socket instead of switching to root**; if that user cannot preserve the files' owners, stop and [get upgrade help](../README.md#community-and-support).

Run the backup, restore and update inside **tmux or screen**, so an SSH disconnect does not close the working terminal. On Debian/Ubuntu, install tmux if it is missing, then start the session:

```bash
apt-get update && apt-get install tmux
tmux new -s ava-upgrade
```

Both tool dry runs print terminal-session advice as a reminder. Ctrl-C during a dry run reports that **this dry run** made no installation changes; it does not cancel another job or undo an earlier interrupted operation. Run the install command only in the standard root shell, if needed. On another Linux distribution use its package manager or [get upgrade help](../README.md#community-and-support). If screen is already installed, `screen -S ava-upgrade` is an alternative. After an SSH drop, log in again. If you started the session after `sudo -i`, run `sudo -i` again. Then run `tmux attach -t ava-upgrade` (or `screen -r ava-upgrade`) and inspect the existing command.

1. Find the real installation path on the Docker server with `docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' ai_engine`. This reads the engine container's original Compose working directory. If the engine is missing, use the `admin_ui` container's same label; if neither identifies one exact absolute directory, stop and [get upgrade help](../README.md#community-and-support). Set `INSTALL='/the/path/printed'`, replacing that value, then run `cd "$INSTALL"`, `pwd -P` and `git rev-parse HEAD`. Record that path and 40-character commit privately.
2. Run `git status --short --untracked-files=all --ignored`. `!!` marks normal ignored settings or data; it does not by itself mean changed source. `M` means modified, `A` added and `??` untracked; also review deleted, renamed or conflicted files. This command only lists paths. The **backup** in steps 8–10 captures their contents and local Git history; follow the [recovery-copy procedure](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). Keep the list and any private patches out of public chat.
3. Run `docker compose ps` and `docker compose ls`. Record this installation's services and project name. The standard 7.7.7 project is `asterisk-ai-voice-agent`; a custom installation may differ. Keep any extra Compose files, including `docker-compose.override.yml`, in every matching command. The recovery scripts identify storage for you: a standard 7.7.7 installation has no separate Docker-managed named volumes, so its saved named-volume list is empty.
4. Run `docker version --format '{{.Server.Version}}'`. **For the 7.7.7 → 8.0 upgrade, upgrade Docker to 23 or later first if this reports an older version.** Follow the [Docker prerequisite steps below](#if-docker-is-older-than-23), then repeat this check. The preparation and update checks must verify the prerequisites. An older 7.x updater may start without the current protections, so complete the 7.7.7 step first; do not rely on a CLI self-update to protect a job already started by an older release.
   Before previewing the 8.0 hop, complete [external storage preparation](#prepare-external-storage-before-the-first-hop) if Docker uses a separate containerd image store. Repeat it after Docker/containerd restarts or storage mount changes.
5. Run `docker info --format '{{.DockerRootDir}}'`. This prints where Docker stores images on its server. Run `df -h . /PATH/PRINTED/BY/THAT/COMMAND`, replacing the second path. Read the **Avail** column for both the installation and image storage. If Docker runs on another server, measure there; your laptop's free space does not count.
6. In **Agents**, open the active/default Agent and check its provider or pipeline; Local AI is selected when it uses `local` or a pipeline containing a local component. The update build list is not available yet. If unsure, budget for Local AI now; when Route 1 step 2 shows **Will rebuild**, check whether `local_ai_server` is included and repeat the capacity check before Proceed. Run `free -h` on that Linux server. Read available RAM and free swap; swap is disk space Linux can use when RAM is full. Review the planning numbers below. Add the resources named by a refusal before retrying; do not delete images needed for recovery.
7. Pause new calls using the [FreePBX steps below](#pause-new-calls), then wait for existing calls to end. The updater can observe call activity but cannot stop new callers arriving. If Local AI runs on another server, also pause work from every engine using it; see [separate-server limits](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).
8. For rootful Docker, confirm you are still in the root shell entered **before** setting paths and downloading/checking/extracting the recovery tools; do not extract as another user and then run them through `sudo`. Rootless Docker keeps its original user. [Install and verify the selected 8.0 CLI](#install-and-verify-the-selected-80-cli-before-preparation) first, even if the older CLI already has `prepare-8`. Before the backup, run `umask 0022`, then `cd "$INSTALL" && agent prepare-8 --ref v8.0.0` once (substitute the selected published tag throughout). This creates the private `data/upgrade-prep` directory for the backup completion receipt. A recovery copy is recommended. If you choose this verified-copy route, follow [Make and test a recovery copy](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading). Run the published tag's `scripts/ava-upgrade-backup.sh` with `--install ABS --backup ABS --dry-run`, replacing both `ABS` values with the confirmed installation and a new private recovery path outside it. Download the release asset `ava-recovery-tools-v8.0.0.tar.gz`, verify its `.sha256`, then extract it as shown in that procedure; do not use `git archive`, whose source `tool-identity.json` is empty. This does not change the installed source. The 7.7.7 Admin cannot show **Recovery backup: Verified** for the 8.0 tools’ different identity; this is expected and advisory. Keep the tool verification result. The dry run shows what will be copied and any refusal; it does not stop services or create the recovery copy.

   **Before copying on one disk**, require free space of at least `required_bytes + 14 GiB` for engine + Admin, or `required_bytes + 30 GiB` with Local AI. Here **1 GiB = 1,073,741,824 bytes**; convert the reported `required_bytes` before comparing with `df -h`. Larger snapshot inputs need more than these minimum update allowances. The backup check alone does not reserve the later build space.

   Read `engine_running_at_backup` and `not_running_at_backup`: a stopped or missing engine can be a valid backup state, but backup and restore resume only the services that were running then. A verified copy is not an engine-ready recovery point.

   Also read `absent_configured_images`; if a listed image name is created by 8.0, restore will refuse before changing anything. AVA will not delete or substitute that newer image. Arrange a separately verified image recovery plan before upgrading if an absent alias may be created.
9. If making the copy, after reviewing that plan the operator runs `--apply` with the same script and paths in their own terminal and types its confirmations. It stops services that write data, copies the full installation and required separate storage, records exact images, generates its recovery files and verifies the copy. Do not hand-create a volume list, project name or image settings file. A configuration download or the updater's smaller backup is not a substitute. Follow the script's result; if it fails, keep calls paused and use its recovery instructions.
10. If a copy was made, save the printed summary at `operator-summary.json` with its source, service images, database counts and saved login count. If you made a recovery copy, follow its final **restore dry run while still on 7.7.7** before relying on that copy for recovery. Backup verification is advisory to the update; it is necessary to claim a verified restore path. The backup already resumes the previously running services; do not start extra services. Leave calls paused until readiness is checked.
11. Open **System → Updates** and record the current version/commit. When the update starts, also record its **Job:** ID and time. Do not infer the source updater version from the destination tag. These records identify the first job started on 7.x; the destination shown as Target does not identify which updater started it.

With the 8.0 CLI, `agent prepare-8` shows **Recovery backup: Ready** only when the completion record was published. A missing page/preparation record does not invalidate the verified recovery copy. The tool says:

> The backup was verified, but its page verification record is unavailable. Keep the copy; do not rerun the backup merely to publish a record.

Keep the actual backup verification and successful restore dry-run output; do not fabricate or replay a receipt.

### Install and verify the selected 8.0 CLI before preparation

**Always install and verify the selected 8.0 release CLI before the first `agent prepare-8`**, even when the 7.7.6/7.7.7 CLI already has that command. The older command retains its mandatory settings gate and does not create the new receipt directory. Preparation does not self-update the CLI.

Use the exact published tag chosen for the upgrade. The example below uses `v8.0.0`; for a prerelease, replace it with the exact published RC tag throughout. Do not use `latest` or `/releases/latest`: those omit prereleases. Run this in the server shell identified above. It uses the supported installer with `AGENT_VERSION` pinned, stages the binary privately, then checks the matching release's `SHA256SUMS` before installing it. The installer's own checksum step can warn and continue when verification is unavailable; the explicit check below must succeed.

```bash
AAVA_CLI_REF='v8.0.0'
(
  set -euo pipefail
  [[ "$AAVA_CLI_REF" =~ ^v8\.0\.[0-9]+(-rc[.-]?[0-9]+)?$ ]] || exit 2
  case "$(uname -m)" in
    x86_64) AAVA_CLI_ARCH=amd64 ;;
    aarch64|arm64) AAVA_CLI_ARCH=arm64 ;;
    *) printf '%s\n' 'Unsupported server architecture; stop and get help.' >&2; exit 2 ;;
  esac
  AAVA_CLI_DIR="$(mktemp -d)"
  chmod 700 "$AAVA_CLI_DIR"
  trap 'rm -rf -- "$AAVA_CLI_DIR"' EXIT
  curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/$AAVA_CLI_REF/scripts/install-cli.sh" -o "$AAVA_CLI_DIR/install-cli.sh"
  AGENT_VERSION="$AAVA_CLI_REF" INSTALL_DIR="$AAVA_CLI_DIR" bash "$AAVA_CLI_DIR/install-cli.sh"
  curl -fsSL "https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/download/$AAVA_CLI_REF/SHA256SUMS" -o "$AAVA_CLI_DIR/SHA256SUMS"
  cp "$AAVA_CLI_DIR/agent" "$AAVA_CLI_DIR/agent-linux-$AAVA_CLI_ARCH"
  (
    cd "$AAVA_CLI_DIR"
    awk -v file="agent-linux-$AAVA_CLI_ARCH" '$2 == file {print; count++} END {if (count != 1) exit 1}' SHA256SUMS > selected.sha256
    sha256sum -c selected.sha256
  )
  if [ -w /usr/local/bin ]; then
    install -m 0755 "$AAVA_CLI_DIR/agent" /usr/local/bin/agent
  else
    sudo install -m 0755 "$AAVA_CLI_DIR/agent" /usr/local/bin/agent
  fi
  hash -r
  command -v agent
  agent version
)
```

Stop on any failed download, absent checksum/tool, checksum mismatch or installation error. Confirm `command -v agent` selects `/usr/local/bin/agent` and its reported version matches the selected stable or RC tag before continuing. If another binary takes precedence in your shell, resolve that selection before preparing; do not continue with the older CLI. This installs only the CLI, not a new AVA installation, and does not update the running services.

### Prepare external storage before the first hop

On Docker hosts with a separate containerd image store (Docker 28 and later, including FreePBX 17), the first hop can stop with "External containerd capacity is not verified" and ask you to run the storage probe. Fetch the probe from the exact target release ref before the 8.0 hop:

1. Set `AAVA_RECOVERY_REF` to the same verified published 8.0 release or RC tag used for preparation and the update. Do not use `main`.
2. Download the probe from that ref and run it as root from the AVA installation directory:

   ```bash
   AAVA_RECOVERY_REF='v8.0.0'
   AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
   (
     set -e
     if ! [[ "$AAVA_RECOVERY_REF" =~ ^v8\.0\.[0-9]+(-rc[.-]?[0-9]+)?$ ]]; then
       printf '%s\n' 'Replace AAVA_RECOVERY_REF with the verified published 8.0 release or RC tag selected for this upgrade. Do not use main.' >&2
       exit 2
     fi
     case "$AAVA_REPO" in
       /REPLACE_*|'')
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
       /*) ;;
       *)
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
     esac
     AAVA_PROBE="$(mktemp)"
     trap 'rm -f -- "$AAVA_PROBE"' EXIT
     curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/$AAVA_RECOVERY_REF/cli/internal/updatepreflight/probe.py" -o "$AAVA_PROBE"
     cd "$AAVA_REPO"
     sudo python3 "$AAVA_PROBE" --prepare-external-storage
   )
   ```

3. Read the output. `"ok": true` means the store was verified; retry the first hop. If it prints the same "not verified" refusal, the store is not on the same filesystem as `/var/lib` or this is not a native rootful Docker host; do not move the store, and [get upgrade help](../README.md#community-and-support). If the retried hop then refuses because the filesystem has too little space, follow [grow the filesystem that holds /var/lib](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib).
4. Repeat this preparation after Docker or containerd restarts or storage mount changes, before retrying the 8.0 hop.

`agent update --plan` and the Admin update preview refuse until this preparation is complete. A Docker or containerd restart invalidates the storage observation; repeat the probe before previewing again.

### Capacity numbers to check

| Selected build | Docker image-storage planning allowance | Example refusal |
| --- | --- | --- |
| Engine + Admin | 12 GiB free | 11 GiB is below this allowance. |
| Engine + Admin + Local AI | 28 GiB free | 27 GiB is below this allowance. |
| Local AI memory | At least 8 GiB of available RAM + free swap; at least 3.5 GiB installed RAM | 7 GiB available, or less than 3.5 GiB installed RAM, is insufficient. |

Also allow at least 2 GiB for snapshots, or twice their measured inputs if larger. Add this to the image allowance when both use the same disk: the minimum engine + Admin example is then 14 GiB, not 12 GiB. Larger databases, simultaneous work and different builds need more. Meeting one number does not prove that the complete check or a call will succeed. The 8 GiB memory check applies when Local AI is selected, even if that service was stopped. [How AVA calculates capacity](UPDATER_PREFLIGHT.md)

### If Docker is older than 23

1. Agree the recovery plan before changing server packages; a verified private recovery copy is recommended. Keep calls paused during package maintenance.
2. Read `cat /etc/os-release` to identify the Linux distribution. Follow Docker's official upgrade instructions for [Debian](https://docs.docker.com/engine/install/debian/#upgrade-docker-engine) or [Ubuntu](https://docs.docker.com/engine/install/ubuntu/#upgrade-docker-engine), using its package-repository method. For another distribution, use [Docker's matching platform guide](https://docs.docker.com/engine/install/) or [get upgrade help](../README.md#community-and-support). Do not use removal instructions that delete Docker data.
3. Run `docker version --format '{{.Server.Version}}'` again. It must report 23 or later before this 7.7.7 → 8.0 route continues. Check `docker compose version` and `docker buildx version` too; repair a missing build tool before updating AVA.
4. Confirm the existing AVA services still run using their original project and full Compose files. **If using the verified-copy recovery route, make a fresh backup after upgrading Docker**, then repeat its restore dry run: the recovery tools bind the copy to the exact Docker daemon ID, and a package upgrade is not proof that this identity survived. Return to **Before you start**, complete the capacity/call/backup checks, then open **System → Updates → Select Target + Preview**. On 7.7.7, confirm the installed tool with `agent version` and `agent update-preflight --help`; update an older command-line tool before relying on its checks. Do not assume a default self-update has already replaced it.

### Pause new calls

1. In FreePBX, open **Connectivity → Inbound Routes** and select the route that currently sends calls to AVA. Record its current **Set Destination** choice privately.
2. If AVA is reached through an **IVR** or **Misc Destination**, trace the inbound route to that entry first; record the original branch/destination and pause every path that can reach AVA. Do not change a shared IVR branch used by unrelated calls; use the upstream inbound route for the maintenance diversion or [get upgrade help](../README.md#community-and-support). Change that destination to an existing staffed ring group or voicemail that you have agreed to use during maintenance. Select **Submit**, then **Apply Config**. Do not invent a destination or change another route. If unrelated FreePBX changes are pending, have them reviewed before applying configuration.
3. Check the Admin Dashboard call/session count is **zero** and the PBX's current-call view has no call still using AVA; wait for any active call to end normally. An unreachable or unknown count is not zero. The tool checks live calls again before stopping services. Keep this temporary destination during the update or restore and the technical checks.
4. Once those checks pass, use the agreed quiet test window: return to the same route, restore its recorded destination, **Submit** and **Apply Config**, then place the agreed test call. This controlled test briefly opens the real route; do not start another update during it.
5. If the call fails, put the temporary destination back, **Submit** and **Apply Config**, and [get upgrade help](../README.md#community-and-support). Keep the normal route only after the call verifies the intended agent and two-way audio.

## If you changed AVA's files

On v7.7.5, the preview can leave off the first letter of an edited filename. Compare it with `git status --short --untracked-files=all --ignored`. The 8.0 correction preserves original paths; names that are not UTF-8 can still appear replaced in JSON. Keep the actual files and Git inventory in the recovery copy.

| If you changed… | What the updater does | What you should do |
| --- | --- | --- |
| `config/ai-agent.yaml` | Moves supported operator differences into `config/ai-agent.local.yaml` and returns the base file to release defaults. Empty-map/deletion choices may need review. | Compare effective settings afterwards; keep the original copy. |
| `.env`, `config/ai-agent.local.yaml`, `config/users.json`, `contexts/` | Restores these protected operator settings after the source update. | Verify the effective settings afterwards; a copied file alone does not prove they are active. |
| Tracked code, `docker-compose.yml` or a `Dockerfile` | **retain** reapplies edits only when they fit. On conflict, release code can run while edits remain in Git's saved-changes record (a **stash**). | Review what is actually running. A Compose setting may fit a reviewed extra Compose file; a Dockerfile edit cannot simply be moved there. Stop for a reviewed Dockerfile adaptation or operator-approved override `build:` settings before the 8.0 build. |
| Untracked/ignored files, custom providers/tools, extra Compose files or local commits | The tracked-edit policy and updater backup do not cover every file. Local commits can prevent a normal update. | Keep the complete recovery copy. Use the review route below instead of forcing the source to change. |
| Databases, Knowledge, recordings or private state outside the installation | A directory copy alone cannot capture unmapped storage. | Follow the separate-storage conditions in the recovery procedure. A **bind mount** is a host directory supplied to a container; a **named volume** is storage managed separately by Docker. Both need their actual location identified. |

**ask** asks what to do with edits; **retain** saves and tries to reapply them; **overwrite** discards tracked code edits; **abort** stops when local edits exist. Prefer retain after reviewing the inventory. None is a complete backup or permission to overwrite unmentioned files. Retain does not resolve commits already made by an assistant: local commits plus new release commits can produce **diverged**, which the fast-forward-only updater refuses.

To inspect saved changes, run `git stash list`. Match the job's time/message, then use `git stash show --stat STASH_ID` and `git stash show -p STASH_ID > /PRIVATE/RECOVERY/PATH/stash-review.patch` with that exact ID and an existing private destination. The patch may contain secrets. Do not blindly run `git stash pop` or apply it to running services. If the record is unclear, [get upgrade help](../README.md#community-and-support).

## Route 1: Updates in the browser

For the 7.7.7 → 8.0 hop, use [Route 2](#route-2-host-cli): the shipped 7.7.7 settings check cannot pass. Select **Check updates** once before inspecting Prepare to build the source helper, but do not treat that as a workaround for this limitation. The browser controls below remain applicable to updates after reaching 8.0.

1. Confirm the server is already on **8.0**. For a server still on **7.7.7**, use the CLI route instead of this browser route. Select the intended published 8.0 release or RC under **Select Target + Preview** and check the displayed version. If still on 7.7.6 or older, use [the maintenance-branch steps above](#1-if-you-are-on-776-or-older) first, even if Stable offers 8.0 directly.
2. Read **Will rebuild**, **Will restart**, **Skipped** and the changed files. Check that `ai_engine` is listed under **Will rebuild**; 8.0 needs its rebuilt image, including the new dependencies. If it is missing, do not press Proceed: confirm the selected target and installation, refresh the plan, and [get upgrade help](../README.md#community-and-support) if still absent. Keep Admin selected for the normal paired upgrade. Resolve file/resource errors; do not enable the active-call override for routine upgrades.
3. Select **Proceed**, review the target and services, and confirm once. Keep the job ID. If the connection drops, reopen **Recent Runs → Follow job** to check whether that same job is still working.
4. A successful job ends with the status **Success** (and `exit=0` when displayed); **Recent Runs → Result** shows `success`. Confirm there is no active updater left for that job using the [stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused). An exit from the browser alone is not success. Follow it to that result, then verify the installation below. A job started on 7.7.5 still uses 7.7.5's controls; it does not gain the new 8.0 retry, review or recovery controls halfway through.

## Route 2: Host CLI

In the selected rootful or original rootless shell, run `umask 0022` before normal preparation, update and build commands. Keep restrictive `umask 077` scoped to the recovery-asset extraction subshell; the backup tools enforce their own private-file modes.

1. Open the confirmed installation directory in the root or rootless shell identified above. First [install and verify the selected 8.0 CLI](#install-and-verify-the-selected-80-cli-before-preparation), even if the older CLI has `prepare-8`; preparation does not self-update it. Run `agent update --help` to check the verified binary’s options.
2. Confirm the installation is on 7.7.7 and run `agent prepare-8 --ref v8.0.0` (replace the tag if selecting a different published release or RC). Resolve required items; **Agents and settings** is advisory in 8.0.0. Then run `agent update --plan --plan-json --ref <published-tag>`, replacing `<published-tag>` with the exact published 8.0 release or RC. Here **ref** means the named release being selected. Read the target, edits, rebuilds, restarts and warnings. This checks Git state; it does not build or apply.
3. When `agent update-preflight --help` confirms the current binary has the command, run `agent update-preflight --services ai_engine,admin_ui`, adding `local_ai_server` only if selected by the preview. This is a resource/permission check, not an update. An older command-line tool may not have this command; update that tool first. The Docker prerequisite above applies before the 8.0 update regardless of CLI self-update.
4. Apply the same reviewed target with `agent update --ref <published-tag> --local-changes=retain --include-ui=true`, replacing `<published-tag>` before running. If anything changed since the preview, review again. [CLI options and recovery](CLI_TOOLS_GUIDE.md#safe-updates)

## Route 3: Review a customized installation

Use this route when an assistant committed code, the installed source has diverged from the release, or custom Compose/Dockerfile/storage changes exist. **Diverged** means both your checkout and the release have commits absent from the other; retain handles uncommitted edits, not that history.

1. Keep calls paused and retain any verified recovery copy and its restore dry-run result. Agree the recovery limits if no verified copy exists. Have the operator authorize the exact source changes separately from the update. Record the existing branch and commit, uncommitted edits and full Compose file list privately.
2. Follow the [assistant's complete local-commit sequence](UPGRADE_8_FOR_AI_ASSISTANTS.md#finish-a-diverged-installation). It exports local commits as private patches, preserves tracked edits, starts from a reviewed 7.7.7 branch without deleting the original branch, runs the normal retain update, then adapts patches one at a time. It stops for the operator on any conflict or unreviewed change.
3. A **Dockerfile edit changes how an image is built**; it cannot simply be moved into a Compose override. Stop for a reviewed adaptation, or an operator-approved override `build:` section identifying the actual Dockerfile/context and selected service. The plan must include the correct 8.0 dependencies. Keep credentials out of both patches and public help requests.
4. After the adaptations pass their tests, review and run the same target's normal retain update with the selected images rebuilt, then follow the result checks below. Use the installation's exact project and full ordered Compose file list, including environment and storage settings. Explicit `-f` options disable automatic discovery of `docker-compose.override.yml`; include it explicitly when needed. The checkout and patches in this sequence change files the running engine can see. Keep calls paused. Let only the planned update and rebuild replace services. If any container restarts between those steps, stop and check its image and source before continuing. Verify readiness after the final rebuild.

## Check the result before reopening calls

1. Replace `<published-tag>` with the selected release name before running `git rev-parse <published-tag>^{commit}`, then run `git rev-parse HEAD`. They should identify the reviewed source, accounting for an explicitly reviewed custom code port.
2. Run `docker compose ps` and `docker compose images`. For exact IDs, run `docker inspect --format '{{.Name}} {{.Image}}' $(docker compose ps -q)`. You should see the intended services and their running `sha256:` image IDs. Use the original project and all extra Compose files. Compare with the saved IDs after a restore; a healthy old container does not prove the update replaced it.
3. Before the test call or new edits change the counts, open the saved `$BACKUP/operator-summary.json`: use `database_counts`, with `agents` and `call_records` under their recorded database paths. In **Agents**, clear Search agents and choose **Status · All** and **Engine · All**; compare the total in “N of N agents”, not the Active Agents statistic. In **Call History**, choose **All** on the Total calls card and verify **All time** in the header, clear the transcript search, and clear all active filters with **Clear**; compare N in the “Showing a–b of N” footer below the list, not a date-filtered statistic. Resolve unexpected differences. Also compare active/default choices, greetings, prompts, tools and effective base/local settings; tools meant to stay off must remain denied. After the agreed phone test, require its new **Call History** record.
4. Review Knowledge health if used, then follow the [controlled phone-test step](#pause-new-calls) to temporarily restore the real route and perform the agreed test call. Container health, a build result or a Local AI warning is not proof of call readiness. Leave the normal route in place only if that test succeeds; otherwise return to the temporary destination.

## If something goes wrong

| What you see | What to do next |
| --- | --- |
| Disk, memory, build-tool or job-directory refusal | Follow the measured message and [capacity guide](UPDATER_PREFLIGHT.md). Repair the named resource or permissions; do not make the directory world-writable, delete recovery images, or use a general Docker cleanup. |
| `checkout owner UID … differs from Git metadata owner UID 0` or `differs from updater state owner UID 0` | Follow the [numbered ownership recovery steps](#update-file-ownership). A status refresh does not replace an older cached updater helper. |
| `Preparation is unavailable. Check the server and try again.`, with every Prepare for 8.0 server item **Not checked** | On a standard `install.sh` installation this is the `data/` group check. Follow the [data directory group steps](#data-directory-group). |
| `agent prepare-8` shows **Server**, **File ownership**, **Admin accounts** and **Calls** as **Not checked** and ends with `Resolve the items needing action, then check again.` | Same cause on a standard `install.sh` installation. Follow the [data directory group steps](#data-directory-group). |
| Local-file conflict or **diverged** | Preserve the original files and stash. Use Route 3 and [get upgrade help](../README.md#community-and-support); do not force checkout or run a partly merged tree. |
| **First job started on 7.7.5:** build failed | Keep the failed job log and recovery copy. The 7.7.5 page has no **Retry the build** or **Review a normal update**. Confirm the job has a terminal status and no corresponding updater container or lock holder remains using the [stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused), then fix the space/memory/build error named in its log, then start the same selected update again through its normal preview and confirmation. This is a new update attempt. If the running state is uncertain, use the verified restore script below instead. **Do not press that first job's Rollback button.** |
| **Job started on 8.0:** build failed, existing services unchanged | Use **Retry the build** only if offered on that failed run. After three failed retries, investigate the cause. Keep its saved build record. [Failed-build recovery](UPDATER_RECOVERY.md#failed-builds-and-unhealthy-replacement-services) |
| **Job started on 8.0:** replacement unhealthy or uncertain | Establish which services are running and that the previous updater stopped. **Review a normal update** opens a fresh preview; it does not repair the runtime by itself. If that control is absent, keep the evidence and [get upgrade help](../README.md#community-and-support). |
| Job appears stuck | Follow that same job. Use the [cancellation procedure](UPDATER_RECOVERY.md) only if the installed version offers it. Cancellation does not kill a working updater or restore source/data. Leave locks and saved jobs in place. |
| 7.x says stash conflict after build failure | Read the end of the log: configuration restoration may have succeeded before the build failed. Preserve the stash and diagnose the actual build error. [7.x recovery](MIGRATION.md#if-an-older-web-updater-reports-a-stash-conflict-during-an-image-build) |

<a id="update-file-ownership"></a>

### If the update refuses with checkout owner UID … differs from Git metadata owner UID 0

This can affect installations whose files belong to a normal Linux user while Docker runs as root. An earlier AVA update check could leave Git files owned by root. The same refusal can name **updater state owner** instead of **Git metadata owner**. A root-owned installation or a rootless Docker installation does not have this particular owner mismatch. If the message names an owner other than UID `0`, or the installation owner is unclear, stop and [get upgrade help](../README.md#community-and-support).

An older Admin may reuse its cached 7.x updater even when the target is 8.0. Its **Force refresh** refreshes status, not that helper image. For this affected population, the first upgrade to 8.0 needs the existing host recovery route below. The new notice cannot appear in an unchanged 7.x page; its raw refusal points to the same recovery route.

If you are still on 7.7.6 or older, use the [7.7.7 ownership recovery guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.7/docs/UPGRADE_7_7_6.md#update-file-ownership), update to 7.7.7 and prepare there first. The following 8.x recovery route is for an installation already on 7.7.7 or 8.0.

**Release selection:** `v8.0.0` is an illustrative release tag, not evidence that it has been published or contains this correction. Use only the corrected published 8.x release or RC tag specified for this recovery path. If none is available, stop further updates, remain on the current version and [get upgrade help](../README.md#community-and-support). Do not fetch the v7.7.5 recovery script or substitute `main` for an unavailable tag.

1. Keep new calls paused and use the existing tmux/screen session on the actual AVA Docker server. Confirm the earlier update has stopped using the [stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused). Keep the verified recovery copy from **Before you start**. The script's smaller pre-update copy does not replace it.
2. Use an administrative SSH account with `sudo`. Replace both placeholders below: use the exact installation path found earlier and a verified corrected 8.x release or RC tag (for example, `v8.0.0` only after its publication). The block refuses unresolved placeholders before downloading or requesting elevated permission. The script runs with elevated permission for recovery, but runs the update as the installation's file owner. If already in the root shell described above, omit `sudo` on the `bash` line. Fetch the script and target the update at the **same exact published tag**, not a raw commit SHA or branch:

   ```bash
   AAVA_RECOVERY_REF='REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
   AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
   (
     set -e
     if ! [[ "$AAVA_RECOVERY_REF" =~ ^v8\.[0-9]+\.[0-9]+(-rc[.-]?[0-9]+)?$ ]]; then
       printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified corrected 8.x release or RC tag. Do not use v7.7.5 or main.' >&2
       exit 2
     fi
     case "$AAVA_REPO" in
       /REPLACE_*|'')
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
       /*) ;;
       *)
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
     esac
     AAVA_RECOVERY_SCRIPT="$(mktemp)"
     trap 'rm -f -- "$AAVA_RECOVERY_SCRIPT"' EXIT
     curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/$AAVA_RECOVERY_REF/scripts/update-recover.sh" -o "$AAVA_RECOVERY_SCRIPT"
     sudo bash "$AAVA_RECOVERY_SCRIPT" --repo "$AAVA_REPO" --ref "$AAVA_RECOVERY_REF" --include-ui
   )
   ```

   The host needs `python3`; follow the [existing recovery prerequisites](INSTALLATION.md#update-planner-recovery-including-issue-518). Review the script's local-change choice and update plan before answering its final confirmation. The command does not include `--yes`. Keep its printed `/var/tmp/aava-update-recovery-*` directory and private logs. Do not start another update while it runs.
3. Require a successful command result and **Recovery completed**, then [check the result before reopening calls](#check-the-result-before-reopening-calls): confirm the source version, replaced service images, accounts, Agents and History, and the agreed test call. Open the updated Admin and check a fresh update preview; the ownership refusal should be absent. If recovery fails or the refusal returns, keep its recovery directory and job ID and [get upgrade help](../README.md#community-and-support) before another attempt.

After the fixed 8.x Admin is running, its status reads run as the checkout owner and no longer introduce these root-owned Git files. This does not prevent a separate root-run Git command or an older Admin from creating another ownership mismatch. Do not treat a successful repair alone as proof that calls work.

<a id="data-directory-group"></a>

### If Prepare for 8.0 says Preparation is unavailable on a standard installation

With the **8.0.1 CLI**, keep the standard installer layout. Admin must run as `1000:1000` for the shared layout, and `data/` must have owner 1000, the host Asterisk account’s nonzero primary group and mode 2775. An exact match with Admin’s host user and group still works. An existing `data/upgrade-prep` must match both the user and group of `data/`. If the CLI names either directory, compare their ownership and check `id -g asterisk` on the host. Stop and get help for unexpected owners or groups. The CLI leaves existing permissions in place.

**8.0.0 CLI only.** Prepare for 8.0 in 8.0.0 requires the `data/` directory to be owned by the Admin account, user **and** group `1000:1000`. The standard installer gives `data/` the Asterisk group instead (user `1000`, group `asterisk`, mode `2775`), so on an installation laid out by `install.sh` `agent prepare-8` shows every server item as **Not checked** and ends with `Resolve the items needing action, then check again.`, and `agent update` stops with `Preparation is unavailable. Check the server and try again.` Neither message names the check. A first failed run can also leave `data/upgrade-prep` with the Asterisk group, which makes the next run fail in the same way after `data/` is corrected. Tracked as [issue #987](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/987).

The engine and Admin write their files as user `1000`, so `data/` does not need the Asterisk group for AVA to run. Call recordings and other media that Asterisk must read stay in `asterisk_media/`, which this procedure does not touch.

These steps are for a rootful installation laid out by `install.sh`. A rootless Docker installation keeps its original user and is not laid out this way: do not change its groups. If Prepare refuses in the same way there, keep the output and [get upgrade help](../README.md#community-and-support).

1. Keep new calls paused. In the root shell from **Before you start**, change to the installation path and confirm the layout: `stat -c '%u:%g %a %n' data`, then, only if it exists, `stat -c '%u:%g %a %n' data/upgrade-prep`. Confirm user 1000 on both directories and compare the group with `id -g asterisk`. Continue only if the differing group is the verified Asterisk group.
2. Give `data/` the Admin group: `chgrp 1000 data`. If `data/upgrade-prep` exists, run `chgrp -R 1000 data/upgrade-prep` as well. Do not change the user, the mode, or any other directory.
3. Run `agent prepare-8 --ref v8.0.0` again. **Server**, **File ownership**, **Admin accounts** and **Calls** should now read **Ready**; continue with the route you chose.

If the items still read **Not checked** after this change, the cause is different: keep the output and [get upgrade help](../README.md#community-and-support).

### Pre-release optional-service recovery

Released 7.x installations have no legacy agent layout and use initialization;
this recovery applies only to pre-release 8.0 installations with legacy optional
state. If the AVA Bot page reports `refused: preceding definition not retained`,
the optional update did not change AVA Bot: the preceding bot and agent keep
running. Retry alone cannot supply the missing definition.

1. Preserve the failed update log and verified recovery copy. Confirm the earlier
   updater has stopped using the [stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused).
2. Return to the exact previous revision using the installation's reviewed recovery
   plan, preserving current optional state and running images. If that revision or
   recovery plan is unknown, [get upgrade help](../README.md#community-and-support).
3. From that revision, update through **System → Updates** using the current
   target-ref update runner, or the **current CLI** whose `agent update` captures
   the preceding effective Compose definition before checkout. Confirm that capture
   succeeds before proceeding. An older updater or manual checkout cannot provide
   this guarantee. Keep the installation's exact project and ordered Compose files.
4. Check the AVA Bot page's channel and agent-lane status. Preserve deliberately
   disabled lane intent and the saved Tools policy. If installation fails again,
   keep its reason and [get upgrade help](../README.md#community-and-support).

Do not reconstruct `.ava-rollback-ag2.json` from containers or Git history, edit
the migration journal, or delete state to bypass the refusal. Forward migration
publishes the harness directory by displacement inside `bot_private`; copy-back
publishes current harness state into a fresh named legacy volume mounted at the
old image's fixed `/var/lib/ava-agent` path. The retained previous volume is left
untouched. These are installer-managed operations, not manual directory moves.
The separate “unsupported mount layout” refusal requires reviewed storage
normalization before retry; automatic remapping is not supported.

### Go back to the previous version

On rootful Docker, use the same root shell for downloading/checking/extracting tools and for backup/restore. If reopening a terminal, run `sudo -i` **before** setting the absolute `INSTALL`, `TOOLS` and `BACKUP` paths; obtain a fresh same-account tool extraction using the [verified recovery-copy procedure](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading) if needed. Rootless Docker keeps the original daemon-owning user; do not add blanket `sudo`.

Return to the previous release by restoring the pre-upgrade snapshot or verified recovery copy with its matching source, service images, configuration and databases, including `data/operator/agents.db`. Checking out an older tag and recreating containers against migrated data is unsupported. The engine refusal `Legacy Context migration failed; refusing to start` with error detail `unsupported tool configuration scope(s): hangup_call` means the older code cannot read that Agent policy; restore the matching snapshot rather than deleting or editing the database to force startup.

The steps below cover restoring the saved 7.x installation after the upgrade. Full backup and restore of an installation already running 8.0 remains [qualification pending](BACKUP_8.md#restore-a-full-server-backup).

1. Keep new calls paused. Restoring activates the older data and keeps newer records only in a separate private directory; the script offers no merge or retain-newer-records option. If those records must remain active, stop for a compatible data plan. The complete restore preserves the newer installation for review; it does not merge databases.
2. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Match your saved **Job:** ID and start time to **Recent Runs**. Its Target is the intended destination, not proof of the updater version that started it. If you cannot identify it, [get upgrade help](../README.md#community-and-support).
3. Follow the [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) using the published tag's `scripts/ava-restore-7x.sh --install ABS --backup ABS --dry-run`. Use the original installation path and the verified recovery copy. Read its plan; only after reviewing it replace `--dry-run` with `--apply` and answer its interactive confirmation. Do not hand-create project, volume or image-recovery files. Use this route after a successful upgrade too; a successful 8.0 run does not offer Rollback. If you use a Compose override, the restored 7.7.5 Admin can omit it when a restart fails its readiness check. Until you return to 8.0, use the host restart command printed by the restore tool. It names your project and lists each `-f` file in order. It recreates only `ai_engine`, not every service. A successful restore saves it as `host_engine_recreate_command` in the private `.ava-restore-*/result.json` beside the installation. If the engine was stopped or missing in the backup, keep it stopped until a separate start/readiness plan is approved.
4. For a job **started by 8.0**, use **Rollback** only on the newest eligible failed, cancelled or validation-failed run when offered. This does not include the first 7.x-started job. Older backups may be refused after re-upgrade. Keep them; do not move branches, edit job records or select an earlier job to bypass a refusal. If no action is offered, [get upgrade help](../README.md#community-and-support) and use the same verified-copy procedure.
5. Check the restored source and running image IDs, accounts, Agents and History. The restore must restore the saved image names as well as image IDs so a later service restart by 7.7.5 Admin cannot silently select the newer images. Follow the procedure's image comparison and agreed test call before reopening normal routing.

## Sign in and create a named administrator

After the upgrade, sign in with your existing recovery administrator account,
change its password when prompted, then create and sign in with a named
administrator account. **No account changes are needed before the upgrade.**

1. Open Admin after the completed update and sign in with the existing recovery
   administrator. If **Password Change Required** appears, enter the current
   password and choose the new password. A recovery password change ends that
   session; sign in again with the new password.
2. Open **Users & Roles → Add user**. Choose the person's username and password,
   select **Administrator**, and save. Keep the host-managed recovery account;
   it is not the named account used for chat linking or placed calls.
3. Sign out, then sign in with the new named administrator. Verify access to
   Agents, settings and call history. Complete any required password prompt.
   Link chat only from that named person's account if you choose to enable it.
4. Verify that the named account still works after the planned Admin restart.
   Follow the documented host recovery route if access fails; do not edit or
   delete account databases to bypass the transition.

This sign-in transition does not prove call readiness. The release's account,
restart, reset and rootless observations will be recorded separately in the
[8.0 validation matrix](baselines/golden/v8.0.0-validation-matrix.md).

### Preparation notice on 7.7.7

The released 7.7.7 **Prepare for 8.0** screen cannot display the new
account-migration-included note. It may therefore omit this explanatory message
even when the update offer and readiness checks have been verified separately.
That display limitation does not perform or skip the account transition: follow
the steps above **after** the hop. The 8.0 preparation screen can display the
included notice for future checks. Do not treat a missing note, an update offer
or a rendered notice as proof that post-upgrade sign-in was tested.

## What changes in 8.0

- **Home can show an upgrade checklist.** It appears for 30 days after a positively identified 7.x Agent-database upgrade. Fresh installations and unknown/older origins do not show it. “I have reviewed the agent settings” records the installation review; “Hide for all administrators” hides the card for everyone. Linking your own chat hides your personal step. Asterisk completion needs current connection, dialplan and self-test evidence; a checklist is not a call guarantee.
- **Agents own conversation text where safe.** Review greeting/prompt ownership in Agents rather than editing former Context defaults. Existing Agents are not updated by hand-editing old Context YAML. Hosted personas retain their provider ownership. [Migration details and retired keys](MIGRATION.md#agent-greeting-and-prompt)
- **Settings use Save Changes.** Pipeline selection waits for saving; Environment has a separate pending apply action for earlier changes. [UI changes](MIGRATION.md#admin-ui-changes)
- **Knowledge is optional and granted per Agent.** Configuration import preserves the installed vault; restoring notes requires deliberate extraction and adoption. Hosted ElevenLabs has additional limits. [Knowledge](knowledge.md)
- **AVA Bot and Ask AVA use the signed-in/linked person's permissions.** Ask AVA and typed Agent tests need supported same-host Admin/engine pairing; separate hosts are not qualified for them. Chat approval defaults on with installation-wide limits. [Bot operations](ava-bot.md#control-changes-from-a-direct-chat)
- **AVA Bot is optional and non-MIT** (Elastic License 2.0); it runs separately from MIT Core. Review [licensing](../README.md#licensing). Use **Remove** on the AVA Bot page: **Remove, keep data** is the default; **Remove and erase** explicitly deletes optional data after acknowledged agent purge. The same host commands are `bash scripts/optional-bot.sh --remove` and `bash scripts/optional-bot.sh --remove --erase`, using the installation's actual Compose settings. Core history is retained by both choices. See [removal and reinstall](ava-bot.md#remove-and-reinstall). Turning off chat approval alone does not stop the bot container.
- **An upgrade never installs optional services.** Installed AVA Bot is rebuilt and restarted last, after AVA is healthy. If that step fails, the upgrade still succeeds and the **AVA Bot** page shows the reason with **Retry optional installation**; AVA answers chat itself meanwhile. AVA Bot is one optional service (`ava_bot`) containing chat channels and the agent lane. Their status is reported separately; Docker health checks channels. Restarting AVA Bot restarts both modules. **Turn on the agent lane** on the **AVA Bot** page explicitly enables that lane and restarts the package, including channels. The Tools switch keeps its saved routing policy; it does not control module readiness.
- **On FreePBX, the server's firewall can block the optional services.** If AVA Bot can't be installed or stays offline, select **Fix host network** where AVA names the cause, or run `sudo bash scripts/host-network-fix.sh` from the installation. After any Docker restart, the same command repeats the update storage preparation. [Steps](ava-bot.md#if-the-chat-service-cant-be-installed-or-stays-offline)

A fork, split-server installation, GPU host or remote PBX needs the recovery plan for that installation and a test through its actual call route. If that plan is missing, [get upgrade help](../README.md#community-and-support).

## Proxmox LXC memory check for issue 986

**Guest verification pending.** The 8.0.0 Admin preview can report only 64 MiB when Docker runs inside a Proxmox LXC guest with lxcfs. Use the [host CLI route](#route-2-host-cli) from the AVA installation inside the guest to reach the first published fix. Follow the normal preparation, recovery and call pause requirements. Installing a newer CLI alone does not replace the Admin preview.

[lxcfs](https://linuxcontainers.org/lxcfs/introduction/) can serve cgroup-aware values for procfs files. A [Docker memory limit](https://docs.docker.com/engine/containers/resource_constraints/) on the process reading the guest's memory file can therefore affect the measurement itself. The updated helper limits its own [address space](https://docs.python.org/3/library/resource.html#resource.RLIMIT_AS) before loading the probe. It retains the read-only mount, network isolation and process limit. Other helpers keep their memory caps. Do not disable lxcfs, grant privileged access or override the reported capacity.

### Reporter check on the next published tag

1. Record the installed tag, Admin image revision, Proxmox VE and lxcfs versions, guest distribution, Docker version and the guest's configured RAM and swap. Use the installation owner inside the guest. Keep hostnames, addresses and credentials private.
2. From the AVA checkout, inspect the guest and the CLI checks close together. Use the same services in the preview. Include Local AI only if installed and selected.

   ```sh
   grep -E '^(MemTotal|MemAvailable|SwapFree):' /proc/meminfo
   docker version --format '{{.Server.Version}}'
   agent update-preflight --services ai_engine,admin_ui,local_ai_server
   ```

3. In the updated Admin UI, open **System → Updates** and request a fresh preview with the same selection. Stop before applying a change. If there is no available preview, record that limitation. For the reported 48 GiB allocation, check that the false 64 MiB refusal has disappeared. Compare with guest capacity, never the physical Proxmox node's total. Allow for changing free memory.
4. Local AI still requires at least 3584 MiB physical memory and 8 GiB across available RAM and free swap. Genuine resource and storage refusals must remain in effect. Report the redacted values, selected services, preview result and CLI outcome in [issue 986](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/986). A preview alone does not verify upgrade or recovery.
