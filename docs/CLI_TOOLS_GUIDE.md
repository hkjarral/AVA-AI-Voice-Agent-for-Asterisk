# Agent CLI Tools Guide

For the 7.x to 8.0 upgrade, after publication use `agent update --ref v8.0.3` after reviewing the plan on 7.7.7 and completing [Prepare for 8.0](UPGRADE_8.md). Older source releases must reach 7.7.7 first.

Operator reference for the `agent` command for Asterisk AI Voice Agent v8.0.3.

Run commands from the repository root on the Docker Compose host. Global flags are `--verbose` and `--no-color`.

## Primary commands

| Command | Purpose |
|---|---|
| `agent setup` | Configure ARI, transport, and the active provider or pipeline |
| `agent check` | Generate a shareable system-health report |
| `agent rca` | Analyze a completed call using persisted Call History and logs |
| `agent config validate` | Validate provider, pipeline, model, transport, and audio settings |
| `agent dialplan` | Generate an `AI_AGENT` dialplan snippet |
| `agent prepare-8` | Check the installation and selected 8.0 release without updating |
| `agent update` | Plan or apply a safe repository update |
| `agent version` | Print CLI version and build information |

## Installation

The normal project installer includes the CLI. To install only a released binary on Linux or macOS:

```bash
curl -sSL https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/main/scripts/install-cli.sh | bash
agent version
```

## Setup

```bash
agent setup
```

The wizard reads both `config/ai-agent.yaml` and `config/ai-agent.local.yaml`, discovers the providers and pipelines actually defined by the installation, writes secrets to `.env`, and writes operator selections to `config/ai-agent.local.yaml`. Switching from a pipeline to a full-agent provider explicitly clears `active_pipeline` so the old route cannot remain active.

List available targets without changing configuration:

```bash
agent setup --list-targets
```

After an interactive setup, the CLI runs `agent check`.

## System diagnostics

```bash
agent check
agent check --json
agent check --fix
```

For a web updater startup problem, run `agent doctor` from the installation
checkout on the host. The startup probe checks the local Docker socket, the
Admin Compose service and its mounted checkout. An unverified target or
remote Docker context skips the probe.
This runs local diagnostics even with an Admin session. It also starts a temporary
resource-limited container on the default Docker bridge using an installed updater
image and `/bin/true`. It pulls no image, mounts no installation files or Docker
socket and makes no network repairs. A missing image skips this probe. A warning
does not establish a voice outage. The separate **Check updates** step still
needs access to Git and the update source. Routine `agent check` and post-update
checks do not run this startup probe.

When a preview reports **Insufficient update storage**, check the named filesystem. On FreePBX 17 the containerd store may be on a different filesystem from the Docker data root. Compare the same target with `agent update --plan --ref <target>` as the installation owner, review [storage allowances](BUILD_TROUBLESHOOTING.md#update-storage-capacity), then refresh the preview. Keep existing service images and backups.

**Updates → Jobs** combines web jobs and host CLI results. Starting with the
updated CLI, direct patch runs that finish after creating a backup write a small
result to `.ava-update-history/cli-*.json`. A failed post-update check stays failed
even after manual repair. Skipped checks are marked separately. Older or
interrupted runs may lack a result. The directory contains only non-secret job
metadata. These records provide no rollback authority and have a separate
display limit so older web recovery actions stay visible.
Private backups must be verified separately. An older job date does not date the
running build.

The standard report checks Docker and Compose, `ai_engine`, mounts and networking, ARI reachability and app registration, transport alignment, configuration, and best-effort DNS/internet reachability.

Exit codes:

- `0`: all checks passed
- `1`: non-critical warnings
- `2`: critical failure

`agent check --fix` snapshots the current configuration, attempts recovery from the latest usable update or per-file backup, restarts core services, and runs the report again. It cannot be combined with `--json`.

### Local AI Server round trip

```bash
agent check --local
agent check --local --json
agent check --remote 10.0.0.50
```

This verifies the WebSocket connection, loaded STT/LLM/TTS models, runtime configuration, GPU status, real LLM generation, Piper TTS synthesis, and a Faster-Whisper STT round trip. If the host does not have the Python `websockets` package, local mode runs the probe inside `local_ai_server`. The scripts remain compatible with Python 3.6 operator hosts.

## Post-call RCA

```bash
# Most recent call
agent rca

# Specific call: positional and flag forms are equivalent
agent rca 1781929321.74
agent rca --call 1781929321.74

# Deterministic evidence only (recommended for automation)
agent rca --call 1781929321.74 --no-llm --json

# Force an LLM interpretation after deterministic analysis
agent rca --call 1781929321.74 --llm
```

RCA combines two evidence sources:

- Call History supplies the canonical provider or pipeline, context, outcome, duration, turn count, turn latency, routing method, and codec-alignment result.
- Call-scoped logs supply transport, streaming segments, byte ratios, underflows, VAD/gating evidence, format alignment, and tool execution.

This prevents unrelated provider names elsewhere in the container logs from selecting the wrong baseline. A successful pipeline call is identified by its persisted `pipeline_name`, even when the provider field is `pipeline`.

Interpretation notes:

- Delivery drift compares encoded duration with wall time. Pauses, barge-in, synthesis, and queue waits can make it non-zero, so drift alone does not fail a call or trigger LLM diagnosis.
- Modular pipeline wall time is not treated as provider streaming drift.
- Very short or empty segments are ignored for drift assessment.
- Underflows are evaluated as a percentage of estimated 20 ms audio frames; isolated events are informational below the alert threshold.
- Recommendations use the observed runtime configuration instead of assuming fixed jitter-buffer values.

`--llm` and `--no-llm` are mutually exclusive. `--local` cannot be combined with a call ID or either LLM flag.

### Local-call report

```bash
agent rca --local
agent rca --local --json
```

This selects the newest persisted local or modular-pipeline call by `start_time`, then reports hardware, loaded models, call outcome and latency, call-filtered local logs, and tool executions for that call. The text form is suitable for the Community Test Matrix.

## Configuration validation

```bash
agent config validate
agent config validate --file config/ai-agent.yaml
agent config validate --strict
agent config validate --fix
```

Validation accepts `default_provider` targets that refer to either a full provider or a configured pipeline. It understands dynamically named providers, current realtime/Deepgram models, and intentional input/output sample-rate differences. `--strict` treats warnings as errors. Auto-fix is deliberately limited; use `agent check --fix` for backup-based recovery.

## Dialplan generation

Use an existing active Agent slug. Omitting `--agent` leaves `AI_AGENT` unset so
the database default is selected; it does not assume a literal `default` Agent.
The Stasis name comes from base + local YAML; `--app-name` explicitly overrides it.
Run from the project root. Provider overrides are opt-in and must use exact instance
or pipeline names. `agent setup` prints the effective Stasis handoff and test steps,
but does not provision an Agent database: create/select an active Agent in Admin UI
(or complete the legacy import) before calling. See [First successful call](FIRST_CALL.md).


```bash
# Select an operator-managed agent; use its configured target
agent dialplan --agent receptionist

# Add an optional per-call provider or pipeline override
agent dialplan --agent sales --provider local_hybrid

# Change only the printed destination-file instruction
agent dialplan --file /etc/asterisk/extensions_custom.conf
```

Generated snippets set `AI_AGENT`. `AI_PROVIDER` is emitted only when `--provider` is supplied, so the selected agent's configured target remains authoritative by default. The command prints a snippet; it does not edit Asterisk files.

## Prepare for 8.0

Install 7.7.7 first. From the AVA repository root on its Docker host, run:

```bash
agent prepare-8
agent prepare-8 --ref v8.0.3 --json
```

The default ref is `v8.0.3`; a missing/unready release reports **AVA 8.0 is not
available yet.** `--json` emits the bounded report; the normal output summarizes
Server, File ownership, Admin accounts, Agents/settings, Calls, Recovery backup
and AVA 8.0 release. Ready/Needs action/Not checked correspond to the page’s
underlying observations. This command does not migrate data, create a required
`--record` step or start a backup. It checks its executing CLI version against
the target minimum; update `agent` to the version named by a refusal first.

`agent update` refreshes preparation before a major update and saves a short-lived
record for the exact source and target. `--own-backup` acknowledges an operator
backup as **Your own backup (not verified by AVA)**; it never makes that copy verified.

`--skip-prepare` skips only the check that AVA 8.0 is published and ready for this
server. All other checks still apply, including account/configuration readiness,
admission, source, calls, ownership and storage. The unsupported skip is recorded.
An active-call override is not accepted for a major update, even if a previous
7.x command used it. See [Prepare for 8.0](PREPARE_FOR_8.md) for backups, expiry,
recovery and the seven operator checks.

## Safe updates

These commands assume the 7.7.7 CLI is already installed. For the first hop from
7.7.5 or older, use the [target-versioned recovery bootstrap](UPGRADE_7_7_6.md#source-775-cli-fallback)
so the selected CLI supplies Admin’s preparation identity. Do not use the old CLI alone.

Preview an update before applying it:

```bash
agent update --plan
agent update --plan --plan-json --ref main
```

Apply an update only after reviewing the plan and the selected local-file policy. The examples below list alternatives, not a sequence to run:

```bash
agent update
agent update --ref v7.7.7   # Only after this tag/artifacts are published
agent update --checkout --ref main
agent update --rebuild auto
agent update --rebuild none
agent update --rebuild all
agent update --force-recreate
agent update --skip-check
agent update --no-stash
agent update --stash-untracked
agent update --backup-id before-upgrade
agent update --self-update=false
```

**Do not use `--rebuild none` or `--skip-check` for a normal upgrade or to bypass a refusal.** The former can leave running containers on old code; the latter omits the normal check. They are only for a separately reviewed manual recovery with independent runtime and call-safety verification. `--no-stash` disables automatic saving of tracked edits; `--stash-untracked` adds untracked files but still excludes ignored files. Preserve and review local files before choosing either. See [the assistant inventory and stop rules](UPGRADE_8_FOR_AI_ASSISTANTS.md#stop-and-hand-back).

Before changing Git state, the updater backs up operator configuration and uses SQLite's online backup API to snapshot `data/operator/agents.db` and `data/call_history.db`. This includes committed WAL data without requiring containers to stop. Release updates are fast-forward only. The explicit `--local-changes=overwrite` policy discards tracked source edits after backup; use `retain` or `abort` unless that loss is intentional.

With `--plan --plan-json`, progress is written to stderr and stdout contains valid JSON for automation.

### Interrupted Docker builds and same-version recovery

Before advancing Git, the updater atomically saves planned Docker actions and the
original running services in `.agent/updates/pending-docker.json`. A failed build,
recreation, or interrupted process leaves this record for the next update. Preview
shows pending actions even when Git is already up to date. Retry the same ref with
`--rebuild=auto --include-ui=true`; the normal update lock and active-call guard
still apply. A service stopped by a failed recreation can be restarted, while an
installed-but-stopped Local AI service remains build-only. The record is removed
after Docker actions succeed, before post-update diagnostics.
Backups are created in fresh directories and never overwritten by a retry. If
you supplied `--backup-id`, choose a new ID for another attempt and retain the
original pre-upgrade backup. GUI jobs already use distinct job identifiers.

An incompatible rebuild/UI exclusion, malformed record, or unrelated manual
branch change stops recovery with guidance. Do not delete the record merely to
make an update pass: inspect the intended revision and finish the Docker actions
first. Older CLI versions do not consume this record. For a build failure that
predates this journal, the updated CLI also honors `--rebuild=all` when the target
commit is already checked out; optional-service and UI filters still apply.

Some Compose/Buildx combinations reject our `build.network: host` configuration
with `additional privileges requested: pass "--allow=network.host"`. The updater
recognizes this specific error, exports the selected services with
`docker compose build --print`, and feeds that JSON to
`docker buildx bake --file - --allow=network.host --load`. It then recreates those
services using `--no-build --pull never`. Unrelated build failures do not activate
this fallback, and no additional entitlement is granted. Export/Bake failures
retain the pending actions and report which stage failed. Host networking for
builds is separate from runtime telephony networking.

Every replacement image is built before Compose reconciliation or recreation.
Compose file changes can change build inputs, so automatic mode also rebuilds
eligible services for those changes. A running engine's active-call state must be
known before checkout and again after building, before runtime changes. A failed
probe or calls arriving during the build defer the update; pending actions allow
a retry once health is restored or calls end. A stopped engine remains recoverable.
`AAVA_UPDATE_FORCE_ACTIVE_CALLS=true` is an explicit operator override, not a
recommended routine upgrade setting.
Use the PBX's existing maintenance/routing controls to prevent new calls and
drain existing calls during rollout. Health probes observe call state; they do
not lock call admission. Resume normal routing after readiness and a test call.
On an inference-only GPU host with no installed local engine, the updater cannot
prove remote engines are idle. Runtime changes to running Local AI fail closed.
Drain every consuming remote engine first, then use the explicit
`AAVA_UPDATE_FORCE_ACTIVE_CALLS=true` override for the controlled update/rollback.
A co-located but stopped engine remains recoverable, and image-only builds do
not require a remote-drain override.

The host SQLite fallback uses Python 3.7+ and SQLite's online backup API, even if
the engine is stopped: Admin UI may still be writing. Missing Python, invalid
databases, or failed snapshots stop the update before checkout. Automatic backups
currently cover the default Agent/History paths. An `AGENTS_DB_PATH` or
`CALL_HISTORY_DB_PATH` relocation stops automatic updates rather than silently
backing up the wrong file. Use the manual upgrade path with coherent snapshots of
the actual configured files and bind mounts; never temporarily unset an override
to bypass this check.

For GUI rollback of a job started by 8.0, use **Rollback** on the newest eligible update only when offered. **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade.
AVA compares the saved version with that job's recovery branch again before any
restore. After a re-upgrade, an older backup may no longer match: keep it and
[get upgrade help](../README.md#community-and-support) with its job ID instead of selecting it or moving its branch.
If Rollback is unavailable on the newest run, [get upgrade help](../README.md#community-and-support); do not choose an
older run to bypass the refusal. The call override does not override this check.
The updater does not verify an offline bundle as an alternative authority.

For the first rollback from a historical 7.x updater, run the verified `ava-restore-7x.sh` procedure with the independently checked recovery copy outside the installation; do not use that job’s Rollback button. Both backup and restore scripts default to a dry run with `--install ABS --backup ABS`; reviewed `--apply` needs an interactive confirmation. If the upgrade failed before checkout, the old Admin and runner
still have no saved-version guard. Follow the numbered
[verified restore steps](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade),
including independent source/image checks after every step. The updater image
embeds the compatible build helper so rollback to older source still works. Successful

For GUI rollback, choose the original job whose pre-update revision is the desired
baseline, not a later retry already at the newer commit. The updater image embeds
the compatible build helper so rollback to older source still works. Successful
rollback archives pending forward actions under `.agent/updates/rolled-back/`;
failed rollback keeps them for another rollback attempt. For a manual rollback,
retain the journal until the restored revision's builds/recreations and health
checks succeed, then move it aside as recovery evidence. Operator databases and
managed credentials are not automatically rewound; follow the
[integration rollback boundaries](INTEGRATION_BACKUPS.md).

### Manual builds on affected Compose/Buildx versions

Current source uses the [shared build/preflight policy](BUILD_TROUBLESHOOTING.md):
`default` in the active Docker context unless `BUILDX_BUILDER` explicitly selects
another builder. The choice remains fixed through export/Bake; a custom builder
failure is reported without silently switching. A host pull does not validate
custom BuildKit DNS, and preliminary base-image pulls are unnecessary.

After recording local changes, taking coherent private backups, and fetching or
fast-forwarding to the intended release, use explicit services. With Docker access
in your shell, from the checkout root:

```bash
./scripts/compose-build.sh ai_engine admin_ui &&
  docker compose up -d \
    --no-build --pull never --force-recreate ai_engine admin_ui &&
  agent check
```

For a fresh install, select only `admin_ui`, complete the Setup Wizard, then
select `ai_engine`; include `local_ai_server` only when configured. The same
helper is used by the installer and Admin UI build/start paths.

The helper accepts repeated `-f FILE`, `-p PROJECT`, `--no-cache`, and repeated
`--build-arg KEY=VALUE` options. These are retained when exporting the equivalent
Bake definition; unknown options are rejected. The default command is Docker's
Compose plugin (`docker compose`); preflight
and the installer retain standalone Compose selection through
`AAVA_COMPOSE_BIN=docker-compose`. See Docker's [build options](https://docs.docker.com/reference/cli/docker/compose/build/)
and [Bake host-network grant](https://docs.docker.com/build/bake/reference/#targetnetwork).

The helper honors `COMPOSE_FILE` and `COMPOSE_PROJECT_NAME`; use the same settings
for the build and recreation. Build Local AI only when it is installed/selected,
and leave a stopped Local AI service stopped. Recreate during a window with no
active calls; direct Docker commands do not enforce the CLI's call guard.

For older checkouts without the helper, build with the explicit Bake grant:

```bash
( set -o pipefail
  export BUILDX_BUILDER="${BUILDX_BUILDER:-default}"
  docker compose build --print ai_engine admin_ui |
    docker buildx bake --file - --allow=network.host --load ai_engine admin_ui
) && docker compose up -d \
  --no-build --pull never --force-recreate ai_engine admin_ui
```

`--allow` belongs to `docker buildx bake`, not `docker compose up`. Verify the Git
revision, `agent version`, and Docker plugin versions separately. This recovery
fix ships in v7.7.1: installing v7.7.0 again does not install it. A fixed host
CLI or a rebuilt/replaced updater image containing the fix is required for
automatic recovery; pulling source does not replace those binaries. Until a
release containing the fix is installed, use the manual procedure above. After
recreation, run `agent check`, hard-refresh Admin UI, verify the running services,
and make a test call before considering the upgrade complete.

For relocated databases, map each configured container path to its real host file
and make a coherent snapshot before the manual upgrade. Replace both paths below,
use a new private destination, and repeat for every configured Agent/History/
integration database; retain managed secrets and configuration separately:

```bash
python3 scripts/backup_sqlite.py /actual/host/path/agents.db /private/backup/agents.db
```

Use a checkout containing `scripts/backup_sqlite.py`, Python 3.7+ with SQLite
backup support, and a local POSIX filesystem. Run as the database owner or root;
the destination directory must be owned by the invoking user with mode `0700`
(the helper creates it when absent). The helper uses an online backup, validates
`quick_check`, and publishes a new `0600` file after snapshot verification. Existing files
or symlinks are never overwritten. Failed snapshots exit nonzero and remove
temporary files. File and ancestor-directory synchronization complete before a successful
exit. A synchronization error can leave a private, unconfirmed output file;
do not mark that set complete, and use a new destination on retry.
The invoking user must be able to open and sync that directory chain; the local
filesystem must support directory fsync. This includes entries left by a failed retry.
The backup step has a 30-second progress deadline; retry with a
new destination during a quieter period if it expires. Do not use `immutable=1`
for a live source or copy its WAL/SHM files independently. See the
[host backup access policy](AGENTS.md#host-backup-access-policy) and
[restore procedure](PRODUCTION_DEPLOYMENT.md#disaster-recovery-procedure).

When reporting a failure, include `docker compose version`, `docker buildx version`,
the selected ref, and sanitized update output. Versions must come from the
environment running the update: a GUI updater container can use different Docker
plugins from the host. See [issue #790](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/790)
and [Docker's entitlement-forwarding fix](https://github.com/docker/compose/pull/14325).

### Standalone Compose and older helpers

Preflight's printed commands preserve its selected executable. To use the helper
with standalone Compose, export `AAVA_COMPOSE_BIN=docker-compose` and use
`docker-compose` for startup too. A `sudo ./preflight.sh` subprocess cannot export
that selection back into your interactive shell.

Older helpers, including the one tagged v7.7.1, do not read `AAVA_COMPOSE_BIN`.
For the reported host-network entitlement error on those checkouts, use the
explicit Bake grant instead, from the project root in Bash:

```bash
( set -o pipefail
  export BUILDX_BUILDER="${BUILDX_BUILDER:-default}"
  docker-compose -p asterisk-ai-voice-agent build --print admin_ui |
    docker buildx bake --file - --allow=network.host --load admin_ui
) && docker-compose -p asterisk-ai-voice-agent up -d --no-build --pull never admin_ui
```

After setup, select `ai_engine` in both commands only when you intend to start
it. Before recreating a running engine, stop new admissions using the PBX's
existing routing controls and wait for active calls to end. Leave an intentionally
stopped engine stopped. Include `local_ai_server` only when configured, with the
same Compose files for build and startup. Before recreating an inference-only
Local AI host, stop new PBX admissions and drain every consuming remote engine.
Verify that no calls remain on every consuming engine; if their call state is
unknown or cannot be verified from that host, restore visibility before recreating
Local AI. Direct Docker commands lack the updater's guard and must not bypass
call-safety, revision or database-mapping refusals. These commands grant only
`network.host` for the selected build; they do not change Docker's global configuration.

For an Admin UI-only no-cache rebuild, older helpers also reject `--no-cache`.
The recipe below rebuilds and recreates only `admin_ui`; it does not start or
interrupt the engine. Pass the flag directly to Compose before exporting to Bake:

```bash
if [ -n "${AAVA_COMPOSE_BIN:-}" ]; then
  AAVA_COMPOSE=("$AAVA_COMPOSE_BIN")
elif docker compose version >/dev/null 2>&1; then
  AAVA_COMPOSE=(docker compose)
else
  AAVA_COMPOSE=(docker-compose)
fi
( set -o pipefail
  export BUILDX_BUILDER="${BUILDX_BUILDER:-default}"
  "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent build --no-cache --print admin_ui |
    docker buildx bake --file - --allow=network.host --load admin_ui
) && "${AAVA_COMPOSE[@]}" -p asterisk-ai-voice-agent up -d --no-build --pull never --force-recreate admin_ui
```

Keep any selected Compose file flags identical for build and startup. This path
works with either the plugin or standalone executable and does not require newer
helper options. For recovery that also needs the engine, use the installation
guide's NumPy recovery procedure only after stopping new admissions and draining
active calls; do not widen this Admin UI-only recipe.

## Compatibility aliases

These commands remain hidden for existing scripts:

- `agent doctor` delegates to `agent check`.
- `agent troubleshoot` uses the same RCA engine and retains advanced legacy flags such as `--list`, `--symptom`, and `--collect-only`.
- `agent init` and `agent quickstart` delegate to `agent setup`.
- `agent demo` delegates to `agent check`.

Legacy flags that no longer have an implementation return a clear error instead of silently claiming success. In particular, `agent init --non-interactive`, `agent init --template`, and the old `agent demo --wav/--loop/--save` workflow are not supported.

## Recommended troubleshooting sequence

```bash
agent version
agent check
agent config validate
# Place or reproduce one test call
agent rca --call <call_id> --no-llm
```

For local inference problems, insert `agent check --local`. Attach JSON output from `agent check` and `agent rca` when opening an issue.

Build and development details are in [`cli/README.md`](../cli/README.md).


### Failed builds and unhealthy replacement services

Before using the recovery tools, run them inside tmux or screen in the original root/rootless Docker shell. Follow the [complete backup and restore procedure](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading), including the fresh backup's restore dry run while still on 7.7.5, saved `operator-summary.json` and `--check-restored` comparison. A Docker package upgrade requires a fresh verified backup afterwards. Copy and save the tool's exact host command, including any generated restored-volume override. The restored 7.7.5 Admin can drop custom overrides on failed engine readiness; use that host command until back on 8.0. A login created only on 8.0 will not work after restoring the older accounts.

**First job started on 7.7.5:** that page has no **Retry the build** or **Review a normal update**. Confirm the job has a terminal status and no matching updater container or lock holder remains using [the stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused), then repair the resource/build error named in its log, then start the same selected update again through its normal preview and confirmation. If the runtime is uncertain, use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade). **Do not press Rollback on the first job started while AVA was 7.x**, even if offered. Use the [verified restore script](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade) with the recovery copy made before that upgrade. The numbered retry/review steps below describe jobs started by 8.0.

1. Open the failed run and its update log. “New containers started, but a service was unhealthy” means AVA confirmed that new containers used new images and Docker reported a health failure. “The replacement runtime could not be verified” means AVA could not confirm what is running. Neither message proves that calls are ready.
2. Use **Retry the build** only when Updates offers it. AVA checks that this is still the same failed update, the source and saved update record have not changed, and the existing services are healthy and unchanged. It checks the selected version, active calls and available resources again. After three failed retries of the same update, investigate the build error before proceeding. Running `agent update --plan` starts a new review; it does not force the offered retry to continue.
3. For unhealthy services, or when AVA cannot confirm what is running, inspect the service health and log on the Docker host. **Review a normal update** opens a new preview and repeats the permission, version, active-call and resource checks. It does not start an update or resume the failed build. Wait until you know the previous updater has stopped and what is running before starting another update.
4. For a job started by 8.0, use **Rollback** only when offered for a run whose saved recovery source AVA has verified. **Do not use the first 7.x job’s Rollback button.** Otherwise, keep the log and backup details and [get upgrade help](../README.md#community-and-support) to follow the [verified restore procedure](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade). Do not delete images needed by running services or rollback, change the saved recovery version, or remove updater locks.

8.0 browser updates and rollback require Docker 23 or later and refuse an older or unverified version. **The installed 7.x updater may start without this check.** For the 7.7.5 → 8.0 upgrade, follow [Upgrade Docker first](UPGRADE_8.md#if-docker-is-older-than-23), then verify the server reports 23 or later. Do not assume a CLI self-update makes an already-started 7.x job guarded. The current host CLI has separately qualified older-Docker paths when its own checks pass; that does not qualify the installed 7.7.5 binary or replace the Docker-first steps for the initial 8.0 upgrade. See [Docker version and filesystem identity](UPDATER_PREFLIGHT.md#docker-version-and-filesystem-identity). Before a new normal review, run `agent update --plan` from the installation directory. With a current CLI, `agent update-preflight --services ai_engine,admin_ui` checks that exact selected rebuild set without modifying source or images; include `local_ai_server` only if the preview selects it. Use the actual preview's set rather than this example. This check neither repairs permissions nor authorizes an update, and an older CLI may not have the command.
