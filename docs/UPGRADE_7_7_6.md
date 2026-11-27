# Updating through 7.7.6

7.7.6 is the stepping stone for an installation upgrading from 7.x to 8.x. Use the release guide and a verified published release or RC tag for each hop. Tag names shown by the templates below are placeholders, not assertions that a release has been published. Do not replace a missing corrected tag with v7.7.5 or main.

## Follow an interrupted update

If the browser loses its connection after submitting an update, open Recent Runs and follow that same job. Do not submit another update to discover whether the first one started. AVA keeps an unconfirmed reservation until it can establish what happened.

An update can be running, stopped with a saved result, or unconfirmed. Check again refreshes the observation; it does not launch an updater. If AVA can verify that an unfinished updater has stopped, it offers **Mark this update as stopped** with a confirmation. That action records the job as cancelled and releases its reservation. It does not stop containers, restore files, or delete the job or its backup. AVA checks again before accepting the action. If Docker is unavailable or an updater might still be running, restore the connection and check again; do not delete lock files or edit job records.

An update failure does not automatically restore a preparation backup. Restore is a separate, explicit operation using the supported restore procedure and its verified recovery data. Keep that data until the installation and calls have been checked.

## Update file ownership

These steps apply when Updates reports one of the specific checkout-owner refusals for **Git metadata** or **updater state**. They are not a general fix for unrelated update failures. Older installed Admin/helper versions may still need this first recovery step; refreshing update information or allowing an image build does not by itself replace a cached helper.

1. Keep new calls paused. Confirm that the earlier updater has stopped and record the installation path and target release. If its state is unconfirmed, resolve that uncertainty before running recovery.
2. Verify the corrected published tag in the release guide. Use the 7.7.6 block for the first hop to 7.7.6, or the 8.x block for the major hop. If a suitable corrected tag is unavailable, stop and get upgrade help.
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
