# Updating through 7.7.6

7.7.6 is the stepping stone for an installation upgrading from 7.x to 8.x. Use the [release guide](INSTALLATION.md#upgrade-to-v776-existing-checkout) and a verified published release or RC tag for each hop, or the reviewed `release/7.7` maintenance branch before the first-hop tag exists. Before the 8.0 hop, run [Prepare for 8.0](PREPARE_FOR_8.md). Tag names shown by the templates below are placeholders, not assertions that a release has been published. Do not replace a missing corrected tag with v7.7.5 or main.

## Source 7.7.5 CLI fallback

An untouched 7.7.5 Updates page may be unable to discover releases or branches when the Docker bridge cannot reach DNS. Target-version fixes cannot repair that already-running page. Use this named **source 7.7.5 CLI fallback** for a blocked first hop; this is not a successful all-Web first hop.

Use the **target-versioned** recovery script fetched from the verified 7.7.6 ref, following the complete [first-hop block below](#first-hop-776). Do not run the on-disk 7.7.5 script or a bare `agent update` from the installed 7.7.5 CLI: that CLI cannot supply the build identity needed by Prepare for 8.0. The downloaded script installs the selected target CLI before planning and updating, with `--self-update=false`. It produces a qualified Admin preparation identity tied to the source commit and tool modules. The target CLI also supports `agent prepare-8`.

First pause new calls, confirm the installation path and checkout owner, preserve local changes, and establish that no updater is running or unconfirmed. **This fallback must not bypass an [unreadable update record](#unreadable-update-record)** or a pending operation. Follow that record's recovery procedure instead. Resolve isolated ownership damage using the [smallest repair](#smallest-repair-only-gitindex); the broader script can repair bounded metadata, build and restart services, so review its prompts before proceeding. An installed old CLI is not required; the target-versioned script bootstraps it using Docker or verified release artifacts.

After completion, verify the exact source SHA and service images, run `agent version`, then use **Updates → Prepare for 8.0 → Check this server** (or `agent prepare-8`). A zero exit code alone is not evidence that preparation identity is qualified. The recovery script also reports whether Web updater access was prepared for the verified Admin writer. If it reports `Web updater handoff NOT PREPARED`, resolve that warning before treating Web preparation as usable; retain the result and [get upgrade help](../README.md#community-and-support). Do not widen private files or remove saved jobs to bypass it. Preserve any tool-identity refusal and get upgrade help. This route does not change firewall rules or patch the old Admin page. Do not substitute `main` for the reviewed maintenance branch or a verified 7.7.6 release tag.

### Before the 7.7.6 tag

The Dashboard reports the nearest Git tag. On an untagged `release/7.7` candidate it may still show `v7.7.5` after a successful update. Check the exact source SHA, successful update job and rebuilt/recreated services; the nearest-tag label alone does not establish what is running. It will report 7.7.6 after the tag is available locally.

## Host Python for database preservation

**Read this before a command-line update if your server runs CentOS 7 or Sangoma Linux 7.** On those systems the built-in `python3` is version 3.6. Recovery itself runs on 3.6, but it cannot take a safe copy of a database while the services are running, because the SQLite online backup support it needs is not in that version.

If your installation has data to preserve — Agents, Call History or a connected Calendly — recovery stops **before it changes anything** and prints this:

```text
<what could not be preserved>; online snapshot prerequisites are unmet. Use a supported host Python with SQLite backup support (Python 3.7+, for example an administrator-managed SCL/IUS interpreter), or the documented manual upgrade route with coherent snapshots. Do not skip preservation.
```

The first part names what could not be preserved. The wording after it is exact, so you can search your saved output for `online snapshot prerequisites are unmet`.

Nothing has been changed and nothing has been lost when you see this. It also appears when you use `--plan-only`, because the check runs before the plan is written.

Check this first:

1. On the server, run `python3 -V`.
2. If it reports **3.7 or newer**, this section does not apply to you. Continue with your update.
3. If it reports **3.6**, choose one of the two routes below.

**Route A — ask an administrator for a newer interpreter.** Recovery must find a Python 3.7 or newer as `python3` when it runs. On these distributions an additional interpreter is installed alongside the system one (for example from SCL or IUS); **do not replace or remove the system `python3`**, because the PBX and the operating system's own tools depend on it. This project has not qualified recovery against a separately installed interpreter on these distributions, so ask for the exact steps for your server through [upgrade help](../README.md#community-and-support) rather than improvising them.

**Route B — update from the Admin UI instead of the command line.** Follow [Upgrade to v7.7.6 (Existing Checkout)](INSTALLATION.md#upgrade-to-v776-existing-checkout) and use its **System → Updates** step, taking your own consistent copies of the configured databases first as described in [integration backup and rollback safety](INTEGRATION_BACKUPS.md). The web update does its work in a container and does not depend on the host `python3`, so this refusal does not apply to it.

Two things to know before you choose this route. Its own host-CLI step sends you to the same target-versioned recovery bootstrap described above, so that step is not a way around the refusal — use the Updates page, not the command line. And web updates and rollback require Docker 23 or later; if this server has an older Docker, that limit applies instead and neither route is open to you, so ask for [upgrade help](../README.md#community-and-support) rather than improvising a path.

Whichever route you take, **do not delete, move or edit a database to get past the refusal**, and do not skip preservation. The refusal is there because an unsafe copy of a live database can restore as corrupt data without telling you.

The separate full-backup and restore tools are **not** affected by this and work on Python 3.6: they copy your installation with the services stopped, so they never need the online backup support.

If an existing Agents or Call History database cannot be snapshotted even with a
capable interpreter, automatic recovery stops before installing the target CLI or
running the update. A missing optional database is allowed; an unreadable, corrupt
or failed snapshot is not treated as a backup. Keep the installation unchanged,
retain the refusal and private recovery directory, and use the manual route above
or [get maintainer help](../README.md#community-and-support). Do not delete a
database or bypass preservation to get a broken installation running again.


## Follow an interrupted update

If the browser loses its connection after submitting an update, open Recent Runs and follow that same job. Do not submit another update to discover whether the first one started. AVA keeps an unconfirmed reservation until it can establish what happened.

An update can be running, stopped with a saved result, or unconfirmed. Check again refreshes the observation; it does not launch an updater. If AVA can verify that an unfinished updater has stopped, it offers **Mark this update as stopped** with a confirmation. That action records the job as cancelled and releases its reservation. It does not stop containers, restore files, or delete the job or its backup. AVA checks again before accepting the action. If Docker is unavailable or an updater might still be running, restore the connection and check again; do not delete lock files or edit job records.

If source checkout succeeded but later Docker work failed or was interrupted, source and running images may differ. Keep the existing job and pending-Docker journal. Review its before/current SHA, remaining builds/restarts and exact quoted finish command; run that command as the checkout owner in the same Docker context only after resolving the reported cause and draining calls. Same-ref recovery must preserve `--self-update=false`. Do not assume “Update failed” means nothing changed, manually erase the journal, or automatically reset source after partially applied work. Use the existing eligible rollback flow only after reviewing what it restores.

An update failure does not automatically restore a preparation backup. Restore is a separate, explicit operation using the supported restore procedure and its verified recovery data. Keep that data until the installation and calls have been checked.

To return to an older release after data migrations, restore the pre-upgrade snapshot or verified recovery copy with its matching source, service images, configuration and databases, including `data/operator/agents.db`. Checking out an old tag and recreating containers against newer data is unsupported. An engine refusal such as `Legacy Context migration failed; refusing to start … unsupported tool configuration scope(s): hangup_call` means the older code cannot read that Agent policy; restore the matching snapshot rather than deleting or editing the database to force startup.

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

A refused or backed-out restore removes volumes created by that attempt only after
verifying their ownership and that they are unused. Original volumes and active
containers are preserved. If an attempt's volume is still referenced by an active
or unverified container, cleanup stays pending: retain the private restore record
and get maintainer help rather than deleting Docker resources or starting another
restore. The recorded back-out can retry cleanup after the cause is resolved.


## Update file ownership

These steps apply when Updates reports one of the specific checkout-owner refusals for **Git metadata** or **updater state**. They are not a general fix for unrelated update failures. Older installed Admin/helper versions may still need this first recovery step; refreshing update information or allowing an image build does not by itself replace a cached helper.

1. Keep new calls paused. Confirm that the earlier updater has stopped and record the installation path and target release. If its state is unconfirmed, resolve that uncertainty before running recovery.
2. Verify the corrected published tag in the [release guide](INSTALLATION.md#upgrade-to-v776-existing-checkout). Use the 7.7.6 block for the first hop to 7.7.6, or the 8.x block for the major hop. Before tagging, the reviewed `release/7.7` maintenance branch is the first-hop target. If neither a suitable corrected tag nor the reviewed branch is available, stop and get upgrade help.
3. Copy the appropriate complete block into an SSH terminal on the AVA server, preferably inside a persistent terminal session. Verify the selected ref and replace the installation-path placeholder (and the major-hop tag placeholder) with confirmed values. The unchanged installation-path placeholder refuses to download or run anything. Read the script's local-change choices before proceeding; do not discard changes you need.
4. Keep the recovery directory and examine the result. Recovery can build and restart services as part of the requested update; this is not a read-only permission check. Check the installation and calls before resuming normal use.

### Smallest repair: only `.git/index`

If the mismatch is isolated, use this static guard first. It independently verifies the canonical installation path and confirmed non-root checkout account, checks Git metadata, updater state, tracked files and their parents, and refuses symlinks or broader ownership damage. The index must be a regular file with exactly one hard link. Only its already-open file descriptor is repaired; no path copied from an error message is used for a privileged change. Confirm that all Git/update operations are stopped first. This does not build, update, or start services.

```bash
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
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
PY
```

If it refuses, preserve the message and use the broader reviewed recovery below. Do not expand this into a recursive `chown` of the installation.

### First hop: 7.7.6

Replace `release/7.7` with the current 7.7.x release, `v7.7.7`, which contains 7.7.6
and fixes its Updates page; the `release/7.7` maintenance branch is for a
maintainer-directed evaluation before a tag exists.

```bash
AAVA_RECOVERY_REF='release/7.7'
AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
(
  set -e
  if ! [[ "$AAVA_RECOVERY_REF" =~ ^(release/7\.7|v7\.7\.([6-9]|[1-9][0-9]+)(-rc[.-]?[0-9]+)?)$ ]]; then
    printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified 7.7.6 or later release or RC tag or release/7.7. Do not use v7.7.5 or main.' >&2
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

### Prepare external storage before the first hop

On Docker hosts with a separate containerd image store (Docker 28 and later, including FreePBX 17), the first hop can stop with "External containerd capacity is not verified" and ask you to run the storage probe. A 7.7.5 checkout does not contain `cli/internal/updatepreflight/probe.py`, so fetch it from the target release ref first:

1. Set `AAVA_RECOVERY_REF` to the same verified 7.7.x release or RC tag, or `release/7.7`, that you use for the first hop. Do not use `v7.7.5` or `main`.
2. Download the probe from that ref and run it as root from the AVA installation directory:

   ```bash
   AAVA_RECOVERY_REF='release/7.7'
   AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
   (
     set -e
     if ! [[ "$AAVA_RECOVERY_REF" =~ ^(release/7\.7|v7\.7\.([6-9]|[1-9][0-9]+)(-rc[.-]?[0-9]+)?)$ ]]; then
       printf '%s\n' 'Replace AAVA_RECOVERY_REF with a verified 7.7.6 or later release or RC tag or release/7.7. Do not use v7.7.5 or main.' >&2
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
4. Repeat this preparation after Docker or containerd restarts or storage mount changes, and again from the installed checkout before the 8.0 hop.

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
