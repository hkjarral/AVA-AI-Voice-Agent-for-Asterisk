export const ownershipRefusal = (value: unknown) => typeof value === 'string' &&
  /(?:^|\r?\n)ERR: checkout owner UID [0-9]+ differs from (?:Git metadata|updater state) owner UID (?:[0-9]+|unknown) at [^\r\n]+; use host CLI recovery(?:\r?\n|$)/.test(value);

// Deliberately independent of remote branch names, selected jobs and their log text.
// A corrected published tag must be verified before replacing the placeholder.
export const OWNERSHIP_RECOVERY_TEMPLATE = String.raw`AAVA_RECOVERY_REF='REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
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
)`;
