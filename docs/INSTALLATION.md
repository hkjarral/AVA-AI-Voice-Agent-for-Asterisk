# Asterisk AI Voice Agent - Installation and Upgrade Guide (v8.0)

For an existing installation moving to 8.0, start with [Upgrade to AVA 8.0](UPGRADE_8.md).

This guide covers fresh installations and the supported upgrade to v8.0.5.
Release-pinned commands require the v8.0.5 tag and artifacts to be published;
do not substitute a branch when that release is unavailable. Installations on 7.x
must reach **7.7.7** and complete Prepare for 8.0 first. For 8.0.0, 8.0.1, 8.0.2, 8.0.3 or 8.0.4, read the
[patch migration notes](MIGRATION.md#v800-to-v805). Earlier upgrade sections remain
historical instructions for reaching the required source version.

## Select Compose for build/start commands

Use Bash and select Compose in each new shell before the build/start examples
below. This matches preflight's choice for both the helper and startup. Keep the
`AAVA_COMPOSE` array in that shell. Older helpers (including v7.7.1) require the
[legacy recovery commands](CLI_TOOLS_GUIDE.md#standalone-compose-and-older-helpers)
for standalone Compose or no-cache rebuilds; they do not accept the newer options.

```bash
# Select the same Compose mode for both commands (Bash).
if [ -n "${AAVA_COMPOSE_BIN:-}" ]; then
  export AAVA_COMPOSE_BIN
  AAVA_COMPOSE=("$AAVA_COMPOSE_BIN")
elif docker compose version >/dev/null 2>&1; then
  export AAVA_COMPOSE_BIN=""
  AAVA_COMPOSE=(docker compose)
else
  export AAVA_COMPOSE_BIN=docker-compose
  AAVA_COMPOSE=(docker-compose)
fi
```

## Three Setup Paths

Choose the path that best fits your experience level:

<a id="upgrade-to-v762-existing-checkout"></a>
<a id="upgrade-to-v763-existing-checkout"></a>

<a id="upgrade-to-v764-existing-checkout"></a>

<a id="upgrade-to-v770-existing-checkout"></a>

<a id="upgrade-to-v771-existing-checkout"></a>

For a historical upgrade to v7.7.1, use the
[v7.7.1 installation guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.1/docs/INSTALLATION.md#upgrade-to-v771-existing-checkout).

<a id="upgrade-to-v772-existing-checkout"></a>

For a historical upgrade to v7.7.2, use the
[v7.7.2 installation guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.2/docs/INSTALLATION.md#upgrade-to-v772-existing-checkout).

<a id="upgrade-to-v773-existing-checkout"></a>

For a historical upgrade to v7.7.3, use the
[v7.7.3 installation guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.3/docs/INSTALLATION.md#upgrade-to-v773-existing-checkout).

<a id="upgrade-to-v774-existing-checkout"></a>

For a historical upgrade to v7.7.4, use the
[v7.7.4 installation guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.4/docs/INSTALLATION.md#upgrade-to-v774-existing-checkout).

<a id="upgrade-to-v801-existing-checkout"></a>

<a id="upgrade-to-v802-existing-checkout"></a>

<a id="upgrade-to-v803-existing-checkout"></a>

<a id="upgrade-to-v804-existing-checkout"></a>

## Upgrade to v8.0.5 (Existing Checkout)

Pause new calls and drain active calls before runtime changes. Confirm the recovery plan for your installed version. Use the exact published target only after its assets are available.

- **From 8.0.0, 8.0.1, 8.0.2, 8.0.3 or 8.0.4**, obtain an [installation-specific recovery plan](BACKUP_8.md) and follow the [patch procedure](MIGRATION.md#v800-to-v805). Check `git rev-parse --abbrev-ref HEAD`. If it prints `HEAD` after a tag clone, follow the branch step in the patch procedure to create a new branch at the installed commit before previewing or applying the update. Review `agent update --plan --ref v8.0.5` before running `agent update --ref v8.0.5`. The Updates page is also an option on hosts with working resource checks.
- **From 7.x**, reach **7.7.7** first. Use the [8.0 host CLI procedure](UPGRADE_8.md#route-2-host-cli) with the verified target CLI for preparation and update. Follow the account transition and recovery guidance in that guide.

Verify the exact running version and images,
Admin access, doctor and real caller behavior before restoring normal admissions.
A smoke call without caller speech does not qualify conversation behavior.

For the documented target-versioned recovery procedure, the 8.0 target is
`AAVA_RECOVERY_REF=v8.0.5`; this does not permit bypassing the 7.7.7 source floor.
Use the [recovery guidance](UPGRADE_8.md) for the actual job. Do not install 7.x
code over migrated 8.0 data; restore the matching verified pre-upgrade backup.
See [release validation](baselines/golden/v8.0.5-validation-matrix.md).

## Upgrade to v7.7.7 (Existing Checkout)

7.7.7 is the last 7.x release. It fixes the Updates page, which in 7.7.6 crashes
after **Check updates** on servers whose storage check reports no warnings; the
first hop from 7.7.5 on servers with the containerd image store; the leftover
`update.lock` after a command-line update; and Prepare for 8.0 on slower hosts. New
Deepgram Voice Agent configurations default to the `gpt-4o-mini` Think model
(existing settings are unchanged). `agent setup` no longer strips the quotes from
`.env` values it did not change and applies the audio transport you choose, and
transcript search finds non-English text. It replaces 7.7.6 as the stepping stone to AVA
8.0 and keeps the 7.x Compose layout, services, account format and data. Review the
[migration notes](MIGRATION.md#v776-to-v777) and the
[release validation](baselines/golden/v7.7.7-validation-matrix.md).

**From 7.7.6.** On most servers the 7.7.6 Updates page crashes before you can start
an update, so use the command line:

1. Keep a private, coherent backup of settings, credentials, databases, model
   volumes and local changes. Review the existing [backup procedure](#0-record-local-changes-and-take-a-backup).
2. Block new calls in the PBX and wait for current calls to finish. Keep new calls
   blocked throughout update and verification.
3. Open a shell on the AVA host, change to the installation directory and run:

   ```bash
   agent update --ref v7.7.7
   ```

   Review the preview and confirm. The update backs up, checks out `v7.7.7`,
   rebuilds the three images and recreates the services; on the test server this
   took about eleven minutes.
4. Run `agent check` and `agent version`; the version must report 7.7.7.
5. Hard-refresh the browser, open **System → Updates** and click **Check updates**.
   The page must stay up and show the preview. Make a test call before resuming
   normal admissions, then open **Prepare for 8.0**.

If your 7.7.6 page does stay up (it does when the storage check reports a warning),
**System → Updates → Check updates → choose the 7.7.7 target** is equivalent.

**From 7.7.5 or older.** Follow the 7.7.6 procedure below with `v7.7.7` as the
target wherever `v7.7.6` is named: choose the 7.7.7 target on the Updates page, or
set `AAVA_RECOVERY_REF=v7.7.7` in the
[target-versioned recovery bootstrap](UPGRADE_7_7_6.md#first-hop-776). The standalone
recovery route for this first hop uses `AAVA_RECOVERY_REF=v7.7.7`. Hosts with the containerd image store
(Docker 28 and later, including FreePBX 17) now get a warning instead of the 7.7.6
first-hop refusal; if the preview says the filesystem that holds `/var/lib` is too
small, [grow it](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib)
first.

## Upgrade to v7.7.6 (Existing Checkout)

7.7.6 prepares a 7.x installation for the later 8.0 upgrade. It keeps the 7.x
Compose layout, services, account format and data. It does not perform the 8.0
migration. Review [migration notes](MIGRATION.md#v775-to-v776) and the
[candidate validation status](baselines/golden/v7.7.6-validation-matrix.md).

The v7.7.6 tag and artifacts are not available until the maintainer publishes
this candidate. The commands below require that publication. A maintainer-directed
candidate evaluation uses **Updates → Advanced → release/7.7**, on the exact
reviewed maintenance-branch head. If the old page cannot discover that branch, use the
[target-versioned CLI fallback](UPGRADE_7_7_6.md#source-775-cli-fallback). Do not substitute `main`.

1. Keep a private, coherent backup of settings, credentials, databases, model
   volumes and local changes. Review the existing [backup procedure](#0-record-local-changes-and-take-a-backup).
2. Block new calls in the PBX and wait for current calls to finish. Keep new calls
   blocked throughout update and verification.
3. In **System → Updates**, click **Check updates**, choose the verified 7.7.6
   target and review its preview. Keep the Admin UI and host CLI update options on.
   After 8.0 is published, choose **Advanced → release/7.7** first if you still run
   7.7.5 or older; older Stable pages may offer 8.0 directly.
4. Choose the local-change policy deliberately and start the update. For the host
   CLI route from 7.7.5 or older, follow the complete
   [target-versioned recovery bootstrap](UPGRADE_7_7_6.md#first-hop-776).
   Select the verified `v7.7.6` tag after publication, or the reviewed `release/7.7`
   head before tagging. The fetched script installs the selected target CLI and
   updates with `--self-update=false`; the old installed CLI alone cannot supply
   Admin’s preparation identity. Follow the guide’s stopped/unreadable-job guards.

   A preflight refusal before checkout leaves source unchanged. A later failure
   can leave source and running images different; follow the saved result and
   [interrupted-update guidance](UPGRADE_7_7_6.md#follow-an-interrupted-update).
   Web updates and rollback require
   Docker 23 or later and supported storage/capacity. Upgrade Docker or follow the
   refusal’s guarded host-CLI instructions; do not bypass an ownership or call guard.
5. Hard-refresh the browser, verify the installed revision and services, and make
   a test call before resuming normal admissions. Then open **Prepare for 8.0**.
   Follow [the preparation guide](PREPARE_FOR_8.md); an unavailable 8.0 release is
   expected until it is published.

For an ownership refusal, use [Update file ownership](UPGRADE_7_7_6.md#update-file-ownership).
The standalone recovery help pins `AAVA_RECOVERY_REF=v7.7.6`; a missing tag is a
reason to stop and obtain the correct published instructions, not to substitute
another release. Keep backups and the saved update job through verification.

## Upgrade to v7.7.5 (Existing Checkout)

When upgrading from v7.7.4, stop new call admissions, drain calls and
rebuild/recreate Engine and Admin UI together. Rebuild installed Local AI
application images with their original backend flags; preserve models and
intentionally stopped services. Update the host CLI/updater with the release.
Hard-refresh Admin UI. Credential reads now expose stored-state projections,
backup downloads require a password-confirmed POST, and Docker cleanup returns
an asynchronous job. Review proxy/login origins and Call History rollback before
rollout. Follow intervening migration notes for earlier installs, including the
v7.7.4 Local AI dependency/glibc floors. v7.7.5 additionally requires CPU
`libzstd1` at least `1.5.7+dfsg-1+deb13u1` in both stages; stale mirrors fail closed.
Read the [v7.7.5 migration notes](MIGRATION.md#v774-to-v775) before rollout.

Existing Agents and configuration are retained. Include
`data/operator/onboarding.json` and any managed A2A credentials in private backups.
Retain the existing Call History erasure flag and Calendly privacy marker. Back up the actual Agent/Call History
paths, journal/marker when present, all managed `secrets/`, configuration and local
overlays. Use coherent SQLite snapshots, not live main-file copies. Follow [integration backup and
rollback safety](INTEGRATION_BACKUPS.md) and [Agents appearance recovery](AGENTS_EXPERIENCE_ROLLOUT.md).
Use the target release CLI/pinned recovery script to obtain the new integration
snapshots; an older installed CLI does not acquire this behavior automatically.
The target CLI/updater retains interrupted-action recovery and stronger
Agent/History snapshots from #791. An old CLI or updater image does not gain these
fixes by checking out new source. Use the target release CLI/pinned recovery path;
if the old updater cannot build, use the [manual build helper/Bake recovery](CLI_TOOLS_GUIDE.md#manual-builds-on-affected-composebuildx-versions).
The updater now needs Python 3.7+ with SQLite backup support when integration state
exists. New updater images include it; rebuild/replace an older updater image
before using UI-driven integration backups, or use the documented host recovery
path with compatible Python. A CLI self-update cannot add Python to an old image.

> ### ⚠️ Upgrading from 6.x? v7.0.0 introduced breaking changes — read first
> (v7.7 includes them; if you are already on 7.x this is an in-place upgrade.)
> Before upgrading from 6.x, review the **Upgrade Notes** at the top of the
> [v7.0.0 CHANGELOG entry](../CHANGELOG.md) and the
> [Agents migration guide](OPERATOR_MIGRATION.md). In short:
> - **Default `admin`/`admin` login is removed.** If your install was **still using `admin`/`admin`**,
>   it is automatically rotated on first start to a one-time random password printed to the `admin_ui`
>   logs (`docker logs admin_ui | grep -i password`), which you must
>   change at first login. **If you already changed the admin password, nothing changes — your existing
>   login keeps working** and no new password is printed.
> - **`/api/config/export` no longer bundles `.env`** by default (pass `include_secrets=true`).
> - **Your contexts migrate into `agents.db`** on first v7.4 AI Engine start. Contexts are
>   removed from runtime and navigation; manage personas in **Agents**. Existing dialplans
>   keep working through the deprecated `AI_CONTEXT` compatibility selector, but new
>   dialplans must use `AI_AGENT`. Do not delete `agents.db` as a rollback method; see the
>   [operator migration rollback boundaries](OPERATOR_MIGRATION.md#rollback-boundaries).

### 0) Record local changes and take a backup

Run these commands from your actual checkout path. Do not assume it is `/root/...`:

```bash
cd /path/to/AVA-AI-Voice-Agent-for-Asterisk
git status --short
git diff --binary > ../aava-pre-v775-working-tree.patch
git diff --binary --cached > ../aava-pre-v775-staged.patch
docker compose config --quiet
if ! docker compose -p asterisk-ai-voice-agent ps --services --status running \
  > ../aava-pre-v775-running-services.txt; then
  docker compose -p asterisk-ai-voice-agent ps --services \
    > ../aava-pre-v775-running-services.txt || exit 1
fi
```

Back up at least:

- `.env`, `config/ai-agent.yaml`, `config/ai-agent.local.yaml`, and `config/users.json`;
- custom files under `config/contexts/` while upgrading from a Context-based release;
- `data/operator/agents.db` and `data/call_history.db` when present; and
- any custom secrets, certificates, recordings, or media stored outside those paths.

For Microsoft Calendar, preserve the configured account identity, saved calendar
ID and OAuth token cache; do not reconnect or replace IDs merely to upgrade.
Review the [calendar upgrade boundaries](Microsoft-calendar-tool.md#upgrading-existing-installations)
before enabling invitations or changing booking limits. Drain active calls,
especially booking conversations, before updating.

The updater creates per-job backups under `.agent/update-backups/`. New
integration preservation passes create private `integration-state.*` snapshots
without replacing earlier passes. Confirm host Python/SQLite compatibility and
actual mount mappings first. Relocated stores need a verified manual backup.
Do not assume a stopped engine means Admin UI or another writer is stopped:
when a coherent online snapshot is unavailable, stop all writers before any
manual file/sidecar copy. An independent off-host backup remains required.

### 1) Choose how to handle tracked source changes

The updater never silently decides what to do with edits to tracked project files:

| Choice | Use it when | Result |
|---|---|---|
| `retain` | You intentionally modified project source and want to reapply it | Changes are stashed and reapplied; a conflict stops safely and leaves the stash for recovery |
| `overwrite` | The changes are accidental, generated, or already preserved elsewhere | Tracked source edits are discarded after the updater backup; operator configuration is recovered; live databases and booking barriers are retained |
| `abort` | You want to inspect or commit changes first | No update is applied |

Untracked files are not overwritten by default. Review `git status --short` before
choosing. If in doubt, choose `abort` and preserve the changes outside the checkout.

### 2) Update using the v7.7 updater

Preferred CLI path:

```bash
git fetch origin --prune --tags
agent update --ref v7.7.5 --include-ui --local-changes=retain
```

Replace `retain` with your explicit `overwrite` or `abort` decision. In an interactive
terminal, the default `ask` policy presents the same choices. Non-interactive runs must
specify a policy.

The Admin UI path is **System → Updates**. Preview the plan, select **Retain local
changes**, **Overwrite local changes**, or **Abort**, then proceed. Use a published tag
for production; untagged branches belong on development systems only.

Leave **Update Admin UI** and **Update Agent CLI** enabled for a release upgrade. Before
starting, verify that `docker compose config --quiet` succeeds as the checkout owner.
Review any local `docker-compose.override.yml` carefully: Docker loads it automatically,
but it is normally untracked, so the updater cannot validate its history or preserve it as
release source. It must be readable by the checkout owner and must not reference a temporary
test checkout.

#### Update planner recovery, including issue [#518](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/518)

Older installations, and checkouts with ownership left over from an older root-run
update, can show `Failed to compute update plan`. Fixed Admin UI releases print the
updater's exact stderr followed by host-CLI recovery commands. The common causes are a
stale cached updater image, mixed checkout/`.git` ownership, a checkout mounted below
`/root` that the updater's non-root user cannot traverse, or tracked local edits that the
old UI did not surface.

Run the host recovery script from an SSH shell on the AAVA server. This path does not
depend on the failing Admin UI planner container:

```bash
AAVA_RECOVERY_REF=v7.7.5
AAVA_REPO=/path/to/AVA-AI-Voice-Agent-for-Asterisk
AAVA_RECOVERY_STATUS=0
AAVA_RECOVERY_SCRIPT="$(mktemp)" &&
  curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/${AAVA_RECOVERY_REF}/scripts/update-recover.sh" -o "${AAVA_RECOVERY_SCRIPT}" &&
  sudo bash "${AAVA_RECOVERY_SCRIPT}" --repo "${AAVA_REPO}" --ref "${AAVA_RECOVERY_REF}" --include-ui
AAVA_RECOVERY_STATUS=$?
rm -f "${AAVA_RECOVERY_SCRIPT:-}"
( exit "${AAVA_RECOVERY_STATUS}" )
```

The script supports Ubuntu/Debian and RHEL/CentOS-style Linux AAVA hosts and
requires host `python3` for bounded ownership repair. Install it first if this is
a minimal host (`sudo apt-get install -y python3`, `sudo dnf install -y python3`,
or `sudo yum install -y python3`). It may first
repair `.git` and Git-tracked path ownership so the checkout owner can inspect the
repository safely, including tracked files left root-owned by older update attempts. It
then captures diagnostics, binary-safe tracked-change patches, and a best-effort
pre-update copy of operator config/data under `/var/tmp/aava-update-recovery-*` before
updater-state repair or update. The `agent update` command still creates its normal
update backup and SQLite snapshots during the actual upgrade.

If tracked local source-code edits are present, the script asks what to do in the SSH
terminal:

- `retain`: stash tracked local edits and reapply them after the update. This preserves
  local code where possible, but conflicts can still require manual resolution.
- `overwrite`: discard tracked source-code edits after preserving patches in the
  recovery directory. Use this only when you accept losing local code modifications.
- `abort`: stop before applying an update. The script may already have made the
  checkout owner able to traverse the checkout path and read `.git` plus tracked-file
  metadata so it can make that decision safely.

For non-interactive recovery, pass the decision explicitly:

```bash
AAVA_RECOVERY_REF=v7.7.5
AAVA_REPO=/path/to/AVA-AI-Voice-Agent-for-Asterisk
AAVA_RECOVERY_STATUS=0
AAVA_RECOVERY_SCRIPT="$(mktemp)" &&
  curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/${AAVA_RECOVERY_REF}/scripts/update-recover.sh" -o "${AAVA_RECOVERY_SCRIPT}" &&
  sudo bash "${AAVA_RECOVERY_SCRIPT}" --repo "${AAVA_REPO}" --ref "${AAVA_RECOVERY_REF}" --include-ui --local-changes retain --yes
AAVA_RECOVERY_STATUS=$?
rm -f "${AAVA_RECOVERY_SCRIPT:-}"
( exit "${AAVA_RECOVERY_STATUS}" )
```

Use `overwrite` only when the operator accepts that tracked local code changes will be
discarded:

```bash
AAVA_RECOVERY_REF=v7.7.5
AAVA_REPO=/path/to/AVA-AI-Voice-Agent-for-Asterisk
AAVA_RECOVERY_STATUS=0
AAVA_RECOVERY_SCRIPT="$(mktemp)" &&
  curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/${AAVA_RECOVERY_REF}/scripts/update-recover.sh" -o "${AAVA_RECOVERY_SCRIPT}" &&
  sudo bash "${AAVA_RECOVERY_SCRIPT}" --repo "${AAVA_REPO}" --ref "${AAVA_RECOVERY_REF}" --include-ui --local-changes overwrite
AAVA_RECOVERY_STATUS=$?
rm -f "${AAVA_RECOVERY_SCRIPT:-}"
( exit "${AAVA_RECOVERY_STATUS}" )
```

Untracked files are left alone by default. If Git reports that untracked files would be
overwritten by checkout or merge, inspect them first. Use `--stash-untracked` only with
`--local-changes retain`; it is rejected with `overwrite` because overwrite mode is for
discarding local source edits, and the underlying updater would clean untracked files.

For `main` or an advanced branch target, the script does not substitute the latest
published CLI. It resolves the checkout's configured remote, clones the exact selected
ref into a temporary directory, builds that ref's CLI with the project Go container, and
uses that binary for recovery. Published release tags use the published release CLI.

The script repairs only `.git`, `.agent`, and Git-tracked files/parents. It does not
recursively `chown` the whole checkout, because production checkouts can legitimately
contain runtime files owned by Asterisk or another service account. If Git metadata is
linked outside the checkout, `.agent` is a symlink, a tracked parent is a symlink, or
the checkout owner cannot be determined, the script stops before updater-state repair
or update. If Git reports *dubious ownership*, add only this checkout as safe using the
path printed by Git; `safe.directory` does not fix a real write-permission failure:

```bash
git config --global --add safe.directory "$(pwd)"

# Use the same identity that will run the recovery command. If that is root:
sudo git config --global --add safe.directory "$(pwd)"
```

The recovery script runs the updater as the checkout owner. If that account cannot
access the Docker socket, the script stops with a remediation message instead of
temporarily granting Docker access. Add the checkout owner to the Docker socket group,
restart the login/service session so group membership is visible, then rerun recovery.

#### If the host `agent` CLI recovery also fails

First confirm that the command being executed is the newly bootstrapped CLI, not an
older binary earlier in `PATH`:

```bash
command -v agent || true
/usr/local/bin/agent version
```

Use the exact failure to choose the next safe action:

| CLI output | Recovery |
|---|---|
| `unknown flag: --local-changes` | The old CLI is still running. Re-run the pinned `update-recover.sh` command above so it installs the selected release CLI, then invoke `/usr/local/bin/agent` by absolute path if manual recovery is still needed. |
| `detected dubious ownership` | Add only the current checkout to `safe.directory` for the same user that runs `agent`; this is a trust check, not a permissions repair. |
| `.git/FETCH_HEAD: Permission denied` or another `.git` write failure | Re-run the pinned `update-recover.sh` command above and keep the generated `/var/tmp/aava-update-recovery-*` directory. Do not run the CLI directly as root or recursively change ownership. |
| `working tree has local changes` or `local-change policy` | Re-run with an explicit `--local-changes=retain`, `overwrite`, or `abort`; use `retain` unless the tracked edits are already preserved and intentionally disposable. |
| merge, index, or stash conflict | Follow the conflict procedure below before retrying. Do not delete the stash or use `git reset --hard`. |
| Docker image or Compose failure | Keep the updater backup and follow the service-specific recovery below; do not delete operator databases. |

To capture the full CLI error for support or an issue, keep the recovery directory
printed by the script. It contains the attempted plan, stderr, full update log,
Git status, and pre-update preservation files:

```bash
sudo find /var/tmp -maxdepth 1 -type d -name 'aava-update-recovery-*' | sort | tail -n 3
```

The CLI creates its backup before changing the checkout. If the command reports a
backup path, recovery directory, or preserved stash, include those paths in the support
report but do not upload `.env`, database files, credentials, or other secrets.

#### If an earlier update left a merge or stash conflict

Do not delete the repository, `agents.db`, or the stash. First capture the state:

```bash
git status
git stash list
git diff > ../aava-update-conflict.patch
```

Resolve and commit the conflict if the changes are wanted. If you intentionally choose
to abandon the interrupted merge, `git merge --abort` is the first recovery action.
When Git says no merge is active but the index is still conflicted, preserve the patch
and stash before using `git reset --merge HEAD`. Then rerun the v7.7 updater with an
explicit policy. Never use `git reset --hard` as generic upgrade advice.

#### If Git updated but Docker deployment failed

Do not treat a second update run as proof that the containers were updated. If the first
job reached **Fast-forwarding code** and then failed during Docker Compose, the checkout may
already be at v7.7.5 while the old containers are still running. Save the failed
job log and original pre-update backup. After fixing the reported Compose/build
error, retry the same ref with the target CLI or fixed updater first:

```bash
agent update --ref v7.7.5 --rebuild=auto --include-ui=true --local-changes=retain
```

The updater replays saved actions from `.agent/updates/pending-docker.json`, even
when Git is already at the target revision. Preview shows those pending actions;
normal locking and call-safety checks still apply. An installed-but-stopped Local
AI service remains build-only. See [interrupted updates](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).
The failed job's **Rollback** action is a separate decision, not proof of recovery.

Use the manual fallback below when no usable journal exists or the target recovery
tooling is unavailable, after correcting the underlying failure. Do not use it to
bypass a call-safety, revision or database-mapping refusal.

Before manual recreation, stop new PBX admissions using maintenance/routing
controls, drain active calls, and verify that no calls remain on every affected
host. If call state cannot be verified, restore that visibility before proceeding.
Direct Docker commands do not enforce the updater's call-safety guard. Reconcile
only the services that were running before the update:

```bash
cd /path/to/AVA-AI-Voice-Agent-for-Asterisk
docker compose config --quiet
AAVA_RUNNING_SERVICES_FILE=../aava-pre-v775-running-services.txt
test -f "${AAVA_RUNNING_SERVICES_FILE}" || exit 1
AAVA_RECOVERY_SERVICES=()
for AAVA_SERVICE in ai_engine admin_ui local_ai_server; do
  if grep -Fxq "${AAVA_SERVICE}" "${AAVA_RUNNING_SERVICES_FILE}"; then
    AAVA_RECOVERY_SERVICES+=("${AAVA_SERVICE}")
  fi
done
if [ "${#AAVA_RECOVERY_SERVICES[@]}" -gt 0 ]; then
  COMPOSE_PROJECT_NAME=asterisk-ai-voice-agent ./scripts/compose-build.sh "${AAVA_RECOVERY_SERVICES[@]}" || exit 1
  docker compose -p asterisk-ai-voice-agent up -d --no-build --pull never --force-recreate "${AAVA_RECOVERY_SERVICES[@]}"
else
  echo "No pre-update AAVA application services were running; leaving them stopped."
fi
unset AAVA_RUNNING_SERVICES_FILE AAVA_RECOVERY_SERVICES AAVA_SERVICE

agent check
```

This uses the service list captured before the update, so a service stopped or
removed by the failed operation is still recovered. It recreates
`local_ai_server` only when it was previously running, preserving an absent or
intentionally stopped optional Local AI service. Unlike journal replay, this
fallback does not rebuild an installed-but-stopped Local AI image. Manual Docker
commands do not clear the pending-action journal; preserve it and reconcile any
remaining actions before a later update rather than deleting it to hide unfinished work.
The build helper applies the documented entitlement fallback only to the selected
services and stops recovery on failure. Keep the same Compose files, profiles and
project for build and recreation; see [manual build recovery](CLI_TOOLS_GUIDE.md#manual-builds-on-affected-composebuildx-versions)
if the helper is absent from an older checkout.

#### If the update fails with “No such image: ...local-ai-server:latest”

Some installations never started or built the optional `local_ai_server` container (for example, if you only use remote providers).
Older `agent update` versions could still try to recreate `local_ai_server` when Compose files change.

Use the [journal-first recovery procedure above](#if-git-updated-but-docker-deployment-failed)
with the target CLI/updater. If manual recovery is required, use its call-drain
steps, original running-service list and entitlement-aware build helper. Do not
start Local AI merely to satisfy a missing optional image, or run an unscoped
Compose recreation that starts intentionally stopped services. For an intentional
new Local AI installation, follow [Local AI setup](LOCAL_ONLY_SETUP.md) separately.

### 3) Re-run preflight

```bash
sudo ./preflight.sh --apply-fixes
```

Preflight ensures required host directories exist with correct permissions, including:
- `./data` (Call History SQLite and runtime state)
- `./models/{stt,tts,llm,kroko}` (mounted into `ai_engine` and `local_ai_server` as `/app/models`)
- `./asterisk_media/ai-generated` (mounted as `/mnt/asterisk_media/ai-generated` for generated audio)

Preflight also audits Asterisk configuration (when Asterisk is on the same host):
- Checks ARI enabled, ARI user, HTTP server, dialplan context, and required modules
- Writes results to `data/asterisk_status.json` — the Admin UI **System → Asterisk** page reads this manifest to display a configuration checklist with guided fix commands

> **Standalone GPU server?** If this machine only runs `local_ai_server` (no Asterisk, no Admin UI), use the `--local-server` flag to skip Asterisk/media checks:
> ```bash
> sudo ./preflight.sh --apply-fixes --local-server
> ```
> This only runs GPU detection, `.env` seeding, and port 8765 availability checks. See [LOCAL_ONLY_SETUP.md — Topology 3](LOCAL_ONLY_SETUP.md#topology-3-split-server-remote-gpu) for the full split-server guide.

> Note: Admin UI health checks validate the media directory from within the `admin_ui` container.
> On some systems Asterisk uses a non-default group ID; newer releases auto-detect this at `admin_ui` startup so the UI doesn't incorrectly warn after reboot.

#### Media directory persistence across reboots (important)

Generated audio is written to the host under:

- `./asterisk_media/ai-generated` (host)
- mounted into containers as `/mnt/asterisk_media/ai-generated`

For **Asterisk file playback** (e.g., `sound:ai-generated/...`) the host Asterisk must be able to read those files under:

- `/var/lib/asterisk/sounds/ai-generated`

Preflight (and `install.sh`) uses the following strategy:

1. **Prefer a symlink**: `/var/lib/asterisk/sounds/ai-generated` → `./asterisk_media/ai-generated` (works when the `asterisk` user can traverse the repo path).
2. **Fallback to a bind mount** when the repo path is not accessible (common if the project is under `/root` with `0700` permissions):
   - `/var/lib/asterisk/sounds/ai-generated` is bind-mounted to `./asterisk_media/ai-generated`
   - The bind mount is **persisted in `/etc/fstab`** (systemd-friendly, best-effort) so it survives host reboots.

Quick verification on the host:

```bash
ls -la /var/lib/asterisk/sounds/ai-generated
mountpoint /var/lib/asterisk/sounds/ai-generated || true
```

If you use **external/shared storage** for media (common on FreePBX), you may have `./asterisk_media` as a symlink to something like `/mnt/asterisk_media`. In that case, you must also ensure the **external mount itself** is persisted across reboots (e.g., via `/etc/fstab` or a systemd mount unit). If the mount doesn’t come up after a reboot, the Admin UI will report a Host Directory error and you should:

```bash
sudo ./preflight.sh --apply-fixes
```

Tip: `--persist-media-mount` is available as a troubleshooting/verification helper when bind-mount mode is used:

```bash
sudo ./preflight.sh --apply-fixes --persist-media-mount
```

If preflight reports warnings or failures, resolve them first, then re-run preflight until it returns clean:
- Troubleshooting: `docs/TROUBLESHOOTING_GUIDE.md`
- Re-run: `sudo ./preflight.sh --apply-fixes`
- Verify: `agent check`

### 4) Rebuild and recreate containers

The updater normally performs this step. If you are recovering manually:

Before either recreation below, stop new PBX admissions, drain active calls, and
verify that no calls remain on every affected host, including a separate Local
AI host. If call state cannot be verified, restore visibility before continuing.
Direct Docker commands lack the updater's call-safety guard; never use them to
bypass call-safety, revision, or database-mapping refusals.

```bash
./scripts/compose-build.sh admin_ui ai_engine &&
  "${AAVA_COMPOSE[@]}" up -d --no-build --pull never --force-recreate admin_ui ai_engine
```

Builds finish before recreation. If the selected release predates this helper,
use the [explicit Bake recovery procedure](CLI_TOOLS_GUIDE.md#manual-builds-on-affected-composebuildx-versions).
Use the same Compose files/project for both steps, preserve coherent SQLite and
managed-secret backups, and wait for active calls to end. A successful `git pull`
or a changed Git version does not prove that containers were rebuilt.

If your configuration requires local inference:

```bash
./scripts/compose-build.sh local_ai_server &&
  "${AAVA_COMPOSE[@]}" up -d --no-build --pull never --force-recreate local_ai_server
```

### 5) Verify the upgrade

```bash
curl -sS http://localhost:15000/health
agent check

# If using local AI server (GPU or CPU), also verify STT/LLM/TTS:
agent check --local
# Or for a remote GPU server:
# agent check --remote <gpu-ip>
```

Then verify in the Admin UI:

1. **Agents** contains all expected migrated agents and exactly one default.
2. Each Agent's transfer, Google Calendar, Microsoft Calendar, and voicemail access is correct.
3. **Tools → Save & Apply** increments the tool generation without restarting AI Engine.
4. A test call reaches the expected Agent, can use an allowed tool, and appears in Call History.
5. `docker compose -p asterisk-ai-voice-agent logs --since=10m ai_engine admin_ui` has no repeated errors.

### Appendix: Legacy upgrade notes (4.x → 4.6)

- `.env`:
  - Review ARI settings: `ASTERISK_ARI_PORT`, `ASTERISK_ARI_SCHEME`, `ASTERISK_ARI_SSL_VERIFY`
  - If using rootless Docker/Podman, set a persistent `DOCKER_SOCK=...` in `.env` (not only `export ...`)
  - Reference: `docs/ENVIRONMENT_VARIABLES.md`
- Admin UI “save vs apply”:
  - `.env` edits from the UI may normalize quoting and remove duplicate keys; this is expected in 4.6+
- OpenAI Realtime:
  - Baseline includes a small audio output tweak; validate your call quality if you customized encoding/sample-rate

> ⚠️ **Operator note (production hardening):** `ai_engine` exposes a health/metrics server on port `15000`.
> In the default compose, it binds to `0.0.0.0` so `admin_ui` can reach it reliably on best-effort hosts.
> For production, restrict access via firewall/VPN/reverse proxy, or bind it to localhost by setting:
> - `HEALTH_BIND_HOST=127.0.0.1` in `.env` (then `docker compose -p asterisk-ai-voice-agent up -d --force-recreate ai_engine`)
> - Optional: set `HEALTH_API_TOKEN` in `.env` if you need authenticated remote access.

### Path A: Admin UI Setup Wizard (Recommended)

For the complete wizard → PBX routing → verified conversation journey, use
[First successful call](FIRST_CALL.md). It includes remote media addressing, exact
FreePBX destination targets, plain-Asterisk reload steps, and interrupted-setup recovery.


Use this v7.7.5 bootstrap after the tag is published. On v7.7.1 or an older
checkout, use the [legacy recovery procedure](CLI_TOOLS_GUIDE.md#standalone-compose-and-older-helpers).

```bash
git clone --branch v7.7.5 https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
sudo ./preflight.sh --apply-fixes
./install.sh --ui
```

Review preflight findings before continuing. Default `./preflight.sh` checks only;
`--apply-fixes` explicitly authorizes preparation. The installer repeats the build
check under its own user and Docker context, prepares `.env` without replacing
provider credentials, and builds/starts only Admin UI. Headless/manual setup
remains available with `./install.sh` and `INSTALL_NONINTERACTIVE=1`.

Open `http://<server-ip>:3003`, get the one-time password with
`docker logs admin_ui | grep -i password`, and change it on first login. Restrict
port 3003 to trusted access. Complete the Setup Wizard, then use its AI Engine
start action. Start Local AI only if selected by your configuration. Configure
the generated PBX dialplan and make a test call before routing callers.

The build policy uses the active Docker context's built-in `default` builder;
an explicit `BUILDX_BUILDER` selects a custom builder and is never silently
replaced. No manual base-image pulls or global insecure-builder setup is required.
See [build checks and recovery](BUILD_TROUBLESHOOTING.md) for sudo identities,
standalone Compose, custom builders and DNS/registry/storage failures.

#### Securing the Admin UI

The Admin UI is a privileged control plane — it has root-equivalent access to the host via the Docker socket. See [SECURITY.md "2.1 Admin UI Security"](../SECURITY.md#21-admin-ui-security) for the full threat model, Docker socket hardening options, and an nginx mTLS example.

**Caddy reverse proxy (TLS + basic auth)** — a quick production-grade option.

First make sure the Admin UI is reachable **only** through the proxy — otherwise the
default `0.0.0.0` bind leaves port 3003 directly exposed, bypassing Caddy's TLS/auth.
Set `UVICORN_HOST=127.0.0.1` in `.env` (so it binds localhost, matching the
`reverse_proxy localhost:3003` below), or firewall port 3003 from everything except the
proxy. Then:

```text
# /etc/caddy/Caddyfile
admin.example.com {
    basicauth {
        # Generate hash: caddy hash-password --plaintext 'your-password'
        operator $2a$14$...bcrypt-hash-here...
    }
    reverse_proxy localhost:3003
}
```

```bash
# Install Caddy, then:
sudo caddy reload --config /etc/caddy/Caddyfile
```

**VPN alternative** — put the host on a WireGuard tunnel (`wg-quick up wg0`) and reach the
UI only over it. A plain `localhost` bind is *not* reachable from a remote WireGuard peer,
so do one of: bind the Admin UI to the host's WireGuard interface IP
(`UVICORN_HOST=<wg-interface-ip>`), run a local reverse proxy listening on that interface,
or SSH-forward port 3003 over the tunnel. Keep 3003 firewalled on all other interfaces.


### Path B: CLI Quickstart (Alternative)

**Command-line wizard** for terminal-based setup:

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk

./install.sh
agent setup
```

**Best for:** Headless servers, scripted deployments, CLI preference

> Note: `agent quickstart` and `agent init` are still available for backward compatibility, but `agent setup` is the recommended CLI wizard for v7.7.5.

---

### Path C: Manual Setup (Advanced Users)

**Traditional installer** with manual configuration:

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
./install.sh
```

The installer will:
1. Guide you through **3 baseline choices** (a fast-path subset):
   - **OpenAI Realtime** - Fastest (0.5-1.5s), requires OPENAI_API_KEY
   - **Deepgram Voice Agent** - Enterprise (1-2s), requires DEEPGRAM_API_KEY
   - **Local Hybrid** - Privacy-focused (3-7s), requires OPENAI_API_KEY + 8GB RAM
2. Validate ARI connection with your Asterisk server
3. Prompt for required API keys
4. Offer CLI tool installation
5. Start Docker containers automatically

**Best for:** Advanced users, custom configurations, specific requirements

If you want to use additional providers (e.g., Google Live, ElevenLabs) or switch between multiple golden configs, use the Admin UI Setup Wizard (Path A) or edit `config/ai-agent.yaml` directly.

Notes:
- The project ships **5 golden baseline configs** under `config/ai-agent.golden-*.yaml`.
- A **Fully Local** mode is also supported (100% on-premises), but requires stronger hardware for local LLM inference; see `docs/LOCAL_ONLY_SETUP.md` and `docs/HARDWARE_REQUIREMENTS.md`.

**Local note:** This project does **not** bundle models in images. For recommended local build/run profiles (including a smaller `local-core` build), see `docs/LOCAL_PROFILES.md`.

**Kroko note:** `INCLUDE_KROKO_EMBEDDED` is off by default to keep the `local_ai_server` image lighter. Enable it only if you need embedded Kroko (see `docs/LOCAL_PROFILES.md`).

**Container OS note:** `admin_ui` and `ai_engine` ship on Debian `bookworm` (Python `3.11`). `local_ai_server` ships on Debian `trixie` intentionally (for embedded Kroko glibc compatibility).

---

## Detailed Installation

For manual installation, custom configurations, or troubleshooting, continue below.

## 1. Prerequisites

Before you begin, ensure your system meets the following requirements:

- **Operating System**: Use maintained x86_64 Linux. See the [platform matrix](SUPPORTED_PLATFORMS.md) for Debian 12, Ubuntu 24.04 LTS, RHEL 9 and legacy FreePBX 16 compatibility.
- **Asterisk**: Version 18 or newer with the modules required by your transport. Prefer a maintained Asterisk release. FreePBX 17 on Debian 12 is the primary FreePBX target.
- **ARI (Asterisk REST Interface)**: Enabled and configured on your Asterisk server.
- **Docker**: Latest stable version of Docker and Docker Compose. Podman is community-supported (aliased as `docker`) but not officially tested.
- **Git**: Required to clone the project repository.
- **Network Access**: Your server must be able to make outbound connections to the internet for Docker image downloads and API access to AI providers.
- **Storage on FreePBX 17**: FreePBX 17 keeps Docker's containerd image store on the `/var` volume, which is 19 GiB by default. Before installing, run `df -h /var` and make sure there is room for the service images and later updates (up to 25 GiB for an update with all services; 17 GiB with the default CPU Local AI profile). If it is too small, [grow the filesystem that holds /var/lib](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib) first.

### Prerequisite checks

- Verify required Asterisk modules are loaded:

  ```bash
  asterisk -rx "module show like res_ari_applications"
  asterisk -rx "module show like app_audiosocket"
  ```

  Expected example output:

  ```
  Module                         Description                               Use Count  Status   Support Level
  res_ari_applications.so        RESTful API module - Stasis application   0          Running  core
  1 modules loaded

  Module                         Description                               Use Count  Status   Support Level
  app_audiosocket.so             AudioSocket Application                    20         Running  extended
  1 modules loaded
  ```

  If Asterisk < 18, on FreePBX Distro run:

  ```bash
  asterisk-switch-version   # aka asterisk-version-switch
  ```

  and select Asterisk 18+.

- Quick install Docker
  - Ubuntu:

    ```bash
    curl -fsSL https://get.docker.com | sudo sh
    sudo usermod -aG docker $USER && newgrp docker
    docker --version && docker compose version
    ```

- Debian (11/12):

    ```bash
    sudo apt-get update
    sudo apt-get install -y ca-certificates curl gnupg

    sudo install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    sudo chmod a+r /etc/apt/keyrings/docker.gpg

    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian $(. /etc/os-release && echo \"$VERSION_CODENAME\") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
    sudo apt-get update
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

    sudo usermod -aG docker $USER && newgrp docker
    docker --version && docker compose version
    ```

- RHEL 9 users should install Engine, Buildx and Compose v2 from the
  [Docker RHEL repository](https://docs.docker.com/engine/install/rhel/)
  before running the installer. The legacy RHEL-family auto-install path
  selects the CentOS repository. Confirm `docker compose version` and
  `docker buildx version` on the AVA host.

- CentOS/Rocky/Alma:

    ```bash
    sudo dnf -y install dnf-plugins-core
    sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
    sudo dnf install -y docker-ce docker-ce-cli containerd.io
    sudo systemctl enable --now docker
    docker --version && docker compose version
    ```

### External containerd update capacity (narrow native overlayfs support)

DockerRootDir may be on a different filesystem from containerd's image content,
overlay snapshots and metadata. AVA does not accept a manually supplied store path
or a saved free-space value. The supported external layout is a native rootful
Linux Docker/containerd pair, Docker's default builder, the live `overlayfs`
snapshotter, and all five verified content/blob/snapshot/metadata paths on the
same filesystem as `/var/lib/aava-update-storage`. Other layouts remain refused.

An administrator must first review the exact versioned `probe.py` being qualified
and set `STORAGE_PROBE` to that verified file's absolute path. Keep the same native
Docker daemon used by the installation; compare `docker info --format '{{.ID}} {{.DockerRootDir}}'` in the ordinary Docker user's shell and the root shell before
preparation. TCP, forwarded sockets, rootless daemons and unknown plugin roots are
not covered. Then run on that host:

```bash
sudo python3 "$STORAGE_PROBE" --prepare-external-storage
```

This explicit root preparation queries the actual listening containerd's live
plugin exports with `ctr --address SOCKET plugins ls -d`. It verifies native daemon
processes (including bounded systemd socket activation), boot/process/socket
identities and storage mount topology. It writes only a root-owned private empty
capacity marker in `/var/lib/aava-update-storage` and a private versioned evidence
file in DockerRootDir. It does not write into containerd-managed stores, change
operator-data permissions or global umask, restart services, build, pull or prune.
The evidence contains identities and paths, no credentials or cached capacity.

Repeat preparation after Docker/containerd restarts or relevant storage mount
changes. Also repeat it after any root-administrator store path change, including
symlink replacement, directory rename or store reconfiguration, even without a
restart. Keep that storage topology fixed between preparation and the update.
The helper deliberately does not mount image data stores: its runtime proof
rechecks the recorded relevant mount topology and private marker, not arbitrary
root-administrator directory edits. A fresh preparation must verify those paths
again before continuing. Replacing a listener or marker invalidates the evidence. Every
normal host/Web/updater preflight rechecks live identities and current available
bytes; a previous successful check does not authorize a later build. A normal
Docker-group host user can use the installed immutable Admin image as a bounded
helper, with the candidate probe injected, only after matching local boot/process
and exact checkout identity. The helper mounts only read-only identity files and
the empty marker, never control sockets, image data stores or a host-wide root/proc
mount. If any proof is unavailable, keep the installation unchanged and investigate
the refusal. Do not add an alternate path or disable the checks to proceed.

### Rootless Docker (best-effort)

If your host uses **rootless Docker**, the Admin UI needs the rootless socket mounted. Set `DOCKER_SOCK` before starting `admin_ui`:

```bash
export DOCKER_SOCK=/run/user/$(id -u)/docker.sock
COMPOSE_PROJECT_NAME=asterisk-ai-voice-agent ./scripts/compose-build.sh admin_ui &&
  "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent up -d --no-build --pull never --force-recreate admin_ui
```

`./preflight.sh` prints the exact command for your system when it detects rootless Docker.

## 2. Installation Steps

The installation is handled by an interactive script that will guide you through the process.

### Step 2.1: Clone the Repository

First, clone the project repository to a directory on your server.

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
```

### Step 2.2: Run the Installation Script

Execute the `install.sh` script. You will need to run it with `sudo` if your user does not have permissions to run Docker.

```bash
./install.sh
```

The script will perform the following actions:

1. **System Checks**: Verify that Docker is installed and running.
2. **Interactive Setup**: Launch a wizard to collect configuration details.

### Step 2.3: Interactive Setup Wizard

The wizard will prompt you for the following information.

#### AI Provider Selection

You will be asked to choose an AI provider.

- **[1] OpenAI Realtime**: Out-of-the-box realtime voice path (cloud).
- **[2] Deepgram Voice Agent**: Cloud STT/TTS with strong latency/quality.
- **[3] Local Hybrid**: Local STT/TTS + cloud LLM (audio stays local).

> **GPU users:** If you selected Local Hybrid (or plan to run Fully Local), and you have an NVIDIA GPU, build with the GPU compose overlay for dramatically faster inference (~10-30x). See **[LOCAL_ONLY_SETUP.md](LOCAL_ONLY_SETUP.md)** for full GPU setup including `docker-compose.gpu.yml`, nvidia-container-toolkit, and split-server topologies.

#### Provider Configuration

Based on your selection, you will need to provide API keys.

- **Deepgram API Key**: Required if you select the Deepgram provider.
- **OpenAI API Key**: Required if you select any OpenAI-based pipeline.

#### Asterisk ARI Configuration

You will need to provide the connection details for your Asterisk server's ARI.

- **Asterisk Host**: The hostname or IP address of your Asterisk server.
- **ARI Username**: The username for an ARI user.
- **ARI Password**: The password for the ARI user.

### What You'll Need (at a glance)

- A Linux server with Docker + Docker Compose
- Asterisk 18+ or FreePBX 15+ with ARI enabled
- API keys for your chosen provider (optional): `OPENAI_API_KEY`, `DEEPGRAM_API_KEY`

### Step 2.4: Configuration File Generation

After you complete the wizard, the script will create a `.env` file in the project root with all your settings. You can manually edit this file later if you need to make changes.

### Step 2.5: Start the Service

Once the configuration is complete, the script will prompt you to build and start the Docker container. You can also do this manually.

```bash
COMPOSE_PROJECT_NAME=asterisk-ai-voice-agent ./scripts/compose-build.sh ai_engine admin_ui &&
  "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent up -d --no-build --pull never ai_engine admin_ui
```

> IMPORTANT: First startup time (local models)
>
> If you selected a Local or Hybrid workflow, the `local_ai_server` may take 15–20 minutes on first startup to load LLM/TTS models depending on your CPU, RAM, and disk speed. This is expected and readiness may show degraded until models have fully loaded. Monitor with:
>
> ```bash
> docker compose -p asterisk-ai-voice-agent logs -f local_ai_server
> ```
>
> Subsequent restarts are typically much faster due to OS page cache. If startup is too slow for your hardware, consider using MEDIUM or LIGHT tier models and update the `.env` model paths accordingly.
>
For selected Local/Hybrid installations, build and start Local AI separately.
Use the same GPU overlay for both steps when GPU acceleration is configured:

```bash
./scripts/compose-build.sh -p asterisk-ai-voice-agent -f docker-compose.yml -f docker-compose.gpu.yml local_ai_server &&
  "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent -f docker-compose.yml -f docker-compose.gpu.yml up -d --no-build --pull never local_ai_server
```

For CPU-only Local AI, omit both `-f` flags from both commands and leave
`LOCAL_LLM_GPU_LAYERS` unset or set it to `0`. For CUDA acceleration, use the GPU
overlay above and set `LOCAL_LLM_GPU_LAYERS=-1` in `.env`. See
[Local AI setup](LOCAL_ONLY_SETUP.md) for backend selection and model requirements.

> **Runtime mode:** `local_ai_server` auto-selects runtime based on GPU availability:
> - `GPU_AVAILABLE=true` → `full` mode (STT + LLM + TTS preloaded)
> - `GPU_AVAILABLE=false` → `minimal` mode (STT + TTS only; LLM loaded on demand)
> Override with `LOCAL_AI_MODE=full` or `LOCAL_AI_MODE=minimal` in `.env`.

## 3. Verifying the Installation

After starting the service, you can check that it is running correctly.

### Check Docker Container Status

```bash
docker compose -p asterisk-ai-voice-agent ps
```

You should see the `ai_engine` container running, and `local_ai_server` if your selected configuration requires local STT/LLM/TTS.

## First Successful Call (Canonical Checklist)

This section is designed to remove ambiguity between “containers started” and a **working phone call**.

### 1) Confirm engine health

```bash
curl http://localhost:15000/health
```

Expected: `{"status":"healthy"}`

### 2) Confirm ARI connectivity

In `ai_engine` logs, look for indicators that ARI is reachable and authenticated.

```bash
docker compose -p asterisk-ai-voice-agent logs -f ai_engine
```

If ARI is not reachable, verify `.env` values and that Asterisk ARI is enabled:
- `ASTERISK_HOST`
- `ASTERISK_ARI_USERNAME`
- `ASTERISK_ARI_PASSWORD`

### 3) Choose transport using the validated compatibility matrix

Transport selection depends on your chosen provider mode and playback method.

Use the validated combinations in:
- **[Transport & Playback Mode Compatibility Guide](Transport-Mode-Compatibility.md)**

### 4) Configure Asterisk dialplan and reload

Add the minimal Stasis dialplan in **[5. Configure Asterisk Dialplan](#5-configure-asterisk-dialplan)** below, then reload your dialplan:

```bash
asterisk -rx "dialplan reload"
```

### 5) Place a test call and verify expected outcomes

Expected outcomes:
- You hear a greeting.
- The call appears in **Admin UI → Call History** (if enabled in your config/release).
- `ai_engine` logs show the call entering Stasis and starting the configured transport.

If you get “greeting only” or “no audio”, jump to:
- **[Transport Compatibility](Transport-Mode-Compatibility.md)**
- **[Troubleshooting Guide](TROUBLESHOOTING_GUIDE.md)**

### Check Container Logs

```bash
docker compose -p asterisk-ai-voice-agent logs -f ai_engine
```

Look for a message indicating a successful connection to Asterisk ARI and that the engine is ready to start the selected transport.

For transport-specific expectations (AudioSocket vs ExternalMedia RTP), see:
- **[Transport & Playback Mode Compatibility Guide](Transport-Mode-Compatibility.md)**

### 5. Configure Asterisk Dialplan

The engine uses **ARI-based architecture** - the dialplan just hands calls to Stasis. The engine manages audio transport internally.

**Minimal Dialplan** (works for all supported modes):

Add to `/etc/asterisk/extensions_custom.conf`:

```asterisk
[from-ai-agent]
exten => s,1,NoOp(Asterisk AI Voice Agent)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()
```

**Optional: Provider Override via Channel Variables**:

```asterisk
[from-ai-agent-support]
exten => s,1,NoOp(AI Agent - Customer Support)
 same => n,Set(AI_PROVIDER=deepgram)
 same => n,Set(AI_AGENT=support)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()

[from-ai-agent-openai]
exten => s,1,NoOp(AI Agent - OpenAI Realtime)
 same => n,Set(AI_PROVIDER=openai_realtime)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()
```

**Important:** Do NOT use `AudioSocket()` in the dialplan. The engine originates AudioSocket channels via ARI automatically.

**How It Works:**
1. Call enters `Stasis(asterisk-ai-voice-agent)`
2. Engine receives StasisStart event via ARI
3. Engine starts the configured transport and playback mode for that call
4. Engine bridges the transport channel with the caller
5. Two-way audio flows automatically

For validated transport/playback combinations, see:
- **[Transport & Playback Mode Compatibility Guide](Transport-Mode-Compatibility.md)**

After adding the dialplan, reload Asterisk configuration:

```bash
asterisk -rx "dialplan reload"
```

## 4. Troubleshooting

- **Cannot connect to ARI**:
  - Verify that your Asterisk `host`, `username`, and `password` are correct in the `.env` file.
  - Ensure that the ARI port (usually 8088) is accessible from the Docker container.
  - Check your `ari.conf` and `http.conf` in Asterisk.
- **AI does not respond**:
  - Check that your API keys in the `.env` file are correct.
- **Audio Quality Issues**:
  - Confirm AudioSocket is connected (see Asterisk CLI and `ai_engine` logs).
  - Use a tmpfs/SSD for the media volume (default: `./asterisk_media` on host, mounted as `/mnt/asterisk_media` in `ai_engine`) to minimize I/O latency for file-based playback.
  - Verify you are not appending file extensions to ARI `sound:` URIs (Asterisk will add them automatically).

- **No host Python 3 installed (scripts/Makefile)**:
  - The Makefile auto-falls back to running helper scripts inside the `ai_engine` container. You'll see a hint when it does.
  - Check your environment:

        ```bash
        make check-python
        ```

  - Run helpers directly in the container if desired:

        ```bash
        docker compose -p asterisk-ai-voice-agent exec -T ai_engine python /app/scripts/validate_externalmedia_config.py
        docker compose -p asterisk-ai-voice-agent exec -T ai_engine python /app/scripts/test_externalmedia_call.py
        docker compose -p asterisk-ai-voice-agent exec -T ai_engine python /app/scripts/monitor_externalmedia.py
        docker compose -p asterisk-ai-voice-agent exec -T ai_engine python /app/scripts/capture_test_logs.py --duration 40
        docker compose -p asterisk-ai-voice-agent exec -T ai_engine python /app/scripts/analyze_logs.py /app/logs/latest.json
        ```

- **Container crashes with NumPy X86_V2 CPU error**:

  If containers fail to start with an error like:

  ```text
  RuntimeError: NumPy was built with baseline optimizations:
  (X86_V2) but your machine doesn't support:
  (X86_V2).
  ```

  This means your CPU lacks SSE4.1/SSE4.2 instructions required by NumPy 2.x. This commonly occurs on:
  - Older KVM/QEMU virtual machines with "Common KVM processor"
  - Pre-2013 physical CPUs
  - Some cloud VPS instances with legacy CPU emulation

  **Fix**: Pin NumPy to version 1.x (compatible with older CPUs).
  The example below assumes the engine is intended to run and recreates it.
  First stop new call admissions using your PBX's existing routing controls and
  drain active calls. Verify that no calls remain on every affected host; if
  call state cannot be verified, restore visibility before continuing. Direct
  Docker commands lack the updater's call-safety guard and must not bypass
  call-safety, revision, or database-mapping refusals.
  If the engine is intentionally stopped, leave it
  out of the startup command; use the Admin UI-only recovery recipe instead.


  ```bash
  cd /path/to/AVA-AI-Voice-Agent-for-Asterisk

  # Select the same Compose mode for both commands (Bash).
  if [ -n "${AAVA_COMPOSE_BIN:-}" ]; then
    AAVA_COMPOSE=("$AAVA_COMPOSE_BIN")
  elif docker compose version >/dev/null 2>&1; then
    export AAVA_COMPOSE_BIN=""
    AAVA_COMPOSE=(docker compose)
  else
    export AAVA_COMPOSE_BIN=docker-compose
    AAVA_COMPOSE=(docker-compose)
  fi

  # Fix ai_engine requirements
  sed -i 's/numpy>=1.24.0/numpy>=1.24.0,<2.0/g' requirements.txt

  # Fix admin_ui requirements
  sed -i 's/numpy>=1.24.0/numpy>=1.24.0,<2.0/g' admin_ui/backend/requirements.txt

  # Use direct Compose/Bake so older helpers also retain --no-cache.
  ( set -o pipefail
    export BUILDX_BUILDER="${BUILDX_BUILDER:-default}"
    "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent build --no-cache --print ai_engine admin_ui |
      docker buildx bake --file - --allow=network.host --load ai_engine admin_ui
  ) && "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent up -d --no-build --pull never --force-recreate ai_engine admin_ui
  ```

  **Verify your CPU supports X86_V2** (optional diagnostic):

  ```bash
  grep -E 'sse4_1|sse4_2' /proc/cpuinfo
  ```

  If no output, your CPU lacks the required instructions and the fix above is needed.

For more advanced troubleshooting, refer to the project's main `README.md` or open an issue in the repository.
