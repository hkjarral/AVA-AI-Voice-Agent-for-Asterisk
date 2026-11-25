# Connect AVA to Asterisk

Open **System → Asterisk** or the Asterisk step of the setup wizard. Run detection against the saved connection settings. If an installation already has a working ARI login, AVA keeps it.

| Installation | What to do |
| --- | --- |
| FreePBX on the AVA host | Review the proposed files and masked changes. Apply them with an administrator session while both Asterisk and the engine are idle. |
| Plain Asterisk on the AVA host | Follow the guided instructions for the detected configuration directory. Add missing include lines once, confirm the generated contexts do not collide with existing routes, reload and choose Verify. |
| Asterisk on another host | Make the guided changes on the PBX. Supply a unique read-write ARI login through the protected connection form. Verify shows which checks can reach the remote PBX. |

## Optional internal test extension

Automatic setup can route a number dialled from an internal phone to an active Agent. New installations start with the option off. Choose **Set an extension**, enter 1–16 digits and select an Agent. Preview the route and approve the changes. The host CLI uses the same preview with `aava asterisk setup --test-extension 0091 --agent desk`. Replace the example number and slug with your own.

AVA asks Asterisk for every loaded match in `from-internal`, including exact numbers, caller-ID-specific entries and static patterns. It verifies that the internal dialplan includes `from-internal-custom` and declines a number when it cannot verify a static path. Dynamic switches and timed includes require manual review. Native FreePBX extensions, ring groups, feature codes and outbound patterns still require verification on the installation. Numbers beginning with `*` or `#` cannot be selected as test extensions.

Repeat setup preserves the installed number. To remove it while keeping other setup, select **Remove the managed extension** and approve the preview, or run `aava asterisk setup --remove-test-extension`. Undo removes the entire AVA block. Existing operator entries in the shared custom context remain available.

## What changes on FreePBX

The preview gives the actual paths and proposed changes. AVA adds one marked block to the included custom dialplan file, usually `extensions_custom.conf`. The block defines a context for each active Agent and a local echo context for the self-test. When setup needs a new ARI login, it writes its marked user block to the included `ari_additional_custom.conf`, tests the login from the engine, updates the AVA environment and recreates the engine. FreePBX retains control of its generated files, external numbers, trunks and inbound routes. Its **Apply Config** operation regenerates the parent files and preserves the included custom files.

A matching setup can be applied again. If an operator has edited an AVA block, review the resulting difference and make a separate decision about replacing that edit. A damaged marker, a stale preview, an unverified include or an active call stops automatic setup.

The short-lived helper uses the running Admin image, a fixed set of operations and the unprivileged Asterisk control-socket owner and group. It mounts the detected configuration directory and control socket. The helper has no network, Linux capabilities or persistent container logs. Admin records the operation in its private state and sends masked evidence to Change History. A successful reload must be followed by Asterisk reporting the expected routes, ARI user or application for that step.

## Verify local control access

Run detection in **System → Asterisk**. When Asterisk answers, **Local Asterisk control access** shows the user ID, group ID and permissions of the socket used by the helper. If detection fails, follow the step for the reported condition. A missing helper image requires an Admin installation check. A separate PBX uses the remote ARI checks.

On Linux hosts where the installer already has host privileges, its preflight checks the default socket against the running nonroot Asterisk process. It reports whether access already works or whether it added the socket owner’s write bit. To run just this check from the AVA checkout, use `python3 scripts/pbx_socket_readiness.py`. An administrator can apply that specific correction with `sudo python3 scripts/pbx_socket_readiness.py --apply-fixes`. The Web updater runs in a container. If the socket needs host preparation after an update, run the host check yourself.

On the PBX host, compare the control socket owner with the running Asterisk service account. If a restart recreates the socket with different permissions, review the host's managed Asterisk configuration. The `[files]` settings `astctlowner`, `astctlgroup` and `astctlpermissions` control how Asterisk creates its socket. Coordinate persistent changes with the PBX administrator. [Asterisk sample configuration](https://github.com/asterisk/asterisk/blob/20/configs/samples/asterisk.conf.sample)

## Verify audio

**Route reached** records entry into the selected Agent’s context. **Test audio exchanged** requires the known signal to return on the selected media transport. **A person confirmed two-way audio** records an administrator’s observation after a real call. These checks cover the local path. An outside trunk needs its own end-to-end call.

## Undo and interrupted runs

In **System → Asterisk**, review the listed managed targets before confirming Undo. AVA removes its managed blocks and each ARI environment binding that still matches the value setup wrote. Undo names any later operator-edited bindings it preserves. Previous values that setup replaced are not kept for undo. The routine preserves other users and dialplan text, reloads the PBX and checks the loaded state. If an operator changes ownership or edits a managed block in the meantime, review the new state.

Setup waits for previous file-writing helpers to exit before applying or undoing a change. During recovery, Admin stops the helper labelled with the interrupted run ID and verifies its removal before reading PBX state. A different writer or unavailable Docker inventory keeps recovery open. Retry **Finish cleaning up** once Docker can confirm that the writer has exited.

The private journal records each file’s exact staging name before it can contain configuration bytes. Recovery removes those specific files after checking the target and idle state. Preserve other hidden files in the Asterisk directory. A pre-release journal missing its staging name requires manual inspection.

After a restart, an interrupted setup stays open. Choose **Finish cleaning up**. An unverified rollback keeps the recovery record open and displays the affected files, their states, private pre-image locations, hashes and recovery commands. An administrator can copy the listed pre-images into a directory accessible only to that administrator. Verify each pre-image hash and the currently installed file against the recorded hashes before restoring it. Preserve newer edits outside the marked block. Restore environment bindings through the protected configuration writer. Finish cleanup to reload and verify the prior state. Pre-images may contain working credentials. Cleanly completed operations retain ownership receipts and remove the private rollback copies.

## Host console

From the AVA host, use `aava asterisk status`, `aava asterisk setup` or `aava asterisk undo`. The console runs the same routine in the running Admin container under its application user. Docker access on that host is required. The console prints the masked preview before asking for confirmation. `--yes` confirms a normal setup or a reviewed removal. Replacing an operator’s in-block edit requires a separate interactive confirmation. Console activity appears under the local-console system identity.

Planning creates a temporary candidate and requires the administrator’s own session or the privileged host CLI. Configuration readers can use detection and the connection check. If a host CLI process dies, its operating-system lock is released. Reopen Asterisk setup and choose **Finish cleaning up** for the unfinished transaction. A live lock is shown as busy.

If the journal is damaged, the Asterisk page and host CLI status give an administrator the private recovery directory and commands to copy and checksum the remaining evidence. The working installation stays blocked while the journal cannot verify its transaction. Compare saved evidence with a trusted backup and the current files before recovering transaction metadata. Configuration readers see the journal condition without any recovery paths or commands.


## Read Asterisk status

Open **System → Asterisk** or **AVA Bot → Operations** and find **Asterisk status checks**. Turn on the measurements you want and select **Save display groups**. Both pages share the same settings. **System uptime** reports how long Asterisk has run and when it last reloaded. **Channel counts** reports active calls, active channels and processed calls. **PJSIP module** reports whether the local module is loaded. A reader needs configuration access, plus call read access for channel counts.

Select **Read** beside an enabled group to get a current measurement. For a linked direct chat, the chat provider receives the requested measurement. AVA passes only the approved numeric or status fields. To check the socket connection or repair its permissions, use the local connection check above.

Enable **Asterisk version** to read the installed version number. The uptime group also supports `core show uptime seconds`. Channel counts supports `core show calls`, `core show calls uptime` and `core show calls uptime seconds`. The reply includes the configured call limit when Asterisk reports one.

**Module inventory** is a separate optional group beside **PJSIP module**. Enable it and save, then leave **One exact module file** blank for counts, or enter one exact `.so` filename. The direct assistant accepts `module show` and `module show like chan_pjsip.so` under this same switch. AVA reports only listed/running/not-running counts, or the exact requested module’s state and use count. It omits module names and descriptions from results. Native `like` is a substring filter: partial, multiple or ambiguous matches remain unknown. Filenames are case-sensitive and limited to a letter followed by letters, digits, underscores or hyphens, ending in `.so`; paths, wildcards and extra arguments are refused. The existing `module show like res_pjsip.so` control keeps its separate **PJSIP module** switch. Enabling that older switch does not enable broader module checks. Existing installations keep every previous choice and start with Module inventory disabled. These observations do not establish phone-line or call health.

**PBX workload** is a separate opt-in group for `core show taskprocessors` and `core show taskprocessor alerted subsystems`. Enable and save it, then choose a **Workload display**. Task queues report work waiting now, the number of nonempty queues and the largest current queue. Historical maximum depth and processed-task counters describe the listed processors since their creation; they are not current backlog, call counts or subsystem alerts. These reads do not measure CPU usage, latency or call health, and processor names are omitted.

AVA checks the taskprocessor listing's reported total and refuses missing, extra or inconsistent rows. The alerted-subsystem read currently recognizes only the verified native zero-alert listing. Positive or unfamiliar alert layouts produce unknown, not zero or a new AVA alert. A zero listing does not establish overall PBX health. The group starts off on existing installations and uses the same human configuration-read permission and direct-chat sharing notice as other checks. No new monitoring or action runs when it is enabled.

**Media inventory** is one optional group for codec rows, channel drivers and file/image formats. Enable it and save before selecting a **Media display**. The codec choices count all displayed codec rows or just audio, video, image or text rows. Asterisk does not provide a total for that listing, so AVA reports observed rows rather than complete inventory. These counts do not show which codecs your Agents or endpoints use, or prove that media will work. Channel-driver and file-format counts require a matching native registration total. The reviewed image-format layout currently covers only a reported zero; other layouts remain unknown.

The existing **Asterisk version** group also permits **PJPROJECT** in **Version display**. Its result is the library version reported by Asterisk, not a provider or phone-line readiness check. In a direct assistant, the same enabled controls accept `core show codecs` with an optional single `audio`, `video`, `image` or `text` argument, `core show channeltypes`, `core show file formats`, `core show image formats`, and `pjsip show version`. Unreviewed arguments or output formats are refused. Driver/codec names and descriptions are omitted from results. Existing installations keep their previous choices and start with Media inventory disabled.

**Queue display counts**, **Endpoint display counts** and **Contact display counts** summarize the rows Asterisk returned. The overall queue check recognizes idle ring-all queues. To check one queue, enter its exact name. On a supported ring-all listing AVA reports the counts of waiting callers and members. The result describes only that queue. PJSIP listing schema 2 recognizes the reviewed zero-channel endpoint layouts marked **Unavailable** or **Not in use**, and separately counts contact rows marked **Avail**, **NonQual** or **Unavail**. Native UDP endpoint lists require complete endpoint/AOR/contact/transport blocks and a matching reported total; the previously reviewed endpoint/auth/AOR layout without a total remains a partial inventory. A contact may be static or registered: its presence does not prove registration. **Not in use** is a device state, and **NonQual** means no qualifying reachability evidence; neither means that a phone is offline or reachable. Avail and Unavail report Asterisk’s available or failed qualification status at that observation. A transition through Unavail and back to Avail records qualification loss and recovery only; it does not establish carrier service, registration or successful calls. The counts contain no row names, addresses or auth identifiers. Older clients keep the original schema and receive unknown for layouts it cannot interpret; the updated page retries that original request if an older API rejects schema 2. Other formats produce an unknown result. Check the listing on the PBX if AVA cannot verify it.

## Optional reviewed channel and queue actions

In **AVA Bot → Operations**, a linked administrator can separately enable named-channel hangup and queue-interface pause/unpause. Both start disabled and use the existing confirmation-card approval and daily limits. The helper runs as the verified nonroot control-socket owner, without network or runtime sudo. These operations do not mount the PBX configuration directory.

Initial support requires Asterisk 20.20.1 and a securely identified target. Hangup binds the current numeric native unique ID rather than following a reused channel name. The queue operation requires an exact queue and interface plus an explicit paused or unpaused state. It always names the queue; it cannot pause the interface across all queues. Readback reports only what AVA verified. Follow the connection check's guidance when socket access or the output format cannot be verified; AVA does not fall back to a broader command.

Read the action's risks in [AVA Bot](ava-bot.md#local-asterisk-operations) before approving. Queue membership has no durable person identity in this CLI output. Observable changes require a fresh review, and a pause/unpause can persist through Asterisk's own member storage policy.
