export const ownershipRefusal = (value: unknown) =>
    typeof value === 'string' &&
    /(?:^|\r?\n)ERR: checkout owner UID [0-9]+ differs from (?:Git metadata|updater state) owner UID (?:[0-9]+|unknown) at [^\r\n]+; use host CLI recovery(?:\r?\n|$)/.test(
        value
    );

export type RecoveryStage = '7.7.6' | '8';

export const ownershipRecoveryStage = (ref: unknown): RecoveryStage | null => {
    if (typeof ref !== 'string') return null;
    if (ref === 'release/7.7') return '7.7.6';
    if (/^v7\.7\.(?:[6-9]|[1-9][0-9]+)(?:-rc[.-]?[0-9]+)?$/.test(ref)) return '7.7.6';
    return /^v8\.[0-9]+\.[0-9]+(?:-rc[.-]?[0-9]+)?$/.test(ref) ? '8' : null;
};

export function ownershipRecoveryTemplate(stage: RecoveryStage, selectedRef?: string): string {
    if (stage !== '7.7.6' && stage !== '8') throw new Error('Choose the recovery release stage');
    const label =
        stage === '8'
            ? 'corrected 8.x release or RC tag'
            : '7.7.6 or later release or RC tag or release/7.7';
    const placeholder = ownershipRecoveryStage(selectedRef) === stage ? selectedRef! :
        stage === '8'
            ? 'REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG'
            : 'release/7.7';
    const pattern =
        stage === '8'
            ? String.raw`^v8\.[0-9]+\.[0-9]+(-rc[.-]?[0-9]+)?$`
            : String.raw`^(release/7\.7|v7\.7\.([6-9]|[1-9][0-9]+)(-rc[.-]?[0-9]+)?)$`;
    // A selected ref is included only after the fixed release-stage allowlist accepts it.
    // The operator verifies the maintenance head/tag and installation path.
    return String.raw`AAVA_RECOVERY_REF='${placeholder}'
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
(
  set -e
  if ! [[ "$AAVA_RECOVERY_REF" =~ ${pattern} ]]; then
    printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified ${label}. Do not use v7.7.5 or main.' >&2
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

// Static host-only repair: no path from an updater error becomes privileged input.
// Inventory the guard's complete scope, then mutate only an already-open index fd.
export const isolatedIndexRepairTemplate = String.raw`AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
AAVA_OWNER='REPLACE_WITH_CONFIRMED_INSTALLATION_ACCOUNT'
sudo python3 - "$AAVA_REPO" "$AAVA_OWNER" <<'PY'
import os, pwd, stat, subprocess, sys

def refuse(message):
    raise SystemExit('No repair made: ' + message)

repo, account = sys.argv[1:]
if 'REPLACE_WITH' in repo or 'REPLACE_WITH' in account or not os.path.isabs(repo) or repo == '/':
    refuse('replace the installation path and account placeholders')
if os.path.realpath(repo) != repo:
    refuse('installation path must be canonical and have no symlink components')
owner = pwd.getpwnam(account)
root = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
root_stat = os.fstat(root)
if owner.pw_uid == 0 or (root_stat.st_uid, root_stat.st_gid) != (owner.pw_uid, owner.pw_gid):
    refuse('confirmed non-root account must own the installation directory and group')
os.fchdir(root)
gitdir = os.open('.git', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
index = os.open('index', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=gitdir)
original = os.fstat(index)
if not stat.S_ISREG(original.st_mode) or original.st_nlink != 1 or original.st_uid == owner.pw_uid:
    refuse('index must be a single-link regular file with a mismatched owner')

def as_owner():
    os.initgroups(account, owner.pw_gid)
    os.setgid(owner.pw_gid)
    os.setuid(owner.pw_uid)

# Git runs without root privileges; checkout-controlled configuration never runs as root.
git_env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
tracked = subprocess.run(['git', '--git-dir=.git', '--work-tree=.', 'ls-files', '-z'],
                         check=True, stdout=subprocess.PIPE, env=git_env,
                         preexec_fn=as_owner).stdout.split(b'\0')
paths = {'.git', '.agent'}
for raw in tracked:
    if not raw:
        continue
    path = os.fsdecode(raw)
    if path.startswith('/') or '..' in path.split('/'):
        refuse('unsafe tracked path')
    while path:
        paths.add(path)
        path = os.path.dirname(path)
for base in ('.git', '.agent'):
    if os.path.lexists(base):
        for directory, dirs, files in os.walk(base, followlinks=False, onerror=lambda error: refuse('cannot inventory ownership scope')):
            paths.update(os.path.join(directory, name) for name in dirs + files)
for path in sorted(paths):
    try:
        value = os.lstat(path)
    except FileNotFoundError:
        continue
    if stat.S_ISLNK(value.st_mode):
        refuse('symlink in the ownership scope; use reviewed broader recovery')
    if path != '.git/index' and value.st_uid != owner.pw_uid:
        refuse('ownership damage extends beyond .git/index; use reviewed broader recovery')
current = os.stat('index', dir_fd=gitdir, follow_symlinks=False)
if (current.st_dev, current.st_ino, current.st_nlink) != (original.st_dev, original.st_ino, 1):
    refuse('index changed during inspection')
os.fchown(index, owner.pw_uid, owner.pw_gid)
print('Repaired only .git/index owner/group. Retry the preview; no update was started.')
PY`;

export const OWNERSHIP_RECOVERY_TEMPLATE = ownershipRecoveryTemplate("8");
