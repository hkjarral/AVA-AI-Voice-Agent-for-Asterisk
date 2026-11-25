# Assist an existing installation's upgrade to 8.0

Read [the operator upgrade guide](UPGRADE_8.md) and applicable repository instructions first. Establish authorization for the actual deployment and service interruption. Do not assume that repository access authorizes an update, restore, package install or phone call.

## Establish the facts and recovery point

1. Identify the exact installation path, current source SHA/branch, installed `agent` version/help, Compose project/files, Docker context/daemon, actual service image IDs and topology. Inspect dirty, untracked and ignored custom files, local commits, environment/YAML overlays and configured database paths without exposing secrets. A checkout SHA is not a running-image identity.
2. Use v7.7.5 as the starting release for the 8.0 leg. Older installations first use their historical supported route to v7.7.5. Do not invent an unpublished 8.0 tag or describe historical tools as having current guards. Detached HEAD, diverged forks, no Git history and unsupported storage/layouts need a reviewed manual migration, not a force option.
3. Before either leg, arrange PBX admission/drain and a coherent private off-checkout snapshot: verified source plus edits, configuration, real SQLite stores via online backup, Compose overrides, private Admin state and image identities. Do not copy only SQLite main files while writers can use WAL. The updater's selected backups do not cover arbitrary files, every volume or every store relocation.

## Read the plan exactly

Run the installed binary's `agent update --help`, then `agent update --plan --plan-json --ref <exact-published-tag>` from the installation root. Substitute the reviewed tag. stdout is JSON; progress goes to stderr. Planning fetches refs and inspects state. Do not treat it as an offline/no-network operation or an authorization to apply.

Inventory local changes independently with `git status --porcelain=v1 -z --untracked-files=all`. Compare the filenames with the plan. In v7.7.5, an unstaged tracked edit may lose its leading character in the JSON display. The default plan omits untracked files, and ignored settings need a separate inventory. Keep the original paths in the recovery record without printing credentials.

The v7.7.5 and 8.0 CLI plan uses these keys (Web adds its own evidence; do not assume identical envelopes):

| Keys | Decision |
| --- | --- |
| `repo_root`, `remote`, `ref`, `current_branch`, `target_branch`, `checkout`, `would_checkout` | Verify the actual installation and intended target; do not silently enable checkout switching. |
| `old_sha`, `new_sha`, `relation`, `code_changed`, `update_available` | Confirm immutable revision and fast-forward/equal/ahead/diverged state. Divergence is a refusal to resolve with the operator. |
| `dirty`, `local_changes`, `would_stash`, `would_overwrite`, `would_abort` | Explain exactly what happens to local edits. Choose retain or abort unless overwrite loss was explicitly authorized and separately backed up. |
| `local_file_count`, `local_files`, `local_files_truncated` | Account for displaced edits. A truncated list is not a full inventory. |
| `rebuild_mode`, `compose_changed`, `services_rebuild`, `services_restart`, `skipped_services` | Review only selected components, including optional Local AI. A rebuild list does not prove runtime readiness. |
| `changed_file_count`, `changed_files`, `changed_files_truncated`, `warnings` | Explain changes and outstanding limits; missing optional keys do not prove absence of risk. |

Do not invent `active_calls` in the CLI plan struct. Call-idle authority belongs to the normal runtime guards; a Web plan may separately report call evidence. Unknown/unreachable call state is not zero. Do not parse prose as a replacement for absent machine-readable authority.

## Apply only the reviewed route

1. Show the operator target SHA/tag, affected services, local-edit policy, maintenance impact, backup location and recovery limits. The normal Web confirmation or explicitly authorized CLI apply follows the preview. Refresh if state changes. Do not handcraft internal retry bindings or approval tokens.
2. Preserve source edits before overwrite. Retain reapplies only clean changes; on conflict keep the saved stash intact and report exact paths. Do not leave a partial merge running, force checkout/reset, delete colliding files or blindly pop a stash. Never hand-edit migration markers, Agents rows or generated/migrated files to make an upgrade pass; use supported editors and migrations.
3. Current Web requires Docker 23+. For older Docker, use the host CLI only when its own preflight succeeds. `agent update-preflight` is an 8.0 capability, not a historical 7.x command. Use the selected component set; do not add optional images simply because they exist. [Capacity and rootless writer checks](UPDATER_PREFLIGHT.md)
4. Keep admission drained through build and replacement. Do not use `--rebuild none`, `--skip-check`, active-call overrides, ad hoc source-only mounts or a direct Compose command to evade a refusal. A legitimate custom/manual route requires its own reviewed backup, capacity and runtime checks.
5. If an HTTP response is lost, inspect the original durable job before any retry. Only the offered **Retry the build** resumes a positively verified unchanged failed-build binding. Changed/unhealthy/unknown runtime needs investigation and a fresh normal review. Never delete pending journals, remove locks, alter saved hashes, cancel live runners or prune running/recovery images.

## Verify and recover honestly

Compare source SHA, actual images and services after apply, failure, rollback and re-upgrade. Verify effective base/local settings, Agent text/tools, login and retained database records. Run normal health checks and only the authorized route/audio test before reopening calls. Avoid logging private configuration, prompts, numbers, tokens or backup contents.

Follow [supervisor rollback](MIGRATION.md#rollback-after-an-upgrade-or-re-upgrade), not improvised Git resets. The first historical 7.x rollback uses the independently verified off-checkout recovery snapshot; its mutable recovery branch is not an immutable authority. Current guarded rollback is restricted to the newest eligible job when offered. Missing metadata means unverifiable, not necessarily moved. Do not grant a successful job rollback eligibility or change branches to bypass a refusal.

A rollback rebuild is not proof of exact former image digest or database restoration. Preserve post-upgrade business records and obtain a deliberate data-restore decision before rewinding them. Configuration ZIP import is not a full-machine restore: installed Agents and Knowledge have specific preservation/adoption behavior. [Agent migration](MIGRATION.md#agent-greeting-and-prompt), [Knowledge restoration](knowledge-restore.md), [integration backups](INTEGRATION_BACKUPS.md).

Report the evidence and remaining limits separately. Source tests and one synthetic rehearsal do not qualify every topology. Never claim a successful call from health alone, a historical updater guarded, or the release published without verifying those facts. Do not expose private receipts in public documentation or make third-party/provider requests merely to complete an upgrade checklist.
