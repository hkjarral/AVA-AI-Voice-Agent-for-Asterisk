#!/usr/bin/env bash
# Recover AAVA installations when the Admin UI update planner cannot run.
#
# This script intentionally wraps the supported `agent update` path. It repairs
# only bounded metadata ownership that older updater paths commonly left behind,
# repairs enough Git metadata for safe inspection, captures diagnostics/backups,
# installs the requested CLI, and then lets the CLI perform the real update,
# database snapshots, Docker changes, and check.

set -Eeuo pipefail

REPO_DEFAULT="/opt/Asterisk-AI-Voice-Agent"
REMOTE="origin"
REF="latest"
LOCAL_CHANGES="ask"
CHECKOUT_MODE="auto"
INCLUDE_UI="true"
AGENT_BIN="/usr/local/bin/agent"
YES="false"
PLAN_ONLY="false"
SKIP_REPAIR="false"
SKIP_CHECK="false"
STASH_UNTRACKED="false"

REPO=""
RECOVERY_DIR=""
TRAVERSAL_STATE=""
TEMP_HOME=""
TEMP_CLI_DIR=""
TEMP_BRANCH_CLI_DIR=""
TEMP_SQLITE_DIR=""
SETPRIV_BIN=""
TARGET_UID=""
TARGET_GID=""
TARGET_GROUPS=""
TARGET_HOME=""
UNMERGED_COPIED="false"

usage() {
  cat <<'USAGE'
Usage:
  sudo bash scripts/update-recover.sh [options]

For a stuck upgrade, use a verified corrected 7.7.x or 8.x release or RC tag
from the upgrade guide. Choose 7.7.7 for the first hop or 8.x for the major hop.
Do not use the v7.7.5 script or substitute main. If no corrected tag is
available, stop and get upgrade help. Run this only after the selected release is published:
  AAVA_RECOVERY_REF=v8.0.0
  AAVA_RECOVERY_STATUS=0
  AAVA_RECOVERY_SCRIPT="$(mktemp)" &&
    curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/${AAVA_RECOVERY_REF}/scripts/update-recover.sh" -o "${AAVA_RECOVERY_SCRIPT}" &&
    sudo bash "${AAVA_RECOVERY_SCRIPT}" --repo /opt/Asterisk-AI-Voice-Agent --ref "${AAVA_RECOVERY_REF}" --include-ui
  AAVA_RECOVERY_STATUS=$?
  rm -f "${AAVA_RECOVERY_SCRIPT:-}"
  ( exit "${AAVA_RECOVERY_STATUS}" )

Options:
  --repo PATH                  AAVA checkout path (default: current Git checkout, then /opt/Asterisk-AI-Voice-Agent)
  --ref REF                    Target release tag or branch (default: latest published release)
  --remote NAME                Git remote to update from (default: origin)
  --local-changes POLICY       ask, retain, overwrite, or abort (default: ask)
  --include-ui                 Rebuild/restart Admin UI if needed (default)
  --no-include-ui              Exclude Admin UI rebuild/restart
  --checkout auto|true|false   Allow branch checkout; auto=false for release tags, true for branches
  --agent-bin PATH             Agent CLI path to install/run (default: /usr/local/bin/agent)
  --yes                        Do not ask for the final confirmation
  --plan-only                  Stop after installing CLI, repairing metadata, and writing a plan
  --no-repair                  Skip bounded ownership repair
  --skip-check                 Pass --skip-check to agent update
  --stash-untracked            Include untracked files in retain-mode updater stash
  -h, --help                   Show this help

Local-change policies:
  ask        Prompt in an interactive terminal if tracked code changes are present
  retain     Stash tracked local changes and reapply them after the update; may conflict
  overwrite  Discard tracked source-code edits after preserving recovery patches
  abort      Stop before update if tracked local changes are present

Safety:
  The script captures diagnostics, tracked-change patches, and a best-effort
  config/data backup before update. It may repair .git and Git-tracked path
  ownership before it can inspect local changes; later ownership repair is
  limited to .agent. Untracked runtime/operator files are not removed unless
  the underlying updater is explicitly run with a compatible untracked-stash
  policy.
USAGE
}

log() {
  printf '%s\n' "$*"
}

die() {
  log "ERROR: $*" >&2
  exit 2
}

warn() {
  log "WARN: $*" >&2
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"
}

need_python3() {
  local observed
  command -v python3 >/dev/null 2>&1 || die "python3 not found; recovery requires Python 3.6 or newer with the sqlite3 module. Install a supported interpreter as python3, then rerun recovery."
  if ! observed="$(python3 -I -S -B -c '
import sys
print(".".join(str(part) for part in sys.version_info[:3]))
if sys.version_info < (3, 6):
    sys.exit(1)
try:
    import sqlite3
    supported = True
except ImportError:
    supported = False
sys.exit(0 if supported else 1)
'
)"; then
    die "Python ${observed:-unknown} detected; recovery requires Python 3.6 or newer with the sqlite3 module. Install a supported interpreter as python3, then rerun recovery."
  fi
}

# Inspect only the inputs this script snapshots, before creating recovery state.
check_online_sqlite_prerequisite() {
  local detail
  if ! detail="$(python3 -I -S -B -c '
import os, shlex, sqlite3, stat, sys
root = sys.argv[1]
if callable(getattr(sqlite3.Connection, "backup", None)):
    sys.exit(0)
try:
    paths = [os.path.join(root, "data/operator/agents.db"), os.path.join(root, "data/call_history.db")]
    configured = os.environ.get("CALENDLY_DB_PATH")
    if not configured:
        envfile = os.path.join(root, ".env")
        if os.path.lexists(envfile):
            if os.path.islink(envfile):
                raise ValueError("symlinked .env")
            fd = os.open(envfile, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise ValueError("non-file .env")
            with os.fdopen(fd, encoding="utf-8") as stream:
                for line in stream:
                    line = line.strip()
                    if line.startswith("export "):
                        line = line[7:]
                    key, separator, value = line.partition("=")
                    if separator and key.strip() == "CALENDLY_DB_PATH":
                        values = shlex.split(value, comments=True)
                        if len(values) > 1:
                            raise ValueError("ambiguous CALENDLY_DB_PATH")
                        configured = values[0] if values else ""
    configured = configured or "data/operator/calendly.db"
    if "$" in configured:
        raise ValueError("expanded CALENDLY_DB_PATH")
    for prefix, relative in (("/app/project/", ""), ("/app/data/", "data/")):
        if configured.startswith(prefix):
            configured = relative + configured[len(prefix):]
            break
    journal = os.path.abspath(os.path.join(root, configured))
    if journal == root or os.path.commonpath((root, journal)) != root:
        raise ValueError("CALENDLY_DB_PATH is not a file inside checkout")
    paths.append(journal)
    for path in paths:
        parent = os.path.dirname(path)
        while parent != root:
            if os.path.islink(parent):
                raise ValueError("symlinked SQLite parent")
            parent = os.path.dirname(parent)
        try:
            os.lstat(path)
        except FileNotFoundError:
            continue
        else:
            print("Python " + sys.version.split()[0] + " lacks sqlite3.Connection.backup for online SQLite snapshot: " + os.path.relpath(path, root))
            sys.exit(1)
except (OSError, ValueError):
    print("Cannot safely rule out online SQLite snapshot inputs without sqlite3.Connection.backup")
    sys.exit(1)
' "${REPO}")"; then
    die "${detail}; online snapshot prerequisites are unmet. Use a supported host Python with SQLite backup support (Python 3.7+, for example an administrator-managed SCL/IUS interpreter), or the documented manual upgrade route with coherent snapshots. Do not skip preservation."
  fi
}

is_release_ref() {
  [[ "$1" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

normalize_release_ref() {
  local ref="$1"
  if [[ "$ref" =~ ^v?([0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
    printf 'v%s\n' "${BASH_REMATCH[1]}"
    return 0
  fi
  return 1
}

strip_trailing_slashes() {
  local path="$1"
  while [ "$path" != "/" ] && [ "${path%/}" != "$path" ]; do
    path="${path%/}"
  done
  printf '%s\n' "$path"
}

resolve_existing_path() {
  if command -v realpath >/dev/null 2>&1; then
    realpath -e -- "$1"
  else
    readlink -f -- "$1"
  fi
}

redact_remote_url() {
  sed -E \
    -e 's#([[:alpha:]][[:alnum:].+.-]*://)[^/@[:space:]]+@#\1[redacted]@#g' \
    -e 's#([?&](([Aa][Cc][Cc][Ee][Ss][Ss]|[Aa][Uu][Tt][Hh]|[Bb][Ee][Aa][Rr][Ee][Rr]|[Oo][Aa][Uu][Tt][Hh]|[Pp][Rr][Ii][Vv][Aa][Tt][Ee]|[Rr][Ee][Ff][Rr][Ee][Ss][Hh])[_-]?[Tt][Oo][Kk][Ee][Nn]|[Cc][Ll][Ii][Ee][Nn][Tt][_-]?[Ss][Ee][Cc][Rr][Ee][Tt]|[Pp][Aa][Ss][Ss][Ww][Oo][Rr][Dd]|[Tt][Oo][Kk][Ee][Nn])=)[^&#[:space:]]+#\1[redacted]#g'
}

require_plain_recovery_dir() {
  local path="$1"
  if [ -L "${path}" ]; then
    die "refusing symlinked recovery state: ${path}"
  fi
  if [ -e "${path}" ] && [ ! -d "${path}" ]; then
    die "refusing non-directory recovery state: ${path}"
  fi
}

compute_target_groups() {
  local user_name
  if [ -n "${TARGET_GROUPS}" ]; then
    return 0
  fi
  if [ -z "${TARGET_UID}" ]; then
    TARGET_UID="$(stat -c '%u' "${REPO}")" || die "failed to read checkout owner UID"
  fi
  if [ -z "${TARGET_GID}" ]; then
    TARGET_GID="$(stat -c '%g' "${REPO}")" || die "failed to read checkout owner GID"
  fi
  user_name="$(getent passwd "${TARGET_UID}" 2>/dev/null | cut -d: -f1 | head -n 1 || true)"
  if [ -n "${user_name}" ]; then
    TARGET_GROUPS="$(id -G "${user_name}" 2>/dev/null | tr ' ' ',' || true)"
  fi
  TARGET_GROUPS="${TARGET_GROUPS:-${TARGET_GID}}"
}

ensure_owner_context() {
  if [ -z "${TARGET_UID}" ]; then
    TARGET_UID="$(stat -c '%u' "${REPO}")" || die "failed to read checkout owner UID"
  fi
  if [ -z "${TARGET_GID}" ]; then
    TARGET_GID="$(stat -c '%g' "${REPO}")" || die "failed to read checkout owner GID"
  fi
  if [ -z "${TARGET_HOME}" ]; then
    TARGET_HOME="$(getent passwd "${TARGET_UID}" 2>/dev/null | cut -d: -f6 | head -n 1 || true)"
  fi
  if [ -n "${TARGET_HOME}" ] && [ ! -d "${TARGET_HOME}" ]; then
    TARGET_HOME=""
  fi
  compute_target_groups
  if [ "${TARGET_UID}" != "0" ]; then
    SETPRIV_BIN="${SETPRIV_BIN:-$(command -v setpriv || true)}"
    [ -n "${SETPRIV_BIN}" ] || die "setpriv is required to inspect and update checkout as owner UID ${TARGET_UID}; install util-linux and retry"
  fi
}

owner_execution_home() {
  if [ -n "${TARGET_HOME}" ] && [ -d "${TARGET_HOME}" ]; then
    printf '%s\n' "${TARGET_HOME}"
  elif [ -n "${TEMP_HOME}" ]; then
    printf '%s\n' "${TEMP_HOME}"
  else
    die "temporary owner HOME is not prepared"
  fi
}

run_as_checkout_owner_home() {
  ensure_owner_context
  if [ "${TARGET_UID}" = "0" ]; then
    "$@"
  else
    local owner_home
    owner_home="$(owner_execution_home)"
    "${SETPRIV_BIN}" --reuid="${TARGET_UID}" --regid="${TARGET_GID}" --groups="${TARGET_GROUPS}" \
      /usr/bin/env "HOME=${owner_home}" "$@"
  fi
}

safe_chown_tree() {
  local path="$1"
  python3 - "${path}" "${TARGET_UID}" "${TARGET_GID}" <<'PY'
import os
import stat
import sys

root = sys.argv[1]
uid = int(sys.argv[2])
gid = int(sys.argv[3])

st = os.lstat(root)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
    raise SystemExit(f"refusing unsafe ownership root: {root}")

no_follow = getattr(os, "O_NOFOLLOW", 0)
file_flags = os.O_RDONLY | no_follow | os.O_NOCTTY | os.O_CLOEXEC | os.O_NONBLOCK
root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | no_follow)
observed = {}


def identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink, value.st_uid, value.st_gid)


def validate_file(fd, before, rel):
    current = os.fstat(fd)
    if not stat.S_ISREG(current.st_mode) or current.st_dev != st.st_dev:
        raise SystemExit(f"refusing unsafe ownership file: {rel}")
    if current.st_nlink != 1:
        raise SystemExit(f"refusing shared ownership file: {rel}")
    if identity(current) != identity(before):
        raise SystemExit(f"refusing changed ownership file: {rel}")


def remember(value, rel, apply):
    if apply:
        if rel not in observed or identity(value) != identity(observed[rel]):
            raise SystemExit(f"refusing changed ownership entry: {rel}")
    else:
        observed[rel] = value


def walk_error(error):
    raise error


def walk(apply):
    seen = set()
    for dirpath, dirnames, filenames, dirfd in os.fwalk(".", topdown=True,
            follow_symlinks=False, dir_fd=root_fd, onerror=walk_error):
        directory = os.fstat(dirfd)
        if directory.st_dev != st.st_dev:
            raise SystemExit(f"refusing ownership directory on another device: {dirpath}")
        remember(directory, dirpath, apply)
        seen.add(dirpath)
        if apply:
            os.fchown(dirfd, uid, gid)
            observed[dirpath] = os.fstat(dirfd)
        keep = []
        for name in list(dirnames) + filenames:
            rel = os.path.join(dirpath, name)
            try:
                child = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
            except FileNotFoundError:
                if apply:
                    raise SystemExit(f"refusing missing ownership entry: {rel}")
                continue
            remember(child, rel, apply)
            seen.add(rel)
            if stat.S_ISLNK(child.st_mode):
                if (child.st_uid, child.st_gid) != (uid, gid):
                    raise SystemExit(f"refusing symlink requiring ownership repair: {rel}")
                continue  # Already-owner links are untouched and never traversed.
            if stat.S_ISDIR(child.st_mode):
                if child.st_dev != st.st_dev:
                    raise SystemExit(f"refusing ownership directory on another device: {rel}")
                keep.append(name)
                continue
            if not stat.S_ISREG(child.st_mode):
                raise SystemExit(f"refusing unsafe ownership file: {rel}")
            fd = os.open(name, file_flags, dir_fd=dirfd)
            try:
                validate_file(fd, child, rel)
                if apply:
                    os.fchown(fd, uid, gid)
                    observed[rel] = os.fstat(fd)
            finally:
                os.close(fd)
        dirnames[:] = keep
    if apply and seen != set(observed):
        raise SystemExit("refusing changed ownership tree")


try:
    if identity(os.fstat(root_fd)) != identity(st):
        raise SystemExit(f"refusing changed ownership root: {root}")
    # Preflight the entire operation before its first write. Reopen component by
    # component and verify identities at apply, keeping FD use bounded by depth.
    walk(False)
    # Concurrent checkout/Git mutation is unsupported. A later apply failure may
    # leave earlier changes; each file is rechecked and fchowned on the same FD.
    walk(True)
finally:
    os.close(root_fd)
PY
}

safe_chown_tracked_paths() {
  local tracked_list="$1"
  python3 - "${REPO}" "${TARGET_UID}" "${TARGET_GID}" "${TARGET_GROUPS}" "${tracked_list}" "${TRAVERSAL_STATE}" <<'PY'
import os
import shutil
import stat
import subprocess
import sys

repo = sys.argv[1]
uid = int(sys.argv[2])
gid = int(sys.argv[3])
groups = {int(group) for group in sys.argv[4].split(",") if group}
tracked_list = sys.argv[5]
traversal_state = sys.argv[6]
protected_roots = {"data", "models", "secrets"}
adjusted_protected_dirs = set()
no_follow = getattr(os, "O_NOFOLLOW", 0)


def owner_can_read_write_execute(st):
    if uid == 0:
        return True
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid == uid:
        return (mode & 0o700) == 0o700
    if st.st_gid in groups:
        return (mode & 0o070) == 0o070
    return (mode & 0o007) == 0o007


def mode_with_owner_access(st):
    mode = stat.S_IMODE(st.st_mode)
    if uid == 0:
        return mode
    if st.st_uid == uid:
        return mode | 0o700
    if st.st_gid in groups:
        return mode | 0o070
    raise SystemExit("internal error: protected directory requires ACL access")


def grant_acl_access(dir_fd, display_path, st):
    if not shutil.which("getfacl") or not shutil.which("setfacl"):
        raise SystemExit(
            "protected tracked directory requires per-user ACL access; install the acl package "
            f"or make checkout owner a member of its owning group: {display_path}"
        )
    fd_path = f"/proc/self/fd/{dir_fd}"
    if not os.path.exists(fd_path):
        raise SystemExit("per-user ACL recovery requires /proc/self/fd support")
    acl_snapshot = f"{traversal_state}.acl.{len(adjusted_protected_dirs)}"
    snapshot_fd = os.open(acl_snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(snapshot_fd, "wb") as fh:
        subprocess.run(["getfacl", "--omit-header", fd_path], stdout=fh, check=True, pass_fds=(dir_fd,))
    subprocess.run(["setfacl", "-m", f"u:{uid}:rwx", fd_path], check=True, pass_fds=(dir_fd,))
    with open(traversal_state, "a", encoding="utf-8") as fh:
        fh.write(f"acl\t{display_path}\t{acl_snapshot}\t{st.st_dev}\t{st.st_ino}\n")


def ensure_protected_dir_access(dir_fd, st, display_rel):
    if owner_can_read_write_execute(st) or display_rel in adjusted_protected_dirs:
        return
    if not traversal_state:
        raise SystemExit(f"protected tracked directory remains inaccessible to checkout owner: {display_rel}")
    original_mode = stat.S_IMODE(st.st_mode)
    display_path = os.path.join(repo, display_rel)
    if st.st_uid != uid and st.st_gid not in groups:
        grant_acl_access(dir_fd, display_path, st)
        adjusted_protected_dirs.add(display_rel)
        return
    with open(traversal_state, "a", encoding="utf-8") as fh:
        fh.write(f"{original_mode:o}\t{display_path}\n")
    os.fchmod(dir_fd, mode_with_owner_access(st))
    if not owner_can_read_write_execute(os.fstat(dir_fd)):
        raise SystemExit(f"failed to make protected tracked directory writable by checkout owner: {display_rel}")
    adjusted_protected_dirs.add(display_rel)


def identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink, value.st_uid, value.st_gid)


def validate_file(fd, before, rel):
    current = os.fstat(fd)
    if not stat.S_ISREG(current.st_mode) or current.st_dev != repo_st.st_dev:
        raise SystemExit(f"refusing unsafe tracked file: {rel}")
    if current.st_nlink != 1:
        raise SystemExit(f"refusing shared tracked file: {rel}")
    if identity(current) != identity(before):
        raise SystemExit(f"refusing changed tracked file: {rel}")

repo_st = os.lstat(repo)
if stat.S_ISLNK(repo_st.st_mode) or not stat.S_ISDIR(repo_st.st_mode):
    raise SystemExit(f"refusing unsafe checkout root: {repo}")

root_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | no_follow)
observed = {}
file_flags = os.O_RDONLY | no_follow | os.O_NOCTTY | os.O_CLOEXEC | os.O_NONBLOCK


def process(rels, apply):
    for rel in rels:
        parts = rel.split("/")
        if rel.startswith("/") or any(part in ("", ".", "..") for part in parts):
            raise SystemExit(f"refusing unsafe tracked path: {rel}")
        protected_subtree = parts[0] in protected_roots
        parent_fd = os.dup(root_fd)
        try:
            for index, part in enumerate(parts):
                last = index == len(parts) - 1
                display_rel = "/".join(parts[:index + 1])
                try:
                    child = os.stat(part, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    if apply and display_rel in observed:
                        raise SystemExit(f"refusing missing tracked path: {rel}")
                    break
                if apply:
                    if display_rel not in observed or identity(child) != identity(observed[display_rel]):
                        raise SystemExit(f"refusing changed tracked path: {rel}")
                else:
                    observed[display_rel] = child
                if not last and not stat.S_ISDIR(child.st_mode):
                    raise SystemExit(f"refusing non-directory tracked parent: {rel}")
                if stat.S_ISLNK(child.st_mode):
                    if (child.st_uid, child.st_gid) != (uid, gid):
                        raise SystemExit(f"refusing symlink requiring ownership repair: {rel}")
                    break  # Already-owner leaf links are untouched.
                directory = stat.S_ISDIR(child.st_mode)
                if child.st_dev != repo_st.st_dev or not (directory or stat.S_ISREG(child.st_mode)):
                    raise SystemExit(f"refusing unsafe tracked path: {rel}")
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | no_follow if directory else file_flags,
                             dir_fd=parent_fd)
                try:
                    if identity(os.fstat(fd)) != identity(child):
                        raise SystemExit(f"refusing changed tracked path: {rel}")
                    if not directory:
                        validate_file(fd, child, rel)
                    if apply:
                        if protected_subtree and not last:
                            ensure_protected_dir_access(fd, child, display_rel)
                        else:
                            os.fchown(fd, uid, gid)
                        observed[display_rel] = os.fstat(fd)
                    if not last:
                        os.close(parent_fd)
                        parent_fd = fd
                        fd = None
                finally:
                    if fd is not None:
                        os.close(fd)
        finally:
            os.close(parent_fd)


try:
    root_st = os.fstat(root_fd)
    if identity(root_st) != identity(repo_st):
        raise SystemExit(f"refusing changed checkout root: {repo}")
    with open(tracked_list, "rb") as fh:
        rels = [entry.decode("utf-8", "surrogateescape") for entry in fh.read().split(b"\0") if entry]
    # Validate every listed path before any parent chown/chmod/ACL operation.
    process(rels, False)
    process(rels, True)
finally:
    os.close(root_fd)
PY
}

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --repo)
        [ "$#" -ge 2 ] || die "--repo requires a path"
        REPO="$2"
        shift 2
        ;;
      --ref)
        [ "$#" -ge 2 ] || die "--ref requires a tag or branch"
        REF="$2"
        shift 2
        ;;
      --remote)
        [ "$#" -ge 2 ] || die "--remote requires a name"
        REMOTE="$2"
        shift 2
        ;;
      --local-changes)
        [ "$#" -ge 2 ] || die "--local-changes requires ask, retain, overwrite, or abort"
        LOCAL_CHANGES="$2"
        shift 2
        ;;
      --include-ui)
        INCLUDE_UI="true"
        shift
        ;;
      --no-include-ui)
        INCLUDE_UI="false"
        shift
        ;;
      --checkout)
        [ "$#" -ge 2 ] || die "--checkout requires auto, true, or false"
        CHECKOUT_MODE="$2"
        shift 2
        ;;
      --agent-bin)
        [ "$#" -ge 2 ] || die "--agent-bin requires a path"
        AGENT_BIN="$2"
        shift 2
        ;;
      --yes)
        YES="true"
        shift
        ;;
      --plan-only)
        PLAN_ONLY="true"
        shift
        ;;
      --no-repair)
        SKIP_REPAIR="true"
        shift
        ;;
      --skip-check)
        SKIP_CHECK="true"
        shift
        ;;
      --stash-untracked)
        STASH_UNTRACKED="true"
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "unknown option: $1"
        ;;
    esac
  done
}

validate_args() {
  LOCAL_CHANGES="$(printf '%s' "${LOCAL_CHANGES}" | tr '[:upper:]' '[:lower:]')"
  CHECKOUT_MODE="$(printf '%s' "${CHECKOUT_MODE}" | tr '[:upper:]' '[:lower:]')"
  case "${LOCAL_CHANGES}" in
    ask|retain|overwrite|abort) ;;
    *) die "--local-changes must be ask, retain, overwrite, or abort" ;;
  esac
  case "${CHECKOUT_MODE}" in
    auto|true|false) ;;
    *) die "--checkout must be auto, true, or false" ;;
  esac
  case "${INCLUDE_UI}" in
    true|false) ;;
    *) die "--include-ui state must be true or false" ;;
  esac
  case "${YES}" in
    true|false) ;;
    *) die "--yes state must be true or false" ;;
  esac
  case "${PLAN_ONLY}" in
    true|false) ;;
    *) die "--plan-only state must be true or false" ;;
  esac
  case "${SKIP_REPAIR}" in
    true|false) ;;
    *) die "--no-repair state must be true or false" ;;
  esac
  case "${SKIP_CHECK}" in
    true|false) ;;
    *) die "--skip-check state must be true or false" ;;
  esac
  case "${STASH_UNTRACKED}" in
    true|false) ;;
    *) die "--stash-untracked state must be true or false" ;;
  esac
  if [ "${STASH_UNTRACKED}" = "true" ] && [ "${LOCAL_CHANGES}" != "retain" ]; then
    die "--stash-untracked requires --local-changes=retain; preserve untracked files manually first for other policies"
  fi
  case "${AGENT_BIN}" in
    /*/agent|/agent) ;;
    *) die "--agent-bin must be an absolute path ending in /agent" ;;
  esac
  [ -n "${REMOTE}" ] || die "--remote cannot be empty"
  [ -n "${REF}" ] || die "--ref cannot be empty"
}

detect_repo() {
  local candidate
  if [ -n "${REPO}" ]; then
    candidate="${REPO}"
  elif [ -d ".git" ]; then
    candidate="$(pwd)"
  elif [ -d "${REPO_DEFAULT}/.git" ]; then
    candidate="${REPO_DEFAULT}"
  else
    die "could not detect the AAVA checkout; pass --repo /path/to/Asterisk-AI-Voice-Agent"
  fi
  candidate="$(strip_trailing_slashes "${candidate}")"
  [ -d "${candidate}" ] || die "repo path does not exist: ${candidate}"
  REPO="$(cd "${candidate}" && pwd -P)" || die "cannot enter repo path: ${candidate}"
  [ -d "${REPO}/.git" ] || die "automatic recovery requires a normal checkout with a .git directory: ${REPO}"
}

git_at() {
  local directory="$1"
  shift
  (cd -- "${directory}" && git "$@")
}

git_repo() {
  run_as_checkout_owner_home git \
    -c "safe.directory=${REPO}" \
    -c core.fsmonitor=false \
    -c core.hooksPath=/dev/null \
    --git-dir="${REPO}/.git" \
    --work-tree="${REPO}" \
    "$@"
}

git_repo_preserve_diff() {
  run_as_checkout_owner_home /usr/bin/env -u GIT_EXTERNAL_DIFF -u GIT_DIFF_OPTS git \
    -c "safe.directory=${REPO}" \
    -c core.fsmonitor=false \
    -c core.hooksPath=/dev/null \
    -c diff.external= \
    --git-dir="${REPO}/.git" \
    --work-tree="${REPO}" \
    diff --binary --no-ext-diff --no-textconv "$@"
}

capture_command() {
  local name="$1"
  shift
  {
    printf '$'
    printf ' %q' "$@"
    printf '\n'
    "$@"
  } >"${RECOVERY_DIR}/${name}.log" 2>&1 || true
}

capture_git() {
  local name="$1"
  shift
  {
    printf '$ git'
    printf ' %q' "$@"
    printf '\n'
    git_repo "$@"
  } >"${RECOVERY_DIR}/${name}.log" 2>&1 || true
}

capture_git_remotes() {
  {
    printf '$ git remote -v\n'
    git_repo remote -v | redact_remote_url
  } >"${RECOVERY_DIR}/remotes.log" 2>&1 || true
}

prepare_recovery_dir() {
  local recovery_base ts
  recovery_base="/var/tmp"
  [ -d "${recovery_base}" ] || recovery_base="/tmp"
  ts="$(date -u +%Y%m%d_%H%M%S)"
  RECOVERY_DIR="$(mktemp -d "${recovery_base}/aava-update-recovery-${ts}.XXXXXX")" \
    || die "failed to create recovery directory under ${recovery_base}"
  require_plain_recovery_dir "${RECOVERY_DIR}"
  chmod 0700 -- "${RECOVERY_DIR}" 2>/dev/null || true
  ensure_owner_context
}

capture_diagnostics() {
  log "==> Capturing diagnostics"
  {
    printf 'timestamp_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf 'repo=%s\n' "${REPO}"
    printf 'remote=%s\n' "${REMOTE}"
    printf 'ref=%s\n' "${REF}"
    printf 'include_ui=%s\n' "${INCLUDE_UI}"
    printf 'checkout_mode=%s\n' "${CHECKOUT_MODE}"
    printf 'local_changes=%s\n' "${LOCAL_CHANGES}"
    printf 'uname=%s\n' "$(uname -a)"
    printf 'euid=%s\n' "$(id -u)"
  } >"${RECOVERY_DIR}/recovery.env"

  capture_command uname uname -a
  capture_command id id
  capture_command df df -h "${REPO}"
  capture_command repo-ownership ls -ldn "${REPO}" "${REPO}/.git" "${REPO}/.agent"
  capture_git status status --short --branch
  capture_git rev-parse rev-parse HEAD
  capture_git_remotes
  capture_git stash-list stash list
  if command -v docker >/dev/null 2>&1; then
    capture_command docker-ps docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}'
  fi
}

copy_unmerged_files() {
  if [ "${UNMERGED_COPIED}" = "true" ]; then
    return 0
  fi
  local conflict_dir list_file rel src dst
  conflict_dir="${RECOVERY_DIR}/unmerged-files"
  list_file="${RECOVERY_DIR}/unmerged-tracked-files.txt"
  rm -rf -- "${conflict_dir}" "${list_file}" "${list_file}.nul"
  mkdir -p -- "${conflict_dir}"
  git_repo diff --name-only --diff-filter=U -z >"${list_file}.nul" \
    || die "failed to enumerate unmerged tracked files"
  : >"${list_file}"
  while IFS= read -r -d '' rel; do
    case "${rel}" in
      ""|/*|../*|*/../*|*/..)
        die "refusing unsafe unmerged path: ${rel}"
        ;;
    esac
    printf '%s\n' "${rel}" >>"${list_file}"
    src="${REPO}/${rel}"
    dst="${conflict_dir}/${rel}"
    if [ -e "${src}" ] || [ -L "${src}" ]; then
      mkdir -p -- "$(dirname "${dst}")"
      cp -a -- "${src}" "${dst}"
    fi
  done <"${list_file}.nul"
  UNMERGED_COPIED="true"
}

backup_sqlite_snapshot() {
  check_online_sqlite_prerequisite
  local rel="$1"
  local backup_dir="$2"
  local dest owner_tmp owner_snapshot
  dest="${backup_dir}/${rel}"
  TEMP_SQLITE_DIR="$(mktemp -d /tmp/aava-sqlite-snapshot.XXXXXXXXXX)" \
    || die "failed to create temporary SQLite snapshot directory"
  chmod 0700 -- "${TEMP_SQLITE_DIR}" || die "failed to secure temporary SQLite snapshot directory"
  chown "${TARGET_UID}:${TARGET_GID}" "${TEMP_SQLITE_DIR}" \
    || die "failed to hand temporary SQLite snapshot directory to checkout owner"
  owner_tmp="${TEMP_SQLITE_DIR}"
  owner_snapshot="${owner_tmp}/snapshot.db"

  if ! run_as_checkout_owner_home python3 - "${REPO}" "${rel}" "${owner_snapshot}" <<'PY'
import os
import sqlite3
import stat
import sys
import time
import urllib.parse

repo, rel, dest = sys.argv[1:4]
source = os.path.join(repo, rel)

try:
    st = os.lstat(source)
except FileNotFoundError:
    raise SystemExit(0)

if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
    raise SystemExit(f"refusing unsafe SQLite source: {source}")
if not callable(getattr(sqlite3.Connection, "backup", None)):
    raise SystemExit("online SQLite snapshot requires sqlite3.Connection.backup; preserve the database through the documented manual upgrade route")

tmp = dest + ".tmp"
try:
    os.unlink(tmp)
except FileNotFoundError:
    pass

uri = "file:" + urllib.parse.quote(source, safe="/") + "?mode=ro"
deadline = time.monotonic() + 30

def progress(*_):
    if time.monotonic() >= deadline:
        raise TimeoutError("SQLite snapshot deadline")

try:
    src = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        dst = sqlite3.connect(tmp)
        try:
            dst.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            with dst:
                src.backup(dst, pages=256, progress=progress, sleep=0.01)
                progress()
                dst.execute("PRAGMA journal_mode=DELETE")
                progress()
                if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("invalid SQLite snapshot")
                progress()
        finally:
            dst.close()
    finally:
        src.close()
    os.replace(tmp, dest)
except BaseException:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    raise
PY
  then
    warn "SQLite snapshot failed for ${rel}; automatic recovery cannot continue without coherent preservation. Keep the installation unchanged and use the documented manual upgrade route or get maintainer help."
    rm -rf -- "${owner_tmp}"
    TEMP_SQLITE_DIR=""
    return 1
  fi

  if [ -f "${owner_snapshot}" ]; then
    mkdir -p -- "$(dirname "${dest}")" \
      || die "failed to create SQLite backup directory for ${rel}"
    if ! python3 - "${owner_snapshot}" "${dest}" <<'PY'
import os
import shutil
import stat
import sys

source, dest = sys.argv[1:3]
flags = os.O_RDONLY
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW

fd = os.open(source, flags)
try:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise SystemExit(f"refusing unsafe SQLite snapshot: {source}")

    tmp = dest + ".tmp"
    out_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "rb", closefd=False) as src, os.fdopen(out_fd, "wb", closefd=True) as out:
            shutil.copyfileobj(src, out)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    os.replace(tmp, dest)
finally:
    os.close(fd)
PY
    then
      die "failed to preserve SQLite snapshot for ${rel}"
    fi
  fi
  rm -rf -- "${owner_tmp}"
  TEMP_SQLITE_DIR=""
}

backup_integration_state() {
  check_online_sqlite_prerequisite
  local integration_dir
  integration_dir="$(mktemp -d "$1/integration-state.XXXXXXXXXX")" || return 1
  python3 - "${REPO}" "${integration_dir}" <<'INTEGRATION_BACKUP_PY'
"""Private integration snapshots; never restore booking state automatically."""
import os
from contextlib import closing
from pathlib import Path
import shutil
import shlex
import sqlite3
import stat
import sys
import time


def backup(root, destination):
    supplied_root = Path(os.path.abspath(root))
    root = supplied_root.resolve()
    destination = Path(os.path.abspath(destination))
    if destination.is_symlink():
        raise ValueError("symlinked backup destination")
    try:
        relative_destination = destination.relative_to(supplied_root)
    except ValueError:
        try:
            relative_destination = destination.relative_to(root)
        except ValueError:
            relative_destination = None
    if relative_destination is not None:
        destination = root / relative_destination
    else:
        info = destination.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("external destination must be private and owned")
        destination = destination.resolve()

    def within(path, parent):
        return os.path.commonpath((str(path), str(parent))) == str(parent)

    if destination.is_symlink() or (relative_destination is not None and not within(destination.resolve(), root)):
        raise ValueError("unsafe backup destination")

    def private_directory(path):
        for parent in [path, *path.parents]:
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("symlinked backup directory")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.chmod(0o700)

    private_directory(destination)

    def source_path(value):
        if "$" in value:
            raise ValueError("expanded paths require a manual snapshot")
        for prefix, relative in (("/app/project/", ""), ("/app/data/", "data/")):
            if value.startswith(prefix):
                value = relative + value[len(prefix):]
                break
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        path = Path(os.path.abspath(path))
        relative = path.relative_to(root)
        for parent in [path, *path.parents]:
            if parent == root:
                break
            if parent.is_symlink():
                raise ValueError("symlinked integration state")
        if path == root or within(destination.resolve(), path):
            raise ValueError("overlapping integration state")
        return path, relative

    settings = {}
    env_file = root / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            key, separator, value = line.partition("=")
            if separator and key.strip() in {"CALENDLY_DB_PATH", "CALENDLY_TOKEN_PATH"}:
                parts = shlex.split(value, comments=True)
                if len(parts) > 1:
                    raise ValueError("ambiguous integration path")
                settings[key.strip()] = parts[0] if parts else ""

    def configured(key, default):
        return source_path(os.environ.get(key) or settings.get(key) or default)

    def copy_secret(path):
        path, relative = source_path(str(path))
        if not path.exists():
            return
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("non-file integration secret")
            target = destination / relative
            private_directory(target.parent)
            with os.fdopen(fd, "rb", closefd=False) as source:
                out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(out, "wb") as output:
                    shutil.copyfileobj(source, output)
                    output.flush()
                    os.fsync(output.fileno())
        finally:
            os.close(fd)

    def raise_walk_error(error):
        raise error

    secrets, _ = source_path("secrets")
    if secrets.exists():
        if not secrets.is_dir():
            raise ValueError("non-directory integration secrets")
        for directory, directories, files in os.walk(secrets, followlinks=False, onerror=raise_walk_error):
            for name in directories:
                source_path(str(Path(directory) / name))
            for name in files:
                copy_secret(Path(directory) / name)
    token, token_relative = configured("CALENDLY_TOKEN_PATH", "secrets/calendly-default-token.json")
    if token_relative.parts[0] != "secrets":
        copy_secret(token)

    journal, relative = configured("CALENDLY_DB_PATH", "data/operator/calendly.db")
    if journal.exists():
        if not callable(getattr(sqlite3.Connection, "backup", None)):
            raise SystemExit("online SQLite integration snapshot requires sqlite3.Connection.backup; preserve Calendly state through the documented manual upgrade route")
        if not stat.S_ISREG(journal.stat().st_mode):
            raise ValueError("non-file integration journal")
        target = destination / relative
        private_directory(target.parent)
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        deadline = time.monotonic() + 30

        def progress(*_):
            if time.monotonic() >= deadline:
                raise TimeoutError("integration snapshot deadline")

        try:
            with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True, timeout=5)) as source:
                with closing(sqlite3.connect(target)) as output:
                    output.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                    source.backup(output, pages=256, progress=progress, sleep=0.01)
                    progress()
                    output.execute("PRAGMA journal_mode=DELETE")
                    progress()
                    if output.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("invalid integration snapshot")
                    progress()
        except Exception:
            if target.exists():
                target.unlink()
            raise

    # This non-secret marker preserves the erasure obligation after disconnect
    # and must travel with the journal during update recovery.
    copy_secret(journal.with_name(journal.name + ".configured"))


if __name__ == "__main__":
    try:
        backup(sys.argv[1], sys.argv[2])
    except Exception:
        raise SystemExit("Integration backup failed; preserve the journal and credentials manually before updating.") from None
INTEGRATION_BACKUP_PY
}

capture_preupdate_artifacts() {
  log "==> Preserving local state before update"
  git_repo status --short >/dev/null || die "failed to inspect checkout changes; update not attempted"
  UNMERGED_COPIED="false"
  if has_unmerged_paths && [ "${LOCAL_CHANGES}" = "overwrite" ]; then
    copy_unmerged_files
  fi
  if ! git_repo_preserve_diff --cached >"${RECOVERY_DIR}/staged-tracked.patch"; then
    if has_unmerged_paths && [ "${LOCAL_CHANGES}" = "overwrite" ]; then
      warn "Could not create a staged binary patch because the checkout has unmerged paths; conflicted files are copied to ${RECOVERY_DIR}/unmerged-files."
      git_repo diff --no-ext-diff --no-textconv --cached >"${RECOVERY_DIR}/staged-tracked.diff" 2>"${RECOVERY_DIR}/staged-tracked.diff.err" || true
      copy_unmerged_files
    else
      die "failed to preserve staged tracked edits; update not attempted"
    fi
  fi
  if ! git_repo_preserve_diff >"${RECOVERY_DIR}/unstaged-tracked.patch"; then
    if has_unmerged_paths && [ "${LOCAL_CHANGES}" = "overwrite" ]; then
      warn "Could not create an unstaged binary patch because the checkout has unmerged paths; conflicted files are copied to ${RECOVERY_DIR}/unmerged-files."
      git_repo diff --no-ext-diff --no-textconv >"${RECOVERY_DIR}/unstaged-tracked.diff" 2>"${RECOVERY_DIR}/unstaged-tracked.diff.err" || true
      copy_unmerged_files
    else
      die "failed to preserve unstaged tracked edits; update not attempted"
    fi
  fi
  git_repo status --porcelain --untracked-files=all >"${RECOVERY_DIR}/git-status-porcelain.txt" \
    || die "failed to save checkout status; update not attempted"

  local backup_dir
  backup_dir="${RECOVERY_DIR}/pre-update-files"
  mkdir -p -- "${backup_dir}/config" "${backup_dir}/data/operator" "${backup_dir}/data"
  for rel in ".env" "config/ai-agent.yaml" "config/ai-agent.local.yaml" "config/users.json"; do
    if [ -e "${REPO}/${rel}" ] || [ -L "${REPO}/${rel}" ]; then
      mkdir -p -- "${backup_dir}/$(dirname "${rel}")"
      cp -a -- "${REPO}/${rel}" "${backup_dir}/${rel}"
    fi
  done
  if [ -d "${REPO}/config/contexts" ]; then
    rm -rf -- "${backup_dir}/config/contexts"
    cp -a -- "${REPO}/config/contexts" "${backup_dir}/config/contexts"
  fi
  for rel in "data/operator/agents.db" "data/call_history.db"; do
    backup_sqlite_snapshot "${rel}" "${backup_dir}" \
      || die "failed to create coherent SQLite snapshot for ${rel}"
  done
  backup_integration_state "${backup_dir}" || die "integration snapshot failed; preserve Calendly state and managed credentials manually before updating"
}

tracked_dirty_files() {
  git_repo status --porcelain --untracked-files=no
}

has_unmerged_paths() {
  local unmerged
  unmerged="$(git_repo diff --name-only --diff-filter=U 2>/dev/null || true)"
  [ -n "${unmerged}" ]
}

prompt_local_changes_if_needed() {
  local dirty
  dirty="$(tracked_dirty_files)"
  if [ -z "${dirty}" ]; then
    if [ "${LOCAL_CHANGES}" = "ask" ]; then
      LOCAL_CHANGES="abort"
    fi
    return 0
  fi

  log "Tracked local changes were found:"
  printf '%s\n' "${dirty}" | sed -n '1,25p'
  if [ "$(printf '%s\n' "${dirty}" | wc -l | tr -d ' ')" -gt 25 ]; then
    log "... additional paths omitted; current status is in ${RECOVERY_DIR}/status.log"
  fi
  if has_unmerged_paths; then
    warn "Unmerged paths are present from a previous failed update or manual merge."
    case "${LOCAL_CHANGES}" in
      retain)
        die "cannot retain unmerged paths with stash; resolve them manually or re-run with --local-changes=overwrite"
        ;;
      ask)
        warn "Retain is disabled for this checkout; choose overwrite to reset conflicted tracked files, or abort."
        ;;
    esac
  fi

  case "${LOCAL_CHANGES}" in
    retain)
      warn "Retain mode will stash and reapply tracked source edits; conflicts may require manual resolution."
      return 0
      ;;
    overwrite)
      warn "Overwrite mode will discard tracked source-code edits after preserving patches in ${RECOVERY_DIR}."
      return 0
      ;;
    abort)
      die "tracked local changes are present and --local-changes=abort was selected"
      ;;
    ask) ;;
  esac

  [ -r /dev/tty ] || die "tracked local changes are present; re-run with --local-changes=retain, overwrite, or abort"
  while true; do
    {
      printf '\nChoose how to handle tracked local changes:\n'
      if has_unmerged_paths; then
        printf '  r) retain    unavailable while unmerged paths are present\n'
      else
        printf '  r) retain    stash and reapply after update (may conflict)\n'
      fi
      printf '  o) overwrite discard tracked source-code edits after preserving patches\n'
      printf '  a) abort     stop before changing the checkout\n'
      printf 'Selection [a]: '
    } >/dev/tty
    local answer
    IFS= read -r answer </dev/tty || answer=""
    answer="$(printf '%s' "${answer}" | tr '[:upper:]' '[:lower:]')"
    case "${answer}" in
      r|retain)
        if has_unmerged_paths; then
          printf 'Retain is unavailable while unmerged paths are present.\n' >/dev/tty
          continue
        fi
        LOCAL_CHANGES="retain"
        return 0
        ;;
      o|overwrite)
        if [ "${STASH_UNTRACKED}" = "true" ]; then
          printf 'Overwrite is unavailable with --stash-untracked; re-run without --stash-untracked or choose retain/abort.\n' >/dev/tty
          continue
        fi
        LOCAL_CHANGES="overwrite"
        warn "Tracked source-code edits will be discarded by the updater; recovery patches are in ${RECOVERY_DIR}."
        return 0
        ;;
      ""|a|abort)
        die "update aborted by operator before changing the checkout"
        ;;
      *)
        printf 'Unrecognized selection: %s\n' "${answer}" >/dev/tty
        ;;
    esac
  done
}

resolve_latest_release() {
  local latest=""
  if command -v curl >/dev/null 2>&1; then
    latest="$(curl -fsSL --connect-timeout 20 --max-time 300 --retry 3 https://api.github.com/repos/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/latest \
      | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
  elif command -v wget >/dev/null 2>&1; then
    latest="$(wget -q --timeout=60 --tries=3 -O- https://api.github.com/repos/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/latest \
      | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
  else
    die "curl or wget is required to resolve --ref latest"
  fi
  [ -n "${latest}" ] || die "failed to resolve latest published release"
  printf '%s\n' "${latest}"
}

download_url() {
  local url="$1"
  local dest="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --connect-timeout 20 --max-time 300 --retry 3 -o "${dest}" "${url}"
  elif command -v wget >/dev/null 2>&1; then
    wget -q --timeout=60 --tries=3 -O "${dest}" "${url}"
  else
    die "curl or wget is required to download release assets"
  fi
}

sha256_file() {
  local path="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "${path}" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "${path}" | awk '{print $1}'
  else
    die "sha256sum or shasum is required to verify release assets"
  fi
}

release_binary_name() {
  local os arch platform
  os="$(uname -s | tr '[:upper:]' '[:lower:]')"
  arch="$(uname -m)"
  case "${os}" in
    linux) platform="linux" ;;
    *) die "release CLI recovery supports Linux hosts only, got OS: ${os}" ;;
  esac
  case "${arch}" in
    x86_64|amd64) arch="amd64" ;;
    aarch64|arm64) arch="arm64" ;;
    *) die "unsupported architecture for release CLI recovery: ${arch}" ;;
  esac
  printf 'agent-%s-%s\n' "${platform}" "${arch}"
}

install_release_cli() {
  local version="$1"
  local install_dir
  local binary_name base_url binary_path sums_path expected actual
  install_dir="$(dirname "${AGENT_BIN}")"
  binary_name="$(release_binary_name)"
  base_url="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/download/${version}"
  TEMP_CLI_DIR="$(mktemp -d /tmp/aava-cli-install.XXXXXXXXXX)" || die "failed to create private CLI install directory"
  chmod 0700 "${TEMP_CLI_DIR}" || die "failed to secure private CLI install directory"
  binary_path="${TEMP_CLI_DIR}/${binary_name}"
  sums_path="${TEMP_CLI_DIR}/SHA256SUMS"

  log "==> Installing agent CLI ${version} to ${AGENT_BIN}"
  download_url "${base_url}/${binary_name}" "${binary_path}" \
    || die "failed to download release CLI asset ${binary_name}"
  download_url "${base_url}/SHA256SUMS" "${sums_path}" \
    || die "failed to download release CLI checksums"
  expected="$(awk -v name="${binary_name}" '$2 == name || $2 == "*" name { print $1; exit }' "${sums_path}")"
  [ -n "${expected}" ] || die "checksum for ${binary_name} not found in SHA256SUMS"
  actual="$(sha256_file "${binary_path}")"
  [ "${expected}" = "${actual}" ] || die "checksum mismatch for ${binary_name}"

  mkdir -p -- "${install_dir}" || die "failed to create CLI install directory for ${AGENT_BIN}"
  install -m 0755 "${binary_path}" "${AGENT_BIN}" \
    || die "failed to install release CLI to ${AGENT_BIN}"
  rm -rf -- "${TEMP_CLI_DIR}"
  TEMP_CLI_DIR=""
}

pin_branch_cli_output() {
  local source="$1"
  local dest="$2"
  python3 - "${source}" "${dest}" <<'PY'
import os
import shutil
import stat
import subprocess
import sys

source = sys.argv[1]
dest = sys.argv[2]
tmp = dest + ".tmp"
no_follow = getattr(os, "O_NOFOLLOW", 0)

st = os.lstat(source)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
    raise SystemExit(f"refusing unsafe CLI build output: {source}")

src_fd = os.open(source, os.O_RDONLY | no_follow)
try:
    src_st = os.fstat(src_fd)
    if not stat.S_ISREG(src_st.st_mode) or (src_st.st_dev, src_st.st_ino) != (st.st_dev, st.st_ino):
        raise SystemExit(f"refusing changed CLI build output: {source}")
    dst_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        while True:
            chunk = os.read(src_fd, 1024 * 1024)
            if not chunk:
                break
            os.write(dst_fd, chunk)
        os.fsync(dst_fd)
    finally:
        os.close(dst_fd)
    os.replace(tmp, dest)
except Exception:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    raise
finally:
    os.close(src_fd)
PY
}

append_git_config_value() {
  local config_file="$1"
  local key="$2"
  python3 - "${config_file}" "${key}" 3<&0 <<'PY'
import os
import re
import sys

config_file = sys.argv[1]
key = sys.argv[2]
with os.fdopen(3, "r", encoding="utf-8") as value_fh:
    value = value_fh.read()


def quote_config_text(text):
    if "\0" in text or "\n" in text or "\r" in text:
        raise SystemExit("refusing multi-line Git config value")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t") + '"'


parts = key.split(".")
if len(parts) < 2:
    raise SystemExit(f"refusing invalid Git config key: {key}")

section = parts[0]
name = parts[-1]
subsection = ".".join(parts[1:-1]) if len(parts) > 2 else None
if not re.fullmatch(r"[A-Za-z0-9-]+", section) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", name):
    raise SystemExit(f"refusing invalid Git config key: {key}")

with open(config_file, "a", encoding="utf-8") as fh:
    if subsection:
        fh.write(f"[{section} {quote_config_text(subsection)}]\n")
    else:
        fh.write(f"[{section}]\n")
    fh.write(f"\t{name} = {quote_config_text(value)}\n")
PY
}

is_clone_transport_git_config_key() {
  local key_lc="$1"
  case "${key_lc}" in
    http.extraheader|http.proxy|http.sslcainfo|http.sslcapath|http.sslcert|http.sslkey|http.sslverify)
      return 0
      ;;
    http.*.extraheader|http.*.proxy|http.*.sslcainfo|http.*.sslcapath|http.*.sslcert|http.*.sslkey|http.*.sslverify)
      return 0
      ;;
    credential.helper|credential.*)
      return 0
      ;;
  esac
  return 1
}

append_repo_local_auth_git_config() {
  local config_file="$1"
  local key key_lc value

  while IFS= read -r key; do
    [ -n "${key}" ] || continue
    key_lc="$(printf '%s' "${key}" | tr '[:upper:]' '[:lower:]')"
    if ! is_clone_transport_git_config_key "${key_lc}"; then
      continue
    fi
    while IFS= read -r value; do
      printf '%s' "${value}" | append_git_config_value "${config_file}" "${key}" \
        || die "failed to copy checkout-local Git auth config"
    done < <(git_repo config --get-all "${key}" 2>/dev/null || true)
  done < <(git_repo config --name-only --get-regexp '^(http\.|credential\.)' 2>/dev/null || true)
}

canonicalize_standalone_remote_url() {
  local remote_url="$1"
  python3 - "${REPO}" "${remote_url}" <<'PY'
import os
import re
import sys

repo, remote_url = sys.argv[1:3]

if (
    os.path.isabs(remote_url)
    or "://" in remote_url
    or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", remote_url)
    or re.match(r"^[^/@:]+@[^/]+:", remote_url)
):
    print(remote_url)
else:
    print(os.path.abspath(os.path.join(repo, remote_url)))
PY
}

install_branch_cli() {
  local ref="$1"
  need_cmd docker
  need_cmd tar
  local remote_url tmp_src clone_err clone_url escaped_remote_url owner_gitconfig xdg_gitconfig escaped_include
  local owner_clone verified_clone build_repo build_out expected_oid actual_oid source_tar
  remote_url="$(git_repo ls-remote --get-url "${REMOTE}" 2>/dev/null || true)"
  if [ -z "${remote_url}" ]; then
    remote_url="$(git_repo config --get "remote.${REMOTE}.url" 2>/dev/null || true)"
  fi
  [ -n "${remote_url}" ] || die "failed to resolve remote ${REMOTE} for CLI source"
  remote_url="$(canonicalize_standalone_remote_url "${remote_url}")" \
    || die "failed to canonicalize remote ${REMOTE} for CLI source"

  tmp_src="$(mktemp -d /tmp/aava-cli-src.XXXXXXXXXX)" || die "failed to create temporary CLI source directory"
  TEMP_BRANCH_CLI_DIR="${tmp_src}"
  : >"${tmp_src}/gitconfig" || die "failed to create temporary Git URL rewrite config"
  if [ -n "${TARGET_HOME}" ] && [ -d "${TARGET_HOME}" ]; then
    owner_gitconfig="${TARGET_HOME}/.gitconfig"
    xdg_gitconfig="${TARGET_HOME}/.config/git/config"
    for owner_gitconfig in "${owner_gitconfig}" "${xdg_gitconfig}"; do
      if [ -f "${owner_gitconfig}" ]; then
        escaped_include="${owner_gitconfig//\\/\\\\}"
        escaped_include="${escaped_include//\"/\\\"}"
        printf '[include]\n\tpath = "%s"\n' "${escaped_include}" >>"${tmp_src}/gitconfig" \
          || die "failed to include checkout-owner Git config"
      fi
    done
  fi
  escaped_remote_url="${remote_url//\\/\\\\}"
  escaped_remote_url="${escaped_remote_url//\"/\\\"}"
  printf '[url "%s"]\n\tinsteadOf = aava-recovery-origin:\n' "${escaped_remote_url}" >>"${tmp_src}/gitconfig" \
    || die "failed to write temporary Git URL rewrite config"
  append_repo_local_auth_git_config "${tmp_src}/gitconfig"
  chmod 0400 "${tmp_src}/gitconfig" \
    || die "failed to secure temporary Git URL rewrite config"
  chown "${TARGET_UID}:${TARGET_GID}" "${tmp_src}/gitconfig" \
    || die "failed to hand temporary Git URL rewrite config to checkout owner"
  chmod 0711 "${tmp_src}" || die "failed to make temporary CLI source directory traversable"
  owner_clone="${tmp_src}/owner-clone"
  verified_clone="${tmp_src}/verified-clone"
  build_repo="${tmp_src}/repo"
  build_out="${tmp_src}/out"
  mkdir -m 0700 -- "${owner_clone}" "${build_repo}" "${build_out}" \
    || die "failed to create private CLI build directories"
  chown "${TARGET_UID}:${TARGET_GID}" "${owner_clone}" \
    || die "failed to hand temporary CLI clone directory to checkout owner"
  clone_err="${tmp_src}/git-clone.err"
  : >"${clone_err}" || die "failed to create temporary Git clone diagnostics"
  chmod 0600 "${clone_err}" || die "failed to secure temporary Git clone diagnostics"
  clone_url="aava-recovery-origin:"
  log "==> Building agent CLI from ${REMOTE}/${ref}"
  expected_oid="$(
    run_as_checkout_owner_home /usr/bin/env "GIT_CONFIG_GLOBAL=${tmp_src}/gitconfig" \
      git ls-remote -- "${clone_url}" "refs/heads/${ref}" "refs/tags/${ref}" "refs/tags/${ref}^{}" \
      | awk -v ref="${ref}" '
          $2 == "refs/heads/" ref { head = $1 }
          $2 == "refs/tags/" ref "^{}" { peeled = $1 }
          $2 == "refs/tags/" ref { tag = $1 }
          END {
            if (head) print head
            else if (peeled) print peeled
            else if (tag) print tag
            else exit 1
          }'
  )" || die "failed to resolve selected CLI ref ${ref} from $(printf '%s\n' "${remote_url}" | redact_remote_url)"
  [ -n "${expected_oid}" ] || die "selected CLI ref ${ref} resolved to an empty object id"
  if ! run_as_checkout_owner_home /usr/bin/env "GIT_CONFIG_GLOBAL=${tmp_src}/gitconfig" \
    git clone --quiet --no-local --no-hardlinks --depth 1 --single-branch --branch "${ref}" -- "${clone_url}" "${owner_clone}" \
    2>"${clone_err}"; then
    if [ -s "${clone_err}" ]; then
      redact_remote_url <"${clone_err}" >&2 || true
    fi
    die "failed to fetch selected CLI source ${ref} from $(printf '%s\n' "${remote_url}" | redact_remote_url)"
  fi
  (umask 077 && git clone --quiet --no-local --no-hardlinks -- "${owner_clone}" "${verified_clone}") \
    || die "failed to copy fetched CLI source into root-controlled storage"
  chmod -R u+rwX,go-rwx "${verified_clone}" \
    || die "failed to secure verified CLI source storage"
  actual_oid="$(git_at "${verified_clone}" rev-parse --verify HEAD^{commit})" \
    || die "failed to inspect fetched CLI source commit"
  [ "${actual_oid}" = "${expected_oid}" ] \
    || die "fetched CLI source ${actual_oid} does not match expected ${expected_oid} for ${ref}"
  git_at "${verified_clone}" fsck --no-progress \
    || die "fetched CLI source failed Git object validation"
  source_tar="${tmp_src}/source.tar"
  git_at "${verified_clone}" archive --format=tar --output="${source_tar}" "${expected_oid}^{commit}" \
    || die "failed to archive validated CLI source"
  tar -C "${build_repo}" -xf "${source_tar}" \
    || die "failed to unpack validated CLI source into root-owned build directory"
  chmod -R u+rwX,go-rwx "${build_repo}" "${build_out}" \
    || die "failed to secure root-owned CLI build directories"
  if [ -f "${build_repo}/scripts/build_prepare8_identity.py" ] \
    && [ -f "${build_repo}/updater/Dockerfile" ] \
    && awk '$0 == "FROM scratch AS cli-artifact" { found=1 } END { exit !found }' "${build_repo}/updater/Dockerfile"; then
    local source_version build_platform
    source_version="$(python3 "${build_repo}/scripts/build_prepare8_identity.py" --root "${build_repo}" --print-source-release)" \
      || die "failed to read selected CLI source version"
    build_platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')" \
      || die "failed to inspect the Docker host platform for the CLI build"
    case "${build_platform}" in
      linux/amd64|linux/arm64) ;;
      *) die "unsupported Docker host platform for CLI recovery: ${build_platform}" ;;
    esac
    bash "${build_repo}/cli/internal/buildpolicy/compose-build.sh" --docker-build --platform "${build_platform}" \
      --target cli-artifact --output "type=local,dest=${build_out}" \
      --build-arg "AAVA_CLI_VERSION=${source_version}" \
      --build-arg "AAVA_SOURCE_SHA=${expected_oid}" \
      -f "${build_repo}/updater/Dockerfile" "${build_repo}" \
      || die "failed to export CLI; verify Docker 23+ and the selected BuildKit builder's local output support"
  else
    docker run --rm \
      -v "${build_repo}/cli:/src:ro,Z" \
      -v "${build_out}:/out:Z" \
      -w /src \
      -e HOME=/tmp \
      -e GOCACHE=/tmp/go-build \
      -e GOMODCACHE=/tmp/go-mod \
      -e "AAVA_CLI_VERSION=${ref}" \
      golang:1.26-bookworm \
      bash -c 'go mod download && CGO_ENABLED=0 go build -buildvcs=false -ldflags "-X main.version=$AAVA_CLI_VERSION" -o /out/agent ./cmd/agent' \
      || die "failed to build CLI from selected ref"
  fi
  pin_branch_cli_output "${build_out}/agent" "${tmp_src}/agent.pinned" \
    || die "failed to pin selected-ref CLI build output"
  mkdir -p -- "$(dirname "${AGENT_BIN}")" \
    || die "failed to create CLI install directory for ${AGENT_BIN}"
  install -m 0755 "${tmp_src}/agent.pinned" "${AGENT_BIN}" \
    || die "failed to install selected-ref CLI to ${AGENT_BIN}"
  rm -rf -- "${tmp_src}"
  TEMP_BRANCH_CLI_DIR=""
}

install_target_cli() {
  if [ "${REF}" = "latest" ]; then
    REF="$(resolve_latest_release)"
  fi
  if is_release_ref "${REF}"; then
    REF="$(normalize_release_ref "${REF}")"
    install_release_cli "${REF}"
  else
    install_branch_cli "${REF}"
  fi
  run_as_checkout_owner_home "${AGENT_BIN}" version >"${RECOVERY_DIR}/agent-version.log" 2>&1 \
    || die "installed agent CLI is not runnable: ${AGENT_BIN}"
}

checkout_value() {
  case "${CHECKOUT_MODE}" in
    true|false)
      printf '%s\n' "${CHECKOUT_MODE}"
      ;;
    auto)
      if is_release_ref "${REF}"; then
        printf 'false\n'
      else
        printf 'true\n'
      fi
      ;;
  esac
}

repair_git_metadata_ownership() {
  if [ "${SKIP_REPAIR}" = "true" ]; then
    log "==> Skipping ownership repair"
    return 0
  fi

  log "==> Repairing bounded Git metadata ownership"
  TARGET_UID="$(stat -c '%u' "${REPO}")" || die "failed to read checkout owner UID"
  TARGET_GID="$(stat -c '%g' "${REPO}")" || die "failed to read checkout owner GID"

  if [ -L "${REPO}/.git" ] || [ ! -d "${REPO}/.git" ]; then
    die "refusing automatic repair for linked, symlinked, or missing .git metadata"
  fi

  local expected_git_dir
  expected_git_dir="$(resolve_existing_path "${REPO}/.git")" || die "failed to resolve .git directory"

  safe_chown_tree "${expected_git_dir}" \
    || die "failed to repair .git ownership; earlier recovery operations may already be complete"
  log "==> Git metadata ownership repair completed"
}

repair_tracked_paths_ownership() {
  if [ "${SKIP_REPAIR}" = "true" ]; then
    return 0
  fi

  log "==> Repairing bounded tracked checkout ownership"
  local tracked_list
  tracked_list="$(mktemp)" || die "failed to create tracked ownership scan"
  git_repo ls-files -z >"${tracked_list}" || {
    rm -f -- "${tracked_list}"
    die "failed to enumerate tracked checkout paths"
  }
  safe_chown_tracked_paths "${tracked_list}" || {
    rm -f -- "${tracked_list}"
    die "failed to repair tracked checkout ownership; earlier Git metadata repair may already be complete"
  }
  rm -f -- "${tracked_list}"
}

repair_agent_state_ownership() {
  if [ "${SKIP_REPAIR}" = "true" ]; then
    return 0
  fi

  log "==> Repairing bounded updater state ownership"
  if [ -L "${REPO}/.agent" ]; then
    die "refusing symlinked .agent state"
  fi
  if [ -e "${REPO}/.agent" ]; then
    [ -d "${REPO}/.agent" ] || die "refusing non-directory .agent state"
    safe_chown_tree "${REPO}/.agent" \
      || die "failed to repair .agent ownership; earlier Git and tracked ownership repair may already be complete"
  fi
}

secure_recovery_artifacts() {
  python3 - "${RECOVERY_DIR}" "${TARGET_UID}" "${TARGET_GID}" <<'PY'
import os
import stat
import sys

root = sys.argv[1]
uid = int(sys.argv[2])
gid = int(sys.argv[3])

root_st = os.lstat(root)
if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
    raise SystemExit(f"refusing unsafe recovery artifact root: {root}")

for dirpath, dirnames, filenames, dirfd in os.fwalk(root, topdown=True, follow_symlinks=False):
    os.fchown(dirfd, uid, gid)
    os.fchmod(dirfd, 0o700)

    keep = []
    for name in list(dirnames):
        try:
            child = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if dirpath == root and name == "pre-update-files":
            backup_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dirfd)
            try:
                os.fchmod(backup_fd, 0o700)
            finally:
                os.close(backup_fd)
            continue
        os.chown(name, uid, gid, dir_fd=dirfd, follow_symlinks=False)
        if stat.S_ISDIR(child.st_mode):
            keep.append(name)
    dirnames[:] = keep

    for name in filenames:
        try:
            child = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        os.chown(name, uid, gid, dir_fd=dirfd, follow_symlinks=False)
        if not stat.S_ISREG(child.st_mode):
            continue
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0), dir_fd=dirfd)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
PY
}

restore_traversal_modes() {
  python3 - "${TRAVERSAL_STATE}" <<'PY'
import os
import subprocess
import sys
import stat

state_path = sys.argv[1]
failed = False

with open(state_path, "r", encoding="utf-8") as fh:
    for line in fh:
        line = line.rstrip("\n")
        if not line:
            continue
        fields = line.split("\t")
        try:
            if fields[0] == "acl":
                _, path, acl_snapshot, dev_text, ino_text = fields
                expected = (int(dev_text), int(ino_text))
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != expected:
                        raise RuntimeError("protected directory changed before ACL restore")
                    fd_path = f"/proc/self/fd/{fd}"
                    subprocess.run(["setfacl", "--set-file", acl_snapshot, fd_path], check=True, pass_fds=(fd,))
                finally:
                    os.close(fd)
                os.unlink(acl_snapshot)
                continue
            mode_text, path = fields
            mode = int(mode_text, 8)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fchmod(fd, mode)
            finally:
                os.close(fd)
        except Exception as exc:
            print(f"WARN: failed to restore traversal permissions from {line!r}: {exc}", file=sys.stderr)
            failed = True

if failed:
    raise SystemExit(1)
PY
}

make_dir_traversable_for_owner() {
  local path="$1"
  python3 - "${path}" "${TARGET_UID}" "${TARGET_GROUPS}" "${TRAVERSAL_STATE}" <<'PY'
import os
import shutil
import stat
import subprocess
import sys

path = sys.argv[1]
uid = int(sys.argv[2])
groups = {int(group) for group in sys.argv[3].split(",") if group}
traversal_state = sys.argv[4]

st = os.lstat(path)
if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
    raise SystemExit(f"refusing unsafe traversal directory: {path}")

mode = stat.S_IMODE(st.st_mode)
if st.st_uid == uid:
    new_mode = mode | 0o100
elif st.st_gid in groups:
    new_mode = mode | 0o010
else:
    if not shutil.which("getfacl") or not shutil.which("setfacl"):
        raise SystemExit(
            "foreign-owned checkout ancestor requires per-user ACL access; install the acl package "
            "or move the checkout under a directory traversable by the checkout owner"
        )
    if not os.path.isdir("/proc/self/fd"):
        raise SystemExit("per-user traversal ACL recovery requires /proc/self/fd support")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        fd_st = os.fstat(fd)
        if not stat.S_ISDIR(fd_st.st_mode) or (fd_st.st_dev, fd_st.st_ino) != (st.st_dev, st.st_ino):
            raise SystemExit(f"refusing changed traversal directory: {path}")
        fd_path = f"/proc/self/fd/{fd}"
        acl_snapshot = f"{traversal_state}.acl.{fd_st.st_dev}.{fd_st.st_ino}"
        with open(acl_snapshot, "w", encoding="utf-8") as fh:
            subprocess.run(["getfacl", "--omit-header", fd_path], stdout=fh, check=True, pass_fds=(fd,))
        subprocess.run(["setfacl", "-m", f"u:{uid}:x", fd_path], check=True, pass_fds=(fd,))
        with open(traversal_state, "a", encoding="utf-8") as fh:
            fh.write(f"acl\t{path}\t{acl_snapshot}\t{fd_st.st_dev}\t{fd_st.st_ino}\n")
    finally:
        os.close(fd)
    raise SystemExit(0)

if new_mode == mode:
    raise SystemExit(0)

fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
try:
    fd_st = os.fstat(fd)
    if not stat.S_ISDIR(fd_st.st_mode) or (fd_st.st_dev, fd_st.st_ino) != (st.st_dev, st.st_ino):
        raise SystemExit(f"refusing changed traversal directory: {path}")
    with open(traversal_state, "a", encoding="utf-8") as fh:
        fh.write(f"{mode:o}\t{path}\n")
    os.fchmod(fd, new_mode)
finally:
    os.close(fd)
PY
}

prepare_updater_state_tree() {
  python3 - "${REPO}" "${TARGET_UID}" "${TARGET_GID}" <<'PY'
import os
import stat
import sys
import json
import subprocess
import re
import time
import grp

repo = sys.argv[1]
uid = int(sys.argv[2])
gid = int(sys.argv[3])
no_follow = getattr(os, "O_NOFOLLOW", 0)


def open_verified_dir(name, parent_fd, display_path):
    st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode):
        raise SystemExit(f"refusing symlinked recovery state: {display_path}")
    if not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"refusing non-directory recovery state: {display_path}")
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | no_follow, dir_fd=parent_fd)
    try:
        fd_st = os.fstat(fd)
        if (fd_st.st_dev, fd_st.st_ino) != (st.st_dev, st.st_ino):
            raise SystemExit(f"refusing changed recovery state: {display_path}")
        return fd
    except Exception:
        os.close(fd)
        raise


def admin_writer_group(repo, checkout_gid):
    """Observe the normal legacy Admin writer; never guess a host group."""
    if checkout_gid <= 0:
        return None
    deadline = time.monotonic() + 5
    stage = "inspect"

    def refuse(code):
        print("Web writer qualification: " + code, file=sys.stderr)
        return None

    def query(args, limit):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError
        result = subprocess.run(
            ['docker', *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            timeout=min(1.5, remaining),
        )
        if result.returncode or len(result.stdout.encode()) > limit:
            raise ValueError
        return json.loads(result.stdout)

    def inspect():
        rows = query(['inspect', '--type', 'container', 'admin_ui'], 1024 * 1024)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError
        row = rows[0]
        state, config = row.get('State'), row.get('Config')
        if not isinstance(state, dict) or not isinstance(config, dict):
            raise ValueError
        labels, mounts = config.get('Labels'), row.get('Mounts')
        if (not isinstance(labels, dict) or not isinstance(mounts, list)
                or any(not isinstance(mount, dict) for mount in mounts)):
            raise ValueError
        if (not isinstance(row.get('Id'), str)
                or re.fullmatch('[a-f0-9]{64}', row['Id']) is None
                or state.get('Running') is not True
                or any(state.get(key) is not False for key in ('Paused', 'Restarting', 'Dead'))
                or type(state.get('Pid')) is not int or state['Pid'] <= 0
                or labels.get('com.docker.compose.service') != 'admin_ui'
                or labels.get('com.docker.compose.project.working_dir') != repo):
            raise ValueError
        bound = [mount for mount in mounts if mount.get('Destination') == '/app/project']
        if (len(bound) != 1 or bound[0].get('Type') != 'bind'
                or bound[0].get('Source') != repo or bound[0].get('RW') is not True
                or any(str(mount.get('Destination', '')).startswith('/app/project/') for mount in mounts)):
            raise ValueError
        return (row['Id'], row.get('Image'), state['Pid'], state.get('StartedAt'),
                row.get('RestartCount'), sorted(json.dumps(mount, sort_keys=True) for mount in mounts), labels)

    source = """import json
text = open('/proc/1/status').read(16385)
if len(text) > 16384:
    raise ValueError('process identity exceeds limit')
rows = dict(line.split(':', 1) for line in text.splitlines() if ':' in line)
value = {key: [int(v) for v in rows[name].split()]
         for key, name in [('uid', 'Uid'), ('gid', 'Gid'), ('groups', 'Groups')]}
value.update({name: open('/proc/1/' + name).read(4097).strip()
              for name in ('uid_map', 'gid_map')})
print(json.dumps(value))
"""
    try:
        before = inspect()
        stage = "process"
        while time.monotonic() < deadline:
            # Bind exec to the inspected full ID, never a name that can be reused.
            value = query(['exec', '--user', '0:0', before[0], 'python3', '-c', source], 32768)
            if not isinstance(value, dict):
                return refuse("process_shape")
            # Compose can return while the normal entrypoint still runs as root.
            # Give that bounded startup a chance to reach its actual serving UID.
            if value.get('uid') == [0] * 4:
                time.sleep(min(.2, max(0, deadline - time.monotonic())))
                continue
            if (value.get('uid') != [1000] * 4
                    or not isinstance(value.get('gid'), list) or len(value['gid']) != 4
                    or any(type(group) is not int or group != value['gid'][0] for group in value['gid'])
                    or not isinstance(value.get('groups'), list)
                    or any(type(group) is not int for group in value['groups'])
                    or any(str(value.get(key, '')).split() != ['0', '0', '4294967295']
                           for key in ('uid_map', 'gid_map'))
                    or checkout_gid not in value['groups'] + value['gid']):
                return refuse("process_identity")
            stage = "reinspect"
            after = inspect()
            if after == before:
                return checkout_gid
            names = ('id', 'image', 'pid', 'started_at', 'restart_count', 'mounts', 'labels')
            changed = '_'.join(name for name, old, new in zip(names, before, after) if old != new)
            print('Web writer qualification: container_changed_' + changed, file=sys.stderr)
            return None
        return refuse("startup_deadline")
    except OSError as error:
        return refuse(stage + "_oserror_" + str(error.errno))
    except (ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        return refuse(stage + "_" + type(error).__name__)


repo_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | no_follow)
try:
    root_info=os.fstat(repo_fd)
    if root_info.st_uid!=uid:raise SystemExit('checkout owner changed; Web access was not prepared')
    shared_gid=admin_writer_group(repo,root_info.st_gid) if uid==0 else None
    if (os.fstat(repo_fd).st_uid,os.fstat(repo_fd).st_gid)!=(root_info.st_uid,root_info.st_gid):
        raise SystemExit('checkout ownership changed; Web access was not prepared')
    state_gid=shared_gid if shared_gid is not None else gid
    try:
        os.mkdir(".agent", 0o750, dir_fd=repo_fd)
    except FileExistsError:
        pass
    agent_fd = open_verified_dir(".agent", repo_fd, os.path.join(repo, ".agent"))
    try:
        os.fchown(agent_fd, uid, state_gid)
        os.fchmod(agent_fd, 0o750)
        for child in ("updates", "update-backups"):
            display_path = os.path.join(repo, ".agent", child)
            try:
                os.mkdir(child, 0o750, dir_fd=agent_fd)
            except FileExistsError:
                pass
            child_fd = open_verified_dir(child, agent_fd, display_path)
            try:
                os.fchown(child_fd, uid, state_gid if child=='updates' else gid)
                os.fchmod(child_fd, 0o3770 if child=='updates' and shared_gid is not None else 0o750)
                if child=='updates':
                    try:os.mkdir('jobs',0o750,dir_fd=child_fd)
                    except FileExistsError:pass
                    jobs_fd=open_verified_dir('jobs',child_fd,os.path.join(display_path,'jobs'))
                    try:
                        os.fchown(jobs_fd,1000 if shared_gid is not None else uid,state_gid)
                        os.fchmod(jobs_fd,0o3770 if shared_gid is not None else 0o750)
                    finally:os.close(jobs_fd)
            finally:
                os.close(child_fd)
    finally:
        os.close(agent_fd)
    if shared_gid is not None:
        try:
            group_name = json.dumps(grp.getgrgid(shared_gid).gr_name, ensure_ascii=True)
        except KeyError:
            group_name = '(unresolved name)'
        print('Web updater handoff prepared for the bound Admin writer: checkout group '
              + group_name + ' (GID ' + str(shared_gid) + '), sticky shared update directories.')
    elif uid==0:
        print('WARNING: Web updater handoff NOT PREPARED: no bound normal Admin writer shares the checkout group. No shared permissions were granted. Start the normal Admin UI and rerun this target-versioned recovery script with --plan-only, or resolve the checkout group mismatch first.',file=sys.stderr)
finally:
    os.close(repo_fd)
PY
}

cleanup() {
  local status=$?
  local restore_failed="false"
  if [ -n "${TRAVERSAL_STATE}" ] && [ -f "${TRAVERSAL_STATE}" ]; then
    if ! restore_traversal_modes; then
      warn "failed to restore one or more traversal permissions; state file retained at ${TRAVERSAL_STATE}"
      restore_failed="true"
    fi
    if [ "${restore_failed}" = "false" ]; then
      rm -f -- "${TRAVERSAL_STATE}" 2>/dev/null || true
    elif [ "${status}" -eq 0 ]; then
      status=2
    fi
  fi
  if [ -n "${TEMP_HOME}" ]; then
    rm -rf -- "${TEMP_HOME}" 2>/dev/null || true
  fi
  if [ -n "${TEMP_CLI_DIR}" ]; then
    rm -rf -- "${TEMP_CLI_DIR}" 2>/dev/null || true
  fi
  if [ -n "${TEMP_BRANCH_CLI_DIR}" ]; then
    rm -rf -- "${TEMP_BRANCH_CLI_DIR}" 2>/dev/null || true
  fi
  if [ -n "${TEMP_SQLITE_DIR}" ]; then
    rm -rf -- "${TEMP_SQLITE_DIR}" 2>/dev/null || true
  fi
  if [ -n "${RECOVERY_DIR}" ] && [ -d "${RECOVERY_DIR}" ] && [ ! -L "${RECOVERY_DIR}" ] \
    && [ -n "${TARGET_UID}" ] && [ -n "${TARGET_GID}" ]; then
    secure_recovery_artifacts 2>/dev/null || true
  fi
  exit "${status}"
}

signal_exit() {
  exit "$1"
}

prepare_updater_state_dirs() {
  prepare_updater_state_tree \
    || die "failed to hand updater runtime metadata to checkout owner"
}

prepare_owner_execution() {
  ensure_owner_context
  if [ "${TARGET_UID}" = "0" ]; then
    return 0
  fi

  TEMP_HOME="$(mktemp -d /tmp/aava-update-home.XXXXXXXXXX)" || die "failed to create temporary HOME"
  chmod 0700 -- "${TEMP_HOME}"
  chown "${TARGET_UID}:${TARGET_GID}" "${TEMP_HOME}"

  TRAVERSAL_STATE="$(mktemp)" || die "failed to create traversal restore state"
  local parent
  parent="$(dirname "${REPO}")"
  while [ "${parent}" != "/" ]; do
    if ! "${SETPRIV_BIN}" --reuid="${TARGET_UID}" --regid="${TARGET_GID}" --groups="${TARGET_GROUPS}" test -x "${parent}"; then
      make_dir_traversable_for_owner "${parent}" || die "failed to make updater parent traversable: ${parent}"
    fi
    parent="$(dirname "${parent}")"
  done
}

run_as_owner() {
  if [ "${TARGET_UID:-0}" = "0" ]; then
    (cd "${REPO}" && "$@")
  else
    local update_home
    update_home="$(owner_execution_home)"
    "${SETPRIV_BIN}" --reuid="${TARGET_UID}" --regid="${TARGET_GID}" --groups="${TARGET_GROUPS}" \
      /usr/bin/env "HOME=${update_home}" /bin/sh -c 'cd "$1" && shift && exec "$@"' sh "${REPO}" "$@"
  fi
}

check_owner_docker_access() {
  local docker_sock user_name
  docker_sock="${DOCKER_SOCK:-/var/run/docker.sock}"
  if [ "${TARGET_UID:-0}" = "0" ] || [ ! -S "${docker_sock}" ]; then
    return 0
  fi

  if run_as_checkout_owner_home test -r "${docker_sock}" \
    && run_as_checkout_owner_home test -w "${docker_sock}"; then
    return 0
  fi

  user_name="$(getent passwd "${TARGET_UID}" 2>/dev/null | cut -d: -f1 | head -n 1 || true)"
  if [ -n "${user_name}" ]; then
    die "checkout owner ${user_name} cannot access ${docker_sock}; add that user to the Docker socket group, re-login/restart the service session, then rerun recovery"
  fi
  die "checkout owner UID ${TARGET_UID} cannot access ${docker_sock}; grant that account Docker socket access, then rerun recovery"
}

confirm_update() {
  if [ "${YES}" = "true" ] || [ "${PLAN_ONLY}" = "true" ]; then
    return 0
  fi
  [ -r /dev/tty ] || die "non-interactive recovery requires --yes after reviewing ${RECOVERY_DIR}/update-plan.json"
  {
    printf '\nReady to update:\n'
    printf '  Repo:          %s\n' "${REPO}"
    printf '  Target ref:    %s\n' "${REF}"
    printf '  Include UI:    %s\n' "${INCLUDE_UI}"
    printf '  Checkout:      %s\n' "$(checkout_value)"
    printf '  Local changes: %s\n' "${LOCAL_CHANGES}"
    printf '  Recovery dir:  %s\n' "${RECOVERY_DIR}"
    printf '\nContinue with agent update? [y/N]: '
  } >/dev/tty
  local answer
  IFS= read -r answer </dev/tty || answer=""
  answer="$(printf '%s' "${answer}" | tr '[:upper:]' '[:lower:]')"
  case "${answer}" in
    y|yes) ;;
    *) die "update aborted by operator before applying changes" ;;
  esac
}

run_plan() {
  local checkout
  checkout="$(checkout_value)"
  log "==> Computing update plan"
  local args=(
    update
    --self-update=false
    --plan
    --plan-json
    --remote="${REMOTE}"
    --ref="${REF}"
    --checkout="${checkout}"
    --include-ui="${INCLUDE_UI}"
    --local-changes="${LOCAL_CHANGES}"
  )
  if [ "${SKIP_CHECK}" = "true" ]; then
    args+=(--skip-check)
  fi
  if [ "${STASH_UNTRACKED}" = "true" ]; then
    args+=(--stash-untracked)
  fi
  local plan_err_raw="${RECOVERY_DIR}/update-plan.err.raw"
  if ! run_as_owner "${AGENT_BIN}" "${args[@]}" >"${RECOVERY_DIR}/update-plan.json" 2>"${plan_err_raw}"; then
    redact_remote_url <"${plan_err_raw}" >"${RECOVERY_DIR}/update-plan.err" || true
    rm -f -- "${plan_err_raw}"
    cat "${RECOVERY_DIR}/update-plan.err" >&2 || true
    die "update plan failed; diagnostics are in ${RECOVERY_DIR}"
  fi
  rm -f -- "${plan_err_raw}"
}

run_update() {
  local checkout
  checkout="$(checkout_value)"
  log "==> Running agent update"
  local args=(
    update
    --self-update=false
    --remote="${REMOTE}"
    --ref="${REF}"
    --checkout="${checkout}"
    --include-ui="${INCLUDE_UI}"
    --local-changes="${LOCAL_CHANGES}"
  )
  if [ "${SKIP_CHECK}" = "true" ]; then
    args+=(--skip-check)
  fi
  if [ "${STASH_UNTRACKED}" = "true" ]; then
    args+=(--stash-untracked)
  fi

  : >"${RECOVERY_DIR}/agent-update.log"
  chown "${TARGET_UID}:${TARGET_GID}" "${RECOVERY_DIR}/agent-update.log" 2>/dev/null || true
  set +e
  run_as_owner "${AGENT_BIN}" "${args[@]}" 2>&1 | redact_remote_url | tee "${RECOVERY_DIR}/agent-update.log"
  local rc=${PIPESTATUS[0]}
  set -e
  if [ "${rc}" -ne 0 ]; then
    die "agent update failed; review ${RECOVERY_DIR}/agent-update.log and CLI recovery output above"
  fi
}

refresh_overwrite_artifacts_before_update() {
  if [ "${LOCAL_CHANGES}" != "overwrite" ]; then
    return 0
  fi
  log "==> Refreshing preserved local state before overwrite"
  capture_preupdate_artifacts
}

print_restore_guidance() {
  cat <<EOF

==> Recovery completed
Recovery directory:
  ${RECOVERY_DIR}

Useful files:
  ${RECOVERY_DIR}/agent-update.log
  ${RECOVERY_DIR}/update-plan.json
  ${RECOVERY_DIR}/pre-update-files/
  ${RECOVERY_DIR}/staged-tracked.patch
  ${RECOVERY_DIR}/unstaged-tracked.patch

Restore guidance:
  - The agent updater also printed its own backup directory when it ran.
  - To restore operator config from this script's pre-update copy, inspect:
      ${RECOVERY_DIR}/pre-update-files/
  - If --local-changes=overwrite was used, tracked source-code edits were discarded
    by the updater. The preserved patches above can be inspected or reapplied manually.
  - Untracked runtime/operator files were not removed by this script.
EOF
}

main() {
  parse_args "$@"
  validate_args

  [ "$(uname -s)" = "Linux" ] || die "this recovery script supports Linux AAVA/Asterisk Docker deployments only"
  [ "${EUID}" -eq 0 ] || die "run this script with sudo/root so it can repair bounded metadata and install the CLI"
  need_python3
  need_cmd bash
  need_cmd git
  need_cmd stat
  need_cmd mktemp
  need_cmd chown
  need_cmd chmod
  need_cmd install
  need_cmd date
  need_cmd awk
  need_cmd sed
  need_cmd tr
  need_cmd tee
  need_cmd cp
  command -v realpath >/dev/null 2>&1 || need_cmd readlink

  detect_repo
  check_online_sqlite_prerequisite
  trap cleanup EXIT
  trap 'signal_exit 130' INT
  trap 'signal_exit 143' TERM
  trap 'signal_exit 129' HUP
  prepare_recovery_dir

  prepare_owner_execution
  repair_git_metadata_ownership
  repair_tracked_paths_ownership
  capture_diagnostics
  prompt_local_changes_if_needed
  capture_preupdate_artifacts
  install_target_cli
  repair_agent_state_ownership
  prepare_updater_state_dirs
  run_plan
  if [ "${PLAN_ONLY}" = "true" ]; then
    log "Plan written to ${RECOVERY_DIR}/update-plan.json"
    exit 0
  fi
  check_owner_docker_access
  confirm_update
  refresh_overwrite_artifacts_before_update
  run_update
  # Reobserve the target Admin after normal recreation; no writer identity is
  # inferred from the source image or an assumed host group.
  prepare_updater_state_dirs
  print_restore_guidance
}

main "$@"
