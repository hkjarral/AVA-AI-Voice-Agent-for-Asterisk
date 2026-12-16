# Full server backup and restore on 8.0

**Qualification pending. This guide is being qualified and is not verified 8.0 recovery support yet.** Do not alter or destroy an 8.0 installation on the assumption that the older 7.7.5 recovery-copy procedure supports it.

A full server recovery copy must include the installation, images, named volumes and saved data, including accounts, call history, configuration and licence state. The account-backup download is a smaller logical copy with a 16 MiB limit; it is not a replacement for a qualified full server recovery copy. Do not remove account history, tombstones or other safety records to make that download fit.

## After restoring named volumes

The v8.0.2 tools address repeat backups after a verified remap ([#1027](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/1027)). Retain the original tools with each backup. See the [validation matrix](baselines/golden/v8.0.2-validation-matrix.md) for the tested layout.

Keep the private `.ava-restore-*` directories in the installation’s parent directory while their remapped volumes are in use. A fresh backup checks the completed transaction, result, source revision, Docker daemon, project and effective Compose mounts. An `ava.recovery` label alone cannot establish ownership. A different checkout or a change of source revision can invalidate the evidence.

Retain the original backup and matching images until you verify a new copy with the later data. If verification fails, keep the installation intact and arrange a separate site backup. Never rewrite the journal or relabel volumes to get past a refusal. This check does not extend automatic recovery to installations split across Compose roots.

## Make a full server backup

1. Check the supported scope before relying on a recovery copy. The existing tool is being qualified against a running 8.0 installation, including its named volumes. Until that result and its exact procedure are accepted, obtain an installation-specific recovery plan before changing the server.
2. Keep the current installation and evidence intact. Exact commands for identifying the installation, extracting the matching tools, checking capacity, pausing calls, taking and verifying the copy will be added here after qualification. No unverified 8.0 backup recipe is provided here.

## Restore a full server backup

Returning to an older release requires restoring the pre-upgrade snapshot or a qualified recovery copy with its matching source, service images, configuration and databases, including `data/operator/agents.db`. Checking out an older tag and recreating containers against migrated data is unsupported. The engine refusal `Legacy Context migration failed; refusing to start` with error detail `unsupported tool configuration scope(s): hangup_call` means the older code cannot read that Agent policy. Preserve the installation and [get upgrade help](../README.md#community-and-support) for restoring the matching snapshot; do not delete or edit the database to force startup. This boundary does not qualify the pending 8.0 recovery procedure.

1. Do not perform a destructive restore on the strength of this pending guide. A restore dry run and a demonstrated restore of the same saved installation are required before it can be called a usable recovery point.
2. Seek support for an installation-specific recovery plan if recovery is required before this guide is qualified. Preserve the original installation and backup; do not bypass tool refusals or shorten saved safety records.

## Check the restored installation

1. A qualified procedure must prove that the saved source, service images, named volumes and database state returned, including accounts, call history, configuration and licence state.
2. It must also prove sign-in with a saved account and usable pages, not merely database counts. Exact verification commands and expected tool messages will be added after qualification; no current 8.0 restore success is claimed.

No backup or restore action is enabled by this pending guide. Plan downtime for a procedure that stops services which write data.

## Stopped services and custom Compose layouts

Review both the running service list and `recreate_without_start` in the restore preview. A saved stopped container can still reference a newer image after restoring its old tag. The updated restore uses [Compose without starting the service](https://docs.docker.com/reference/cli/docker/compose/up/) and verifies the container image, stopped state and volume mappings before reporting success. If the image reference or named volumes in the current Compose files differ from a stopped container, the dry run refuses before changing the installation. Review the drift and establish a matching recovery plan. Compare every saved service after restoration. An optional service that was never installed should remain absent.

If a service uses a separate activation directory or a generated rollback Compose file, preserve the active configuration and its referenced data. A shared project name alone does not establish checkout ownership. Keep the refusal in place. Capture both Compose roots, their exact image IDs, mount sources and volumes in the installation-specific recovery plan. Verify that plan on an isolated copy with the same layout before any in-place upgrade. Do not edit Docker labels, move the active file or substitute a default Compose command to get past preflight.
