# Updating through 7.7.6

7.7.6 is the stepping stone for an installation upgrading from 7.x to 8.x. Use the [release guide](INSTALLATION.md#upgrade-to-v776-existing-checkout) and a verified published release or RC tag for each hop. Before the 8.0 hop, run [Prepare for 8.0](PREPARE_FOR_8.md). Tag names shown by the templates below are placeholders, not assertions that a release has been published. Do not replace a missing corrected tag with v7.7.5 or main.

## Follow an interrupted update

If the browser loses its connection after submitting an update, open Recent Runs and follow that same job. Do not submit another update to discover whether the first one started. AVA keeps an unconfirmed reservation until it can establish what happened.

An update can be running, stopped with a saved result, or unconfirmed. Check again refreshes the observation; it does not launch an updater. If AVA can verify that an unfinished updater has stopped, it offers **Mark this update as stopped** with a confirmation. That action records the job as cancelled and releases its reservation. It does not stop containers, restore files, or delete the job or its backup. AVA checks again before accepting the action. If Docker is unavailable or an updater might still be running, restore the connection and check again; do not delete lock files or edit job records.

An update failure does not automatically restore a preparation backup. Restore is a separate, explicit operation using the supported restore procedure and its verified recovery data. Keep that data until the installation and calls have been checked.

### Unreadable update record

AVA cannot automatically mark an unreadable saved job as stopped: its installation identity and recovery anchors cannot be trusted. This is a host-recovery limitation, not permission to discard the reservation. Keep the saved JSON, logs, locks and backups unchanged. Do not run `update-recover.sh`, select an older rollback, or submit another update to bypass this condition.

1. Connect to the **original AVA server**. Use the same Docker user and context as the installation. If either is unclear, ask the maintainer; do not add `sudo` or switch contexts just to obtain an empty result.
2. Replace both placeholders below with the job ID shown in Recent Runs and the confirmed installation path. This block prints file metadata and runner identity/state only. It does not read job JSON, environment variables or log contents, and it does not acquire, release or delete an updater lock.

```bash
AAVA_JOB_ID='REPLACE_WITH_THE_32_HEX_JOB_ID'
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
(
  set -e
  if ! [[ "$AAVA_JOB_ID" =~ ^[0-9a-f]{32}$ ]]; then
    printf '%s\n' 'Replace AAVA_JOB_ID with the exact 32-character job ID from Recent Runs.' >&2
    exit 2
  fi
  case "$AAVA_REPO" in
    /REPLACE_*|''|/)
      printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
      exit 2 ;;
    /*) ;;
    *) exit 2 ;;
  esac
  cd -- "$AAVA_REPO"
  docker context show
  for AAVA_FILE in ".agent/updates/jobs/$AAVA_JOB_ID.json" .agent/updates/control.lock .agent/updates/update.lock; do
    if [ -e "$AAVA_FILE" ] || [ -L "$AAVA_FILE" ]; then
      stat -c 'file=%n type=%F inode=%i size=%s owner=%u:%g mode=%a' -- "$AAVA_FILE"
    else
      printf 'Not present: %s\n' "$AAVA_FILE"
    fi
  done
  AAVA_FILTER="name=^/?aava-(update|rollback)-${AAVA_JOB_ID:0:12}$"
  docker ps -a --no-trunc --filter "$AAVA_FILTER" --format 'id={{.ID}} name={{.Names}} state={{.State}}'
  for AAVA_RUNNER in $(docker ps -aq --no-trunc --filter "$AAVA_FILTER"); do
    docker inspect --type container --format 'id={{.Id}} name={{.Name}} state={{.State.Status}} running={{.State.Running}} pid={{.State.Pid}}' "$AAVA_RUNNER"
  done
)
```

3. A matching runner means you must follow that same operation. **An empty runner list does not prove that the reservation can be cleared**: preparation or an uncertain Docker request may still be in progress. File metadata does not prove a lock is free. Do not remove files or hand-edit a terminal status.
4. Give the maintainer the job ID and these metadata-only results through your private support channel. The maintainer must establish the original installation and operation before repair. If a complete verified recovery copy is available, review the [supported verified restore procedure](#supported-verified-restore); its own identity, idle and updater guards must permit it. If it refuses or no verified copy exists, keep the installation unchanged and [get upgrade help](../README.md#community-and-support).

### Supported verified restore

This is separate from the Web Rollback button and its smaller code/config backup. Use the **complete verified recovery-tool bundle associated with your full recovery copy**, outside the installed checkout; keep all seven `upgrade_recovery` modules beside the saved script. Do not guess a tag, use a single downloaded script, or substitute a partially updated checkout. If you do not have that verified toolset and copy, ask the maintainer before proceeding.

In the original Docker user/context and a persistent SSH terminal, run the saved bundle's `scripts/ava-restore-7x.sh` with `--install` set to the confirmed installation and `--backup` set to the verified full copy. Start with `--dry-run`. Read every refusal and the exact source, images, services and newer-state preservation plan; do not add an override to get past an unreadable record. A successful preview is not a restore. Only after that plan is verified, the previous updater is proven stopped, and new calls are blocked may the operator repeat the same command with `--apply` and answer its real terminal confirmations. Use `--check-restored` afterward and check source, images, Agents, History, login and calls. A guard refusal requires maintainer assistance, not deletion of the saved job or locks.

## Update file ownership

These steps apply when Updates reports one of the specific checkout-owner refusals for **Git metadata** or **updater state**. They are not a general fix for unrelated update failures. Older installed Admin/helper versions may still need this first recovery step; refreshing update information or allowing an image build does not by itself replace a cached helper.

1. Keep new calls paused. Confirm that the earlier updater has stopped and record the installation path and target release. If its state is unconfirmed, resolve that uncertainty before running recovery.
2. Verify the corrected published tag in the [release guide](INSTALLATION.md#upgrade-to-v776-existing-checkout). Use the 7.7.6 block for the first hop to 7.7.6, or the 8.x block for the major hop. If a suitable corrected tag is unavailable, stop and get upgrade help.
3. Copy the appropriate complete block into an SSH terminal on the AVA server, preferably inside a persistent terminal session. Replace both placeholders with the verified tag and confirmed absolute installation path. The unchanged template refuses to download or run anything. Read the script's local-change choices before proceeding; do not discard changes you need.
4. Keep the recovery directory and examine the result. Recovery can build and restart services as part of the requested update; this is not a read-only permission check. Check the installation and calls before resuming normal use.

### First hop: 7.7.6

```bash
AAVA_RECOVERY_REF='REPLACE_WITH_VERIFIED_7_7_6_RELEASE_OR_RC_TAG'
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
(
  set -e
  if ! [[ "$AAVA_RECOVERY_REF" =~ ^v7\.7\.6(-rc[.-]?[0-9]+)?$ ]]; then
    printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified corrected 7.7.6 release or RC tag. Do not use v7.7.5 or main.' >&2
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

### Major hop: 8.x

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

After the corrected Admin and helper are installed, normal Web reads and updates run as the checkout owner. That prevents the ownership issue from recurring on the qualified path; it does not repair an existing mixed-owner installation or qualify an older cached helper. Preserve the recovery evidence if either exact refusal remains.
