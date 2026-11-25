# Operator Migration: Contexts to Agents

For an existing installation moving to 8.0, start with [Upgrade to AVA 8.0](UPGRADE_8.md).

v7.4 removes Contexts from product navigation and runtime routing. Agents stored in
`data/operator/agents.db` are the source of truth for call personas, providers,
prompts, voices, and per-Agent tool access.

See [AGENTS.md](AGENTS.md) for day-to-day Agent configuration and
[INSTALLATION.md](INSTALLATION.md#upgrade-to-v775-existing-checkout) for the complete
upgrade procedure.

## Before the first v7.4 start

Back up these files while the old release is still healthy:

- `data/operator/agents.db` when it already exists;
- `data/call_history.db`;
- `.env`, `config/ai-agent.yaml`, `config/ai-agent.local.yaml`, and `config/users.json`;
- `config/contexts/`; and
- any external secrets or media used by the deployment.

Also record `git status --short` and preserve intentional source changes. The v7.4
updater takes its own snapshots, but those do not replace an independent backup.

## One-time compatibility import

The **AI Engine**, not the Admin UI, owns the startup safety gate. Before it accepts
calls, it merges the legacy YAML Contexts and then:

1. acquires a same-directory migration lock;
2. checks whether `agents.db` already contains Agent rows;
3. validates every legacy Context, including its tool policy;
4. creates a temporary database and imports all rows in one transaction;
5. runs SQLite `integrity_check`; and
6. atomically replaces the empty target database.

A populated Agent store always wins and is never overwritten or reseeded. If any
Context is malformed, the entire import fails and the engine does not start serving
calls. This prevents a partially migrated routing configuration.

The legacy Context named `default` becomes the default Agent. If there is no Context
with that name, the first imported Agent becomes default. Fresh systems with no legacy
Contexts are seeded through the setup flow with Receptionist, Sales, and Support;
existing systems are not given those defaults.

The tracked `demo_project_expert` Context shipped by older releases was sample data,
not operator configuration. v7.4 removes it and ignores an unchanged copy restored
from an upgrade backup so it cannot become the default Agent or suppress the starter
set. If you intentionally customized and use that demo, rename it before upgrading;
the renamed Context migrates normally.

## Tool policy conversion

Legacy Context `tool_overrides` are normalized into the Agent's resource policy. After
migration, review each Agent under **Agents → Edit → Tool Access**:

| Tool family | Inventory location | Agent policy |
|---|---|---|
| Transfers | Tools → transfer destinations | inherit, selected destination keys, or deny |
| Google Calendar | Tools → Google calendars | inherit, selected calendar keys, or deny |
| Microsoft Calendar | Tools → Microsoft accounts/calendars | inherit, selected account/calendar keys, or deny |
| Voicemail | Tools → voicemail destinations | inherit, selected mailbox keys, or deny |

Legacy single-calendar/account values and `tools.leave_voicemail.extension` remain
available as a compatible `default` resource. Empty or stale selected lists fail closed.
Global disabled settings always win over an Agent policy.

## Dialplan transition

Use the Agent slug shown in the Agents UI:

```asterisk
same => n,Set(AI_AGENT=receptionist)
same => n,Stasis(asterisk-ai-voice-agent)
```

`AI_CONTEXT` remains only as a deprecated compatibility selector for existing
dialplans. It first attempts a unique display-name match and then a slug match. Replace
it during normal PBX maintenance; do not add it to new examples or deployments.

## Legacy import report and YAML drift

The advanced **Agents → legacy Context import report** compares current legacy YAML
with the stored import baseline. It can:

- **Import YAML changes** by validating and upserting matching Agents; or
- **Acknowledge** the change while keeping the database as-is.

This page is a migration/recovery aid, not a second live configuration system. Editing
legacy Context YAML does not change a running call and is not the normal way to manage
v7.4 Agents. Make routine changes in the Agents UI/API and keep `agents.db` backed up.

## Disaster-recovery export

To create a readable recovery copy of the Agent store:

```bash
docker compose -p asterisk-ai-voice-agent exec -T admin_ui \
  python -m export_agents_yaml > agents-recovered.yaml
```

The export writes a legacy-compatible `contexts:` block and redacts credential-bearing
fields by default. Use `--include-secrets` only for a protected recovery copy that
needs the original values. Prompts, greetings and notes remain in the export unless
the URL-password scan flags the field. Review free-form text for credentials
before sharing a diagnostic copy. Restoring `agents.db` is the preferred
v7.4 recovery method.

## Rollback boundaries

Do **not** delete `agents.db` as a generic rollback step. With v7.4 code still running,
legacy Contexts may be imported again into an empty store; with no valid import source,
Agent routing fails closed.

To restore v7.4 Agent data:

1. Stop `ai_engine` and `admin_ui`.
2. Copy the failed database aside for diagnosis.
3. Restore the matching backed-up `data/operator/agents.db` with its ownership and mode.
4. Start `admin_ui` and inspect the Agent list, then start `ai_engine` and run `agent check`.
5. Place a test call before returning the system to service.

The Admin UI update rollback restores application code and operator configuration from
`.agent/update-backups/`; it deliberately does not rewrite the live Agent or Call History
databases. Returning all the way to a pre-v7.4 YAML runtime therefore requires both the
older application release and its matching pre-v7.4 configuration. Preserve the v7.4
databases separately so a later forward upgrade can recover them.

### Choosing a rollback run

For an update started by 8.0, use **Rollback** on the newest eligible run only when AVA offers it. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade. AVA checks the backup's saved version again before restoring anything. After a re-upgrade, an older backup may be refused; keep it and [get upgrade help](../README.md#community-and-support) with its job ID. Missing verification details do not prove that a backup moved. If the newest run has no Rollback action, [get upgrade help](../README.md#community-and-support) rather than choosing an older backup or changing the recorded source.

For the first historical 7.x rollback, use the independently verified recovery copy outside the installation with `ava-restore-7x.sh --install ABS --backup ABS --dry-run`; replace both absolute paths and follow the linked script procedure. Only reviewed `--apply` with interactive confirmation performs the restore. A failure before checkout leaves the old Admin and runner in place, with no immutable rollback guard. The updater does not implement offline-bundle verification. Follow the numbered [verified restore steps](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade): verify `git rev-parse HEAD` independently after each apply/failure/rollback/re-upgrade, compare actual running images, and then check effective configuration and preserved Agent/History/account state. Keep calls stopped until recovery and the approved phone-route check pass; review any newer data before restoring a historical database snapshot.

## Post-migration verification

1. Confirm the expected Agent count, display names/slugs, default, and active states.
2. Compare prompts, provider/pipeline selections, voices, greetings, and extensions.
3. Review resource access for transfer, both calendars, and voicemail.
4. Place a call using `AI_AGENT` and exercise one allowed tool.
5. Confirm the canonical tool name and result appear in Call History.
6. Review recent AI Engine logs for migration, lookup, or tool-policy errors.

## Related documentation

- [Agents](AGENTS.md)
- [Configuration Reference](Configuration-Reference.md)
- [Tools Setup Guide](../admin_ui/Tools_Setup_Guide.md)
- [v7.4 migration notes](MIGRATION.md#v73x-to-v740)

## Named accounts and service credentials

The existing administrator continues to sign in from the host's users.json, and existing recovery sessions continue to work. Use **System → Users & Roles** for named administrators and viewers. A password reset or disabling an account invalidates its existing sessions. Changes to capability grants take effect on the next request. The recovery login cannot be linked to chat. Calling from chat requires an explicit grant to a named account.

Compose creates the private `admin_state` volume on the first install or update to 8.0. Admin mounts it at `/var/lib/ava-admin`. It belongs to the container's `appuser` (UID 1000) with mode 0700. Keep this named volume across container replacement and rollback. `agent check`, preflight and the Admin platform checks report whether it is writable. On a direct installation, set `AAVA_ADMIN_STATE_DIR` to an existing absolute private directory with the same ownership and mode before starting Admin. Direct installations without this setting use their existing locations.

On the first private-volume start, Admin verifies the old SQLite files, incorporates committed WAL pages, and copies the journal, key, gap markers, backup-recovery metadata and login origins before retiring the old files. If the previous Admin still holds a database open, stop that instance and retry. If it reports an unfinished backup import, resolve that import using the previous Admin first. A conflict between a private and a legacy journal needs inspection of both copies. Repeating a completed migration preserves the private history. If a 7.x rollback learned new successful login origins, the next 8.0 start combines the two caches.

The first 8.0 startup migrates the revision journal and its installation key together, and moves the login-origin database. The recovery login remains in `config/users.json`. On rollback, 7.x uses this recovery login and has no access to named accounts created in 8.0. Returning to 8.0 with the same volume restores access to them.

Protected Admin backup exports include named accounts and API token records with their hashes. Service credentials are reissued on restore. A full host disaster-recovery snapshot should capture the stopped Admin volume, `config/users.json`, the deployment configuration and data together. Restore only to the intended installation. Restoring an older snapshot also restores the account, grant and API token revocation state at the time of that snapshot. Review and revoke credentials again if access changed afterward.

A configuration ZIP excludes the proposal journal. Pending Ask AVA drafts survive a restart or full recovery with the same private journal and installation key. Moving only the journal to another installation, or recovering a lost journal key, supersedes the old pending drafts. Unverified pending drafts from pre-release builds also become superseded. Existing decisions remain in history. Request a new draft to review the change against the current configuration.

The Admin backend reads its private assistant credential. Chat uses a separately mounted bot public key and a signed message or link-redemption request. Core resolves the acting account from the linked external chat identity. Earlier gateway bearer credentials have been retired. The Admin process requires the dedicated bot peer address in `AVA_CHAT_BOT_PEER_IP` and read-only access to `/run/ava-chat-public/bot.pub`. An absent peer or trust file keeps chat unavailable while other Admin features continue. The Admin volume contains password hashes, token hashes, private service files and journal material. Keep the full volume accessible only to Admin and the trusted host backup operator.

The local speech API continues to use its existing speech credential. Engine status publications continue to use the configured push credential. The release adds scoped API tokens for the documented reads under `/api/v1/`.

### Engine pairing for privileged Admin requests

The target 8.0 CLI rebuilds the running Admin and engine together and applies their Compose mounts on the first upgrade that introduces engine signing. The Web updater does this when it uses the target release image or builds its updater from the target branch. The ordinary active-call and interrupted-update checks still apply. A plan using `--rebuild=none` must be rerun with `--rebuild=auto`. Later updates keep the normal Admin inclusion preference.

The 7.7.4 Stable Web updater can reuse a cached 7.7.4 updater. Its **Update UI too** checkbox starts selected. Clearing it allows a cached updater to skip Admin during this transition. The 7.7.4 update API also skips Admin when its caller omits the option. Use the published target CLI when upgrading through either of those paths.

Compose gives Admin read-write access to the named `engine_trust` volume at `/var/lib/ava-engine-trust` and the engine read-only access. On a new volume both images supply the directory owned by UID 1000 with mode 0755, regardless of startup order. Admin publishes `admin.pub` there with mode 0644 and keeps `admin-engine.key` in its separate private state with mode 0600. On a native install, configure the private Admin state directory and provision the trust directory with the same permissions. Grant the engine only read access to the public file.

Ask AVA model answers and typed Agent tests require Admin and engine on the same host with a loopback engine URL (for example, `http://127.0.0.1:15000`). A split-host configuration can still display stored call evidence. The drawer, typed-test dialog, and connection check explain the restriction.

If an empty writable trust volume replaces a lost one, restart Admin to republish the public key from its surviving private key. A conflicting public key or unexpected volume contents require investigation and explicit repair.

Run `agent check` or open **System → Docker** for pairing status. If the engine is unpaired, check the volume mounts and permissions, then choose **Re-pair engine**. Re-pairing replaces the key and invalidates requests signed with the old key immediately. The Admin configuration ZIP excludes the private signing key. Fresh paired installations generate their own key. When Docker inspection is unavailable, the check reports that it could not verify mount permissions.

[Check the Admin and engine trust mounts and restore pairing](engine-pairing.md).

Call AVA also requires the engine and Admin to share the host loopback interface. The updater brings both services forward when the phone pairing volumes are introduced. The engine creates its own signing key on its private volume and publishes the public key to the phone trust volume. Admin mounts that trust volume read-only. If **Asterisk → Call AVA** shows **not paired**, check the permissions and mounts and then use the phone re-pair action from an administrator session. Repair requires verified mounts and a working Admin-to-engine pairing. Split-host installations can continue to use other features.


### Agent file import clients

Inspect the JSON document with `POST /api/agents/import/inspect`. After reviewing the proposed identity, settings and missing tools, submit the same document to `POST /api/agents/import` with the quoted inspection `ETag` as `If-Match`. The server returns HTTP 428 for an absent header and HTTP 412 if the review has changed. Inspect the document again before retrying. The Agent editor sends the header automatically.


### Before starting an update

8.0 browser updates and rollback require Docker 23 or later and refuse an older or unverified version. **The installed 7.x updater may start without this check.** For the 7.7.5 → 8.0 upgrade, follow [Upgrade Docker first](UPGRADE_8.md#if-docker-is-older-than-23), then verify the server reports 23 or later. Do not assume a CLI self-update makes an already-started 7.x job guarded.

Open **System → Updates** and review the preview before confirming. AVA checks available disk space, memory and swap, the Docker build tools, and whether both updater processes can write their job files. A preview is an estimate: successful measurements may be reused for less than 60 seconds, and AVA checks again before starting work. A passed preview does not reserve space or prove that calls will work after the update.

On the installation's Docker host, `agent update --plan` shows the proposed update. With a current CLI and Python 3, `agent update-preflight --services ai_engine,admin_ui` checks that example component set without changing source or images. Use the components selected by your preview; add `local_ai_server` only if selected. An older CLI may not provide this command. If a check fails, follow its instructions before trying again; do not delete recovery images or bypass the check. See [Understanding the update capacity check](UPDATER_PREFLIGHT.md).

### Cancelling an interrupted update

Open **System → Updates → Recent Runs → Follow job** and check the job ID. Select **Cancel this update and allow rollback** only for the interrupted job you intend to cancel. AVA does not kill a working updater: it must prove that this job has stopped, that no other updater is working, and that it is checking the correct Docker server. A job marked **Starting** must also have been quiet for at least 10 minutes. Unreachable Docker, a container that could restart, recent activity or an uncertain check blocks cancellation. Restore access or wait, then reopen the same job; leave its locks and files in place.

After confirmation, refresh that job and look for **Cancelled**. If the response was lost, follow the same job to see what was saved rather than starting another update. Cancellation keeps the backups but does not restore anything. For a job started by 8.0, review **Rollback** separately on the update that made the backup; **do not press it on the first job started on 7.x**; an update that never started may have no backup of its own. For refusals and host-side checks, see [Interrupted updates](UPDATER_RECOVERY.md).

### Failed builds and unhealthy replacement services

Before using the recovery tools, run them inside tmux or screen in the original root/rootless Docker shell. Follow the [complete backup and restore procedure](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading), including the fresh backup's restore dry run while still on 7.7.5, saved `operator-summary.json` and `--check-restored` comparison. A Docker package upgrade requires a fresh verified backup afterwards. Copy and save the tool's exact host command, including any generated restored-volume override. The restored 7.7.5 Admin can drop custom overrides on failed engine readiness; use that host command until back on 8.0. A login created only on 8.0 will not work after restoring the older accounts.

**First job started on 7.7.5:** that page has no **Retry the build** or **Review a normal update**. Confirm the job has a terminal status and no matching updater container or lock holder remains using [the stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused), then repair the resource/build error named in its log, then start the same selected update again through its normal preview and confirmation. If the runtime is uncertain, use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade). **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade. The numbered retry/review steps below describe jobs started by 8.0.

1. Open the failed run and its update log. “New containers started, but a service was unhealthy” means AVA confirmed that new containers used new images and Docker reported a health failure. “The replacement runtime could not be verified” means AVA could not confirm what is running. Neither message proves that calls are ready.
2. Use **Retry the build** only when Updates offers it. AVA checks that this is still the same failed update, the source and saved update record have not changed, and the existing services are healthy and unchanged. It checks the selected version, active calls and available resources again. After three failed retries of the same update, investigate the build error before proceeding. Running `agent update --plan` starts a new review; it does not force the offered retry to continue.
3. For unhealthy services, or when AVA cannot confirm what is running, inspect the service health and log on the Docker host. **Review a normal update** opens a new preview and repeats the permission, version, active-call and resource checks. It does not start an update or resume the failed build. Wait until you know the previous updater has stopped and what is running before starting another update.
4. For a job started by 8.0, use **Rollback** only when offered for a run whose saved recovery source AVA has verified. **Do not use the first 7.x job’s Rollback button.** Otherwise, keep the log and backup details and [get upgrade help](../README.md#community-and-support) to follow the [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade). Do not delete images needed by running services or rollback, change the saved recovery version, or remove updater locks.
