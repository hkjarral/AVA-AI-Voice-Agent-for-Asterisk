# Supported Platforms Matrix

This project is designed to run on Linux hosts that either:

- Run Asterisk/FreePBX on the same machine, or
- Can reliably reach an Asterisk/FreePBX host over the network.

We do **not** target macOS/Windows as production hosts for Asterisk. Those are dev-only environments.

## Current Verification Status

The AVA host and PBX can run different operating systems. Record each separately.
A container base image or a hosted Linux test job alone cannot qualify a PBX host.
For new installations prioritize the following x86_64 Linux combinations.

| Target host | PBX use | Evidence and outstanding checks |
|---|---|---|
| Debian 12 | Primary FreePBX 17 target | The [8.0.5 candidate](baselines/golden/v8.0.5-validation-matrix.md) passed four WebSocket calls on Debian 12.15 with FreePBX 17.0.35 and Asterisk 20.20.1. The [8.0 matrix](baselines/golden/v8.0.0-validation-matrix.md) records a FreePBX 17 upgrade and provider calls, including a failed hybrid path. Verify the exact OS and candidate for each run. |
| Ubuntu 24.04 LTS | Standalone Asterisk or AVA connected to a separate PBX | Host detection fixture only. Fresh install, upgrade and call qualification pending. |
| RHEL 9 | Standalone Asterisk or AVA connected to a separate PBX | Host detection fixture only. Preinstall [Docker Engine for RHEL](https://docs.docker.com/engine/install/rhel/) and Compose v2. Verify SELinux, mounts, permissions, upgrade and media on a real host. |

These targets describe validation priorities. Only claim a pass for the release,
host layout, Asterisk modules and transport actually tested. The Ubuntu and RHEL
rows do not imply a supported FreePBX 17 installation on those distributions.
See [FreePBX 17](https://www.freepbx.org/freepbx17/) and
[Asterisk supported platforms](https://docs.asterisk.org/About-the-Project/Supported-Platforms/).

### FreePBX 16 compatibility

Retain existing FreePBX 16 installations as a separate legacy compatibility case.
PBX Distro `12.7.8-2306-1.sng7` has historical maintainer runtime evidence.
This does not certify an 8.x upgrade or extend upstream security support for
Sangoma Linux 7. Prefer a maintained host for new installations. If the PBX
cannot satisfy the AVA host requirements, evaluate a separate AVA host with
private ARI and media connectivity. This does not patch the legacy PBX.

Keep an inbound call, teardown and selected-transport check for legacy-sensitive
changes. For installer, update or recovery changes verify the host prerequisites
and expected refusals too. Stock Python 3.6 lacks the online SQLite backup API.
See the [host Python prerequisites](UPGRADE_7_7_6.md#host-python-for-database-preservation)
and use the [7.7.7 first hop](INSTALLATION.md#upgrade-to-v777-existing-checkout)
for a 7.x installation moving to 8.0. Never
bypass a refusal or force an in-place migration to obtain a test result.

### Other environments

Ubuntu 22.04, Debian 11, Rocky/Alma 9, Fedora and openSUSE remain community
or best-effort environments. A family match in preflight does not guarantee
package availability. Use a maintained OS and check Docker support separately.
Podman and rootless installations need separate management and mount checks.

## Baseline requirements

- Docker + Docker Compose v2
- x86_64 Linux host. Docker Desktop/macOS/Windows and ARM hosts are for development or best-effort testing only.
- Asterisk ARI reachable and credentials configured in `.env`

## Update prerequisites

Web update and rollback preflight require **Docker Engine 23 or later**, a
qualified local storage layout, sufficient disk/memory/swap capacity and safe
installation access. A supported 7.x runtime on older Docker can still run;
ordinary service restarts and Local AI rebuilds do not inherit update-only
policy. Upgrade Docker or follow the refusal’s guarded host-CLI instructions.
Do not bypass a failed resource, source, ownership or active-call guard.

The host full-backup and restore launchers support **Python 3.6 or newer** with a working standard-library `sqlite3` module, available as `python3` on the command path. They copy the installation with services stopped and do not require SQLite’s online backup API. The Web page does not inspect the host Python version; without a qualifying verification record, backup remains **Not observed**. Online integration snapshots during an update have a separate Python/SQLite prerequisite; see [integration backups](INTEGRATION_BACKUPS.md).

Use Docker Compose v2 with the project’s supported `build --print`/Buildx
`bake --allow/--load` capabilities. The [8.0 readiness manifest](../updater/upgrade-readiness.json) declares
the minimum source, Docker, Compose and updater CLI versions.
Missing or unsupported evidence leaves readiness unknown. Rootful/rootless UID
and mount qualification is separate; synthetic tests do not prove every layout.
See [preparation](PREPARE_FOR_8.md) and [build troubleshooting](BUILD_TROUBLESHOOTING.md).

## Best-effort environments

Check these additional constraints before relying on container management.

- **Docker management from Admin UI requires a working Docker API socket** inside `admin_ui`.
  - Default is `/var/run/docker.sock`.
  - Rootless commonly uses `$XDG_RUNTIME_DIR/docker.sock` (often `/run/user/<uid>/docker.sock`).
  - Persist this by setting `DOCKER_SOCK=...` in `.env` and recreating `admin_ui`.
- **Health checks are performed from inside the `admin_ui` container**.
  - On nonstandard hosts, you may need to set `HEALTH_CHECK_AI_ENGINE_URL` and `HEALTH_CHECK_LOCAL_AI_URL` in `.env` so probes use reachable addresses.
- **Podman is best-effort**. If Admin UI Docker operations fail under Podman, use Docker Engine for a supported path.
- **Unsupported distros**: `./preflight.sh` reports an unknown distribution family as a failure by default. Provide artifacts (below) so we can improve detection and docs.

## Verification evidence

Record the AVA revision and image identity, OS and architecture on both hosts,
Asterisk and FreePBX versions, Docker and Compose versions, and whether this was
a fresh install, update or existing runtime. Include redacted preflight and
`agent check --json` results, selected provider and transport, greeting and reply
received at the caller, hangup, history outcome and cleanup. For updates record
the source version, backup verification and actual restore coverage separately.
Never share credentials, caller identifiers, recordings or raw configuration.
