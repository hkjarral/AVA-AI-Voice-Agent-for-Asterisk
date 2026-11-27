export const ownershipRefusal = (value: unknown) =>
    typeof value === 'string' &&
    /(?:^|\r?\n)ERR: checkout owner UID [0-9]+ differs from (?:Git metadata|updater state) owner UID (?:[0-9]+|unknown) at [^\r\n]+; use host CLI recovery(?:\r?\n|$)/.test(
        value
    );

export type RecoveryStage = '7.7.6' | '8';

export const ownershipRecoveryStage = (ref: unknown): RecoveryStage | null => {
    if (typeof ref !== 'string') return null;
    if (/^v7\.7\.6(?:-rc[.-]?[0-9]+)?$/.test(ref)) return '7.7.6';
    return /^v8\.[0-9]+\.[0-9]+(?:-rc[.-]?[0-9]+)?$/.test(ref) ? '8' : null;
};

export function ownershipRecoveryTemplate(stage: RecoveryStage): string {
    if (stage !== '7.7.6' && stage !== '8') throw new Error('Choose the recovery release stage');
    const label = stage === '8' ? '8.x' : '7.7.6';
    const placeholder =
        stage === '8'
            ? 'REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
            : 'REPLACE_WITH_VERIFIED_7_7_6_RELEASE_OR_RC_TAG';
    const pattern =
        stage === '8'
            ? String.raw`^v8\.[0-9]+\.[0-9]+(-rc[.-]?[0-9]+)?$`
            : String.raw`^v7\.7\.6(-rc[.-]?[0-9]+)?$`;
    // Only trusted stage constants form this template; refs and paths are supplied
    // by the operator after verifying the corrected published release.
    return String.raw`AAVA_RECOVERY_REF='${placeholder}'
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
(
  set -e
  if ! [[ "$AAVA_RECOVERY_REF" =~ ${pattern} ]]; then
    printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified corrected ${label} release or RC tag. Do not use v7.7.5 or main.' >&2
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
}
