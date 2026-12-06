# Optional package recovery and offline qualification

## Removal qualification

The removal rows are runnable through the same owned, offline fixture:

The native notice legs include Telegram delivery and WhatsApp Business removal skip-and-log with the Admin record. Return notices prefix only the first normally authorized inbound reply after keep, followed by plain replies, including WhatsApp Business. A chat unlinked during keep receives no return notice. No proactive return path, recipient snapshot, new lease or admission proof is created.

```sh
python tests/qualification/optional_package/rows.py --directory /tmp/owned-synthetic-rig K1 K2 K3 K4 K5
```

Run these rows in order on a disposable rig that you own. K1 prepares a native pending card and a real undelivered result, removes keeping data, and records the retained-state comparison. K2 reinstalls and checks identity, clock, keys, fresh bootstrap, the first authorized reply prefix followed by a plain second reply, a chat unlinked during keep receiving no notice, the Admin record and result delivery. K3 stops that rig and creates quiescent physical volume copies in a separate owned project before erasing the copy; it retains the original volumes. K4 checks fresh onboarding, identity and keys with the original entitlement clock. K5 uses only synthetic entitlement state to exercise expiration without deletion and both removal choices. Each row writes its own pass/fail record; an unrun or failed row never counts as acceptance. Retain both rig directories on failure. These are composed proofs, separate from unit tests and the manual dialog-copy review.

Removal has its own journal kinds and recovery branch. It never enters copy-back. Its phases are started, notified, stopped, deleted (erase only), completed. Both choices invalidate the startup receipt before publishing the private notification request and setting drain. Native sends use a private dispatch ledger written before sending; an ambiguous attempt is never replayed. Erase asks a live agent to acknowledge all scoped investigation purge batches within the original operation's drain budget. If the package was already stopped or crashed, or that budget expires, verified whole-state deletion by the unprivileged offline worker supplies the acknowledgement. The worker never loads harness code and runs only after verified stop. A durable pre-deletion size manifest and erase receipt survive interruption; Core stores the verified receipt and settles captured installation tombstones with the operation identity, then the receipt file is deleted last. New removals refuse missing or unsupported optional layouts before journal or mount/image mutation. New removals also require a local image that advertises the complete removal protocol. The installer resolves and records its immutable image ID, rejects declared image volumes, and probes it with no state mounts, network, writable root filesystem, build or pull. An older worker refuses cleanly before a journal is opened; update the optional package before removing it. Every worker in that operation uses the recorded image ID, including restart recovery after a tag changes. Recovery of an existing operation uses its phase and erase proof, not that new-request preflight. A crash after deletion resumes the same operation and Core identity reset is idempotent. Core history, completed results and delivery leases are not deletion targets. See [the operator guide](../ava-bot.md#remove-and-reinstall) for the exact keep/erase boundary.

AVA Bot owns chat transport and the optional reasoning harness. Core owns approval,
execution and verification truth. A rollback copies the **current** harness store;
it never revives an old pre-upgrade snapshot. Core's `accounts.db` (including
`optional_migrations`, action intents, cards, receipts and audit), configuration and
revision journal remain authoritative. Never delete or restore those stores merely
to retry an optional-package operation.

## Before a rollback

Use the exact project, Compose selection and environment used for installation.
Retain `.ava-rollback-ag2.json`, captured before checkout by the current updater or
CLI. It pins the preceding images and exact preceding service definitions. A
mutable tag or a reconstructed definition is insufficient. Missing retained
pre-release definitions require the recovery in [UPGRADE_8](../UPGRADE_8.md).

Make a physical backup of `admin_state`, `bot_private`, `bot_public`,
`agent_public`, `agent_trust`, the authoritative legacy private volume (if any),
the project configuration and revision journal, and the retained rollback
manifest. Record resolved volume names, immutable images, the latest migration
row and installation intent. Back up SQLite online or stop its writer before
copying it. Keep original volumes until the restored system is verified.

## Rollback steps

1. Open a shell in the checked-out project root. Use the same Compose selection
   and environment that installed AVA Bot, and confirm `.ava-rollback-ag2.json`
   exists.
2. Make the physical backup described above. Write down the resolved volume
   names, image IDs, the latest migration row and the installation intent.
3. Start the bounded drain:

   ```sh
   AAVA_AGENT_DRAIN_TIMEOUT=900 bash scripts/optional-bot.sh --drain
   ```

4. Wait for the script to finish. It can take up to 15 minutes. If it prints the
   drain-deadline text below, turns still in flight were copied as they were.
5. Only if that wait is not acceptable, run
   `bash scripts/optional-bot.sh --drain --force` instead of step 3.
6. Open **AVA Bot** in Admin. Check that the channels are online and the agent
   lane shows the state it had before, then send one test message from a linked
   chat.
7. Keep the original volumes until the restored system is verified.

## Bounded drain and current-state copy-back

The drain script holds `.ava-optional.lock`, creates the back-migration row, invalidates
the package completion receipt, and sets the operation-owned drain flag. New
agent turns fall back to Ask AVA; maintenance still processes timeouts, resumes,
revocations and queued work. The Tools switch is preserved. Core restart does
not clear an open operation's flag.

The overall drain deadline is **15 minutes**, rather than a fresh deadline for
each queued message. An admitted running turn has a 220-second bound; an
awaiting turn can also retain its ten-minute card TTL. Queued work can acquire a
new deadline during maintenance. If work remains at the overall deadline, the
script reports:

> Drain deadline reached: in-flight turns are copied and may restart or time out under the old agent.

To rehearse or deliberately select that consequence immediately:

```sh
bash scripts/optional-bot.sh --drain --force
```

The forced-case text is:

> Forced copy: in-flight turns are copied and may restart or time out under the old agent.

A pending approval card keeps its turn awaiting, so an ordinary drain can wait
for the card's ten-minute lifetime before the copy starts. Use `--force` only
when that wait is not acceptable.

Both paths stop the package, checkpoint `agent.db`, verify a sealed current-state
copy, and publish it into a **fresh** `agent_private_r<epoch>` volume. The pinned
preceding agent mounts that volume at `/var/lib/ava-agent`; the previous legacy
volume stays untouched. The old agent's bootstrap re-pins Core's push address.
Accepted and awaiting turns are present for normal reconciliation; their local
presence never overrides Core's terminal settlement or makes an executed card
eligible again. An unknown external effect stays unknown. Delivery leases can
become uncertain; external delivery is not exactly-once.

Success requires a fresh harness generation and heartbeat and fresh channels,
according to captured intent. Intentionally disabled harnesses need channel
proof only. Tools-off remains off and is not a health failure. The owning
operation clears drain after successful restoration or its failure handler.
A Core restart alone must leave an open drain set.

## Interrupted or failed operations

Retain the complete journal, all original and newly created private volumes,
displaced directories, receipt/marker files and the manifest. Re-enter the same
installer with the same project selection; it reconciles an interrupted
publication before retrying. Do not run both package and legacy writers against
the same state, remove a lock to start a second installer, forge a receipt,
manually mark a row completed or clear an open drain flag to bypass recovery.

The next installer invocation clears a terminal completed/failed operation's
stale flag. An open operation stays drained until it completes or an operator
explicitly abandons it under a reviewed recovery procedure. If reconciliation
refuses, preserve the evidence and stop; do not guess which copy is authoritative.

For a forward retry after rollback, use `bash scripts/optional-bot.sh` (or the
existing explicit lane opt-in when appropriate). It copies **current legacy
state** again under a new epoch. New legacy writes must survive. A stale harness
copy is not reused merely because it has a valid older marker.

## Restarting the package

A package restart (`docker restart`, a recreate or an in-process harness restart)
keeps in-progress agent turns and their pending replies, and the new harness
generation reconciles them with Core. Queued messages and undelivered Core
results are delivered after the restart without duplicates. An explicit cancel,
a revocation or the turn deadline still ends a turn.

Approval-card buttons are held in the running package only. A tap on a card
shown before a restart is answered in the same chat with:

> That card is for another chat or has expired. Repeat your request to get a new one.

Nothing executes, and Core's draft lapses at its own deadline. Ask the operator
to repeat the request.

A reply that is being handed to the package at the moment it shuts down can be
lost: the turn is recorded as answered but the chat never receives the answer.
If an operator's request gets no answer across a restart, ask them to repeat it.
When the harness stops for good with a turn in progress, the chat can keep
showing typing for up to about 220 seconds, until Core ends the turn with its
fixed "couldn't finish" message.

Crossing the container memory limit restarts the whole process under
`restart: unless-stopped`. Stored state returns intact; work running in memory at
that moment is not resumed by the memory restart itself.

## Physical restore and account import are different operations

A physical restore restores both Core and optional private/public/trust stores,
configuration, revision journal and retained manifest as one consistent set. It
preserves links, pending cards, installation identity, trial start, clock floor,
keys and memory. Verify those values and the next native message after restore.

An account backup import uses the supported Admin import workflow and its
credential rotation. Verify old credentials fail and the optional package
re-pairs. It is not a physical recovery of pending optional state. Do not replace
this check with a database file copy, and do not use account import to reset the
licence clock or regain eligibility for executed actions.

## Disposable qualification

Build both real images from the candidate checkout, then run the local fixture:

```sh
docker build -t ava-qualification-package:local ava_bot
docker build -f admin_ui/Dockerfile -t ava-qualification-admin:local .
bash scripts/qualify-optional-package.sh \
  --directory /tmp/ava-qualification-evidence \
  --admin-image ava-qualification-admin:local \
  --package-image ava-qualification-package:local
```

The destination must not exist. The runner pins inspected image IDs, creates
uniquely named volumes and an internal network, and publishes no host ports.
Only its safety proxy can access Docker; Core and package have no host socket.
The proxy allows scoped inspect/restart only and rechecks Compose ownership at
mutation time. It is fixture safety infrastructure, not product behavior.

The fixture uses synthetic operators and credentials, real production catalog,
grants, signing, cards, installers, adapters and images, fake Telegram HTTP,
Slack SDK HTTP/WebSocket and Evolution Socket.IO endpoints, and a fake signed
engine. Native endpoint redirects and exception diagnostics exist only in the
fixture launchers. No real channel, model, PBX, host installation or external
provider is part of this run. The network prevents external access. Do not use
real credentials or operator data in the fixture.

Retained results identify each layer and report `not_run` for missing cases.
A unit test, readiness-only adapter connection, image import or partial composed
scenario must never be promoted to a full gate pass. Capture exact candidate
hashes, image IDs, schema versions, native messages, Core outcomes, migration
markers, failure traces and resource inventory. Keep raw synthetic credentials
private; publish only sanitized results.

The packaging gate is A4, A5, C3, C5, D1–D6, F2–F5, G1–G2, I3 and flows 1/3/6/7.
The final expanded gate also includes removal/reinstall K1–K5 and runs twice on
the completed removal implementation. Earlier packaging runs do not replace it.
D2 measures 20 turns in five chats and delivery fairness, retaining existing
8-request/4-completion semaphores and unbounded spawning. The package memory
limit is 256 MiB: the measured peak was about 85 MiB (reached at startup), and
the limit is twice the peak plus 50 percent headroom to leave room for real
traffic. D6 checks the restart path when the limit is crossed. D5 retains
uncertain delivery at the shutdown deadline.
