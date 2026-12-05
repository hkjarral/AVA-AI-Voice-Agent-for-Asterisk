# AVA Bot operator guide


An administrator starts the guided setup from **AVA Bot**, the Dashboard card or **Put AVA in your chat app** in the setup wizard. Choose the assistant’s model, choose a chat service, connect it and link your own named AVA account. The chat service installs during the flow as AVA Bot, one optional service (`ava_bot`) that contains the chat channels and the agent lane. The agent lane answers chat questions once it is on and healthy. The setup finishes as soon as the chat service works; until the agent lane is ready, AVA answers chat itself. The **Done** step and **AVA Bot → Overview** report the two modules separately: **AVA Bot** and **Agent: online**, **installing** or **offline** (or **Agent lane: off**). If the agent lane did not start, AVA says so in one line with the cause and **Retry optional installation**, which repairs the one package and keeps the captured lane choice. **Turn on the agent lane** on the **AVA Bot** page turns the lane on and restarts the package, including channels. To use the agent for chat answers, also turn on **AVA agent** under **AVA Bot → Tools**; it is off by default and only controls chat routing, not whether the lane is running. Each operator links their own chat account; **AVA Bot → Channels** holds advanced connection settings. Chat services store the messages that pass through them. Use a direct conversation when linking an account.

In **How AVA thinks**, choose an eligible saved API key and model, then run the quick check before **Continue**. **Skip for now** keeps the built-in findings available. Adding a key or enabling tools on a shared Groq provider may need an engine restart; AVA waits for calls to finish. The proposals check remains a separate, explicit action and can make up to 72 requests.

## Update and restart the preview

Cards waiting for approval when you update are closed; ask again. When updating from an older preview, cards open during the upgrade can expire while the older package reconnects. Ask again after the update finishes. One-time upgrade recovery captures existing cards only when updating from accounts schema 47; older preview schemas 45 and 46 retain their normal card expiry. The captured cards close on the first verified change of channel session, not on an unchanged heartbeat. Pending proposals stay pending in Admin; Core proposal state and history are preserved.

Later package or channel restarts close cards from the previous channel session. With the updated package, a temporary connection failure to Core, including during an Admin restart, keeps established native sessions and their card bindings while AVA Bot reports degraded readiness. That transport outage alone does not retire cards. A changed installation, channel configuration or binding, a definitive authorization rejection, or a clock or signing failure can still close a session and retire its cached cards. An incomplete connection may also need to restart before it becomes ready. Restarting only the agent lane preserves cards while the channel session keeps its card bindings. Approved calls not yet claimed by the engine require a fresh draft review after channel restart; AVA reports the recorded refusal as a read-only outcome. Never-approved call cards close silently. Claimed or dialling calls retain recovery and are never automatically called again. Other approved actions and completed results keep their existing recovery rules.

Keep the complete private service volumes, including pairing metadata, in confidential backups. Supported 8.0.x backup restores retain identity, signing-time protection and recovery records together. Downgrading to an older preview does not undo an executed action or recreate expired approval cards; older code cannot provide these newer recovery guarantees. Restore a matching backup and compatible version rather than reusing stale chat buttons.

If the server clock moves backwards slightly, signing advances by one nanosecond while staying inside the verifier's safety window. A larger backwards jump pauses chat. **AVA Bot → Overview → Connection** says **The server clock moved back; chat resumes at <time>.** This time also accounts for the current Admin verifier's start. Correct the host clock and wait until the shown time; no messages are automatically repeated. An absent, unreadable or invalid local diagnostic report leaves the status from signed channel Health unchanged, without guessing a clock or signing reason. After a pause or crash, a previous healthy report can remain visible for up to the existing 60-second freshness window. This display does not grant authorization or bypass a verified recovery pause. Failure to update this optional display does not stop the chat channels. AVA removes the previous display file only when its directory is safe; if removal also fails, its previous diagnostic can remain visible for up to 60 seconds.

If the Health signing-time file is missing but its private timestamp backup is intact, run the following from your installation directory, retaining any Compose project or file options used by your installation:

```sh
docker compose --profile ava-bot exec -T ava_bot python -m ava_bot.pairing --repair-health-time
```

This repairs only signing-time metadata and preserves identity and licence. An older initialization marker without a timestamp cannot establish the missing floor: restore the original private backup. Do not delete signing-time metadata to bypass the check. The Connection card distinguishes a missing Health signing-time file from damaged metadata. It offers this repair only when a validated timestamp backup can restore the missing file; otherwise it directs you to the original private backup. A package check-in does not make a channel healthy when its signed Health report fails. Retry does not recreate the package while a current clock or signing-metadata pause is reported; complete the indicated recovery first.

During a short refresh outage, AVA Bot retries messages that are proven not to have reached AVA, in order within each conversation, for about 30 seconds. If AVA remains unreachable, it replies: **I couldn't reach AVA just now. Please send that again.** If a send may already have reached AVA, it never automatically sends that request again and replies once: **I'm not sure your last message reached AVA. If you don't get an answer shortly, please send it again.** During a Slack reconnect while AVA cannot reach Core, it can use the Slack connection it last verified to send only the fixed “I couldn’t reach AVA just now. Please send that again.” notice in the original chat. This does not retry the message, approve an action or restore expired cards. A detected connection change or authorization rejection disables this fallback. These retries are held in memory in the preview; durable native-message receipts are planned for 8.0.x. If the messaging service itself is down, AVA may not be able to tell you a message was missed.

When a messaging service delivers an ordinary message after a restart, AVA accepts messages sent within 10 minutes before the new channel session registered, allowing 30 seconds for clock skew. Your account, link and conversation must still be authorized when AVA processes it. An older message within the existing 24-hour limit receives: **I was restarting when you sent this and didn't act on it. Please send it again if you still need it.** Messages beyond 24 hours keep their existing expiry handling. Buttons from before the restart remain expired. This age rule applies to Telegram and to delivered Slack or WhatsApp events with a native timestamp; events without one keep their existing handling.

A message sent at the exact moment AVA Bot restarts may be lost on Slack and WhatsApp; send it again if you get no reply. Rarely, a Telegram message sent while AVA Bot restarts can be answered twice. Telegram can redeliver when the package stops before acceptance; a stop after AVA accepted the message but before Telegram's acknowledgement can replay it. The preview does not promise exactly-once delivery across this window.

Approval provenance and retired-session metadata have a limit of 4,096 records per table. AVA removes obsolete metadata first and preserves live approvals and execution recovery. If live records fill the limit, a new card is refused until existing work expires or is resolved. An applied change remains applied if its Undo result card cannot be created; the reply identifies the revision and directs you to Admin Change History.

## Remove and reinstall

Select **Remove** on the AVA Bot page and choose one of the two options:

- **Remove, keep data** is selected by default. It stops AVA Bot chat and the agent lane, keeping the service definition, volumes, token, installation identity, licence clock, keys, chat links and memory. The page and Home show **Not installed, data kept**. Select **Reinstall AVA Bot** to resume that installation with a fresh harness bootstrap.
- **Remove and erase** revokes links and groups and asks a running agent to acknowledge its purge. It then stops the package and deletes optional agent storage, token, bot private/public state, harness state and setup progress. For an already stopped or crashed package, or after the live acknowledgement deadline, verified physical deletion of the entire optional store supplies the acknowledgement. Reinstall starts fresh onboarding with a new installation identity and keys; operators must link again. Core retains the original trial clock, so erase alone cannot grant another trial or reuse a licence signed for the old identity.

Both choices retain Core audit, call records, delivered cards, proposals, revisions and Home history. Erase itself is audited. Completed execution results retain their ordinary delivery and retention rules; removing a pending card does not undo an executed action. Removal closes pending chat approval cards and their waits, even when a removal notice cannot be sent. Unapproved action drafts lapse; pending proposals stay pending and reviewable in Admin. Queued requests for the removed installation are cleared.

Before stop, the running package removes pending card buttons where editing is supported and tells each affected direct chat once. Groups receive no notice. A package already stopped or crashed has no active cards to notify. The Admin notification bell records removal for administrators. After a keep reinstall, the first direct message that passes normal link, account and current-binding authorization receives a reply prefixed once with **AVA is back. Your links and settings were kept.** Later replies are plain. Administrators receive the corresponding bell record on reinstall. Unlinked or disabled chats receive no return notice. Native sends are recorded before dispatch; a crash or ambiguous channel response is not replayed, so delivery cannot be guaranteed in that case.

Removal notices follow native proactive admission. In this version they are skipped on every channel that requires a proactive claim, including WhatsApp Business even inside its reply window. A private, deduplicated skip reason and the Admin bell remain. The return prefix is part of a normally authorized inbound reply, including WhatsApp Business, with no proactive send. Delayed replies use their existing fresh delivery authorization; a notice-only failure does not drop the original result. No recipient snapshot, notice template, delivery claim or new handshake is created. Existing cards are voided where an edit is allowed without a proactive send.

The host commands use the same project lock, durable operation journal and bounded admission drain:

```bash
bash scripts/optional-bot.sh --remove
bash scripts/optional-bot.sh --remove --erase
```

Use the actual installation's Compose settings. Retry the same removal choice after an interruption. The default drain and acknowledgement deadline is 15 minutes. The offline worker runs without privileges, verifies that only empty optional volume roots remain, and writes a durable erase receipt; Core keeps that proof in the operation journal. The worker deletes its temporary receipt last, after journal completion. An unsupported mount, ownership mismatch or failed absence check leaves removal incomplete. A never-installed or missing optional storage layout is refused before a new removal starts; install or repair the optional package first. A missing local package image is also refused before a new removal; build or update the optional package first. No empty root-owned replacement volume is created to make that removal appear successful. Existing interrupted removals resume their recorded phase and proof. Never manually delete volumes to bypass verification. Do not run ordinary Compose startup for a removed package; use the shared installer to finish any open removal before authorizing a fresh bootstrap.

An expired licence with no removal retains the data. The page shows **Licence expired, data kept**, with **Remove** and **Enter a key**. Removal does not require a valid licence. To opt out of only the agent lane, keep using its existing switch under Tools; whole-package removal does not change that routing policy.


## Follow up in the same chat

In the updated assistant, questions and summaries remain read-only. If an answer suggests a change, AVA asks first; your reply can start a separate action request. Only the action class requested at the start can produce an approval card, and the final answer never introduces a new action. You do not need special wording. These guarantees apply to the request-safety assistant; the legacy Core fallback's action handling is a separate follow-up.

Use **Cancel** on a pending card, or tell AVA in your own words that you want to decline it. A follow-up is accepted while a card waits, so you can reject it without waiting for expiry. While that card is pending, follow-ups can read or cancel it; resolve it before asking for another action. If a card arrived after your earlier message stopped waiting, your next message shows it and is still handled. Cancellation needs no approval and does not undo an action that already ran. Confirming an old cancelled card cannot execute it. On channels without a Cancel button, ask AVA to decline the pending request.

When you ask what AVA can do, Core supplies the answer from your current grants. Greeting reads in an administrator's direct chat distinguish an agent's stored opening from the effective default it inherits. Recent-call summaries use a bounded read of up to ten selected calls; asking about more calls needs another read.

For an existing installation, update the AI engine before the Admin and optional chat package when installing this request-safety change. The engine must recognize the new read-safe permission-description and cancellation tools before the updated chat service can offer them. Follow the reviewed update plan and wait for calls to finish before any service recreation.

Ask in your own words, such as “How many calls today?” and then “And yesterday?”. Answers to questions come from Ask AVA, so it must be enabled; AVA no longer matches fixed phrases. You can also ask about an item in the most recent list, such as “the second one.” Core checks that you can still open the item before using its reference. Fixed commands still work as before: `/help`, `/remember …`, `list notes`, `forget …`, feed, report and notice commands, and card buttons.

Activity records the status and timing of agent requests without their message text, even when **Capture message text for troubleshooting** is enabled. Text capture still applies to other linked chat messages; private call details stay excluded.

Core keeps up to ten recent exchanges per conversation. After 24 hours without a message, the next conversation starts fresh. Changing a role, grant or group audience clears the affected history. A shared group has its own context. Use a direct message for personal information.

### How AVA writes replies

Telegram shows typing while an admitted chat turn is working, including while AVA waits for a slow answer. It stops when the turn ends or its channel session retires. Typing is a progress indicator; it does not approve or execute an action.

AVA answers first, in the first person, without a preamble or a "Note:" line under the answer, and offers at most one next step. A status, a count or a yes/no question gets one to three lines. Ask it to explain, to go step by step, for everything about something, or why, and you get the full detail. Send `more` after any reply to get the rest of that answer; it continues the same topic.

A reply can show one key figure in bold, a short list with dashes and a blank line between topics. Telegram and Slack show the bold text and the list marks (Slack uses bullets); WhatsApp shows the same reply as plain text. A reply longer than Telegram's message limit arrives as several messages in order. Phone numbers appear as `+1 555 010 1234` when your account can read call content, and as the last four digits (`…1234`) otherwise. Times are in the business time zone, such as `14:32` or `Mon 14:32`, and durations read `45 s` or `2 min 10 s`.

## Save or forget a personal note

1. In your linked direct chat, send `/remember that I prefer the morning digest`. Check the text AVA repeats back. A note records a preference. To change the actual delivery schedule, use the feed or report settings.
2. Send `list notes` to see your saved notes and their numbers. You can keep up to 50 notes of 300 characters each.
3. Send `forget note 3` to remove note 3. In the web UI, open **My Chat → Show my saved notes** or **AVA Bot → People** to review and delete your own notes. Deleting a note also clears your recent direct-chat context so an earlier reply cannot repeat the deleted text.
4. Send `forget this conversation` to clear the recent exchange. Saved notes have their own delete command. Unlinking your last chat or deleting your account clears your notes.

When Ask AVA uses a model, relevant conversation context, saved notes from your direct chat and the business profile can be sent to the configured provider. Keep credentials out of chat. Your chat service keeps its own copy of messages you send and receive. Core includes local memory and notes in the private Admin volume backup. [Backup and recovery](INTEGRATION_BACKUPS.md#operator-chat-memory)

## Set the bot’s name and business profile

Open **AVA Bot → Profile** as an administrator. Leave fields blank to use AVA’s defaults, or supply a name, business details, opening hours, time zone, escalation contact, tone and preferred language. Check the greeting preview and select **Save Changes**. Use **Recorded in Change History** to review the edit or undo it. The profile guides wording for the bot and Ask AVA. Access and approval still follow the signed-in operator’s grants.

## Create and connect a Telegram bot

Keep the bot token in your password manager. It is the bot’s password; keep it out of chat and screenshots. AVA updates the bot’s display name from your assistant profile automatically.

1. Open the verified [BotFather account](https://t.me/BotFather) in Telegram. Its username is **@BotFather**.
2. Send `/newbot`. BotFather asks for a display name and a unique username ending in **bot**.
3. Paste the token from BotFather into **Bot token** in AVA’s guided setup. AVA checks it and shows the bot’s username when accepted.
4. Select **Continue**.
5. Wait for **Ready**. If **Still connecting** appears, use **Retry**; if the optional service is offline, use **Retry optional installation**.
6. Select **Open in Telegram** on the linking step. Pressing **Start** in the bot’s direct chat links your account; AVA advances when your account is linked.

On the linking step, **Assistant’s name** and **Your business** set the greeting. **Link didn’t open?** reveals a code you can copy into the bot’s direct chat before it expires. A recovery sign-in cannot link; use your named AVA account. Finish by choosing call cards and alerts, then open AVA Bot.

**If it doesn’t work**

- **Telegram rejected this token**: copy the complete token from BotFather again.
- **Could not rename the Telegram bot**: the connection can still work; review the profile and try again later.
- An expired linking code needs a new code from **My Chat**.

[Telegram’s BotFather guide](https://core.telegram.org/bots/tutorial#obtain-your-bot-token) · [Telegram bot names and usernames](https://core.telegram.org/bots/features#creating-a-new-bot)

## Connect a Slack workspace

You need permission to install an app in the workspace. Keep the app-level and bot tokens in your password manager and out of chat. AVA derives the workspace, app and bot-user identities and checks that both tokens belong to the same installation.

1. Select **Download manifest** or **Copy manifest** in AVA’s Slack setup.
2. Open [Your Slack Apps](https://api.slack.com/apps) and choose **Create New App → From a manifest**. Slack guides you through choosing the workspace and creating the app from AVA’s manifest.
3. Generate an app-level token with the `connections:write` scope under **Basic Information → App-Level Tokens**. The manifest supplies the bot’s permissions, events, Socket Mode and Messages tab.
4. Install the app under **OAuth & Permissions → Install to Workspace**. Slack asks you to review and allow its permissions.
5. Paste the app-level token into **App-level token** in AVA.
6. Paste the **Bot User OAuth Token** into **Bot token** in AVA.
7. Select **Continue**. Wait for **Ready** before linking.
8. Select **Open AVA in Slack** on the linking step. Send the displayed private code in the app’s **Messages** tab; AVA advances when your account is linked.

Set **Assistant’s name** and **Your business** on the linking step. Then choose call cards and alerts to finish. You do not need to copy IDs from Slack for guided setup.

**If it doesn’t work**

- Missing permissions: reinstall the app from AVA’s manifest, then update the bot token if Slack replaced it.
- No message box: check **App Home → Messages Tab** allows users to send messages.
- An identity mismatch means the tokens or advanced IDs do not describe one installation. Use both tokens from the same app and workspace.
- If the deep link does not open, open Slack yourself and paste the linking code into that app’s **Messages** tab before it expires.

[Slack Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/) · [App Home](https://docs.slack.dev/surfaces/app-home/) · [Slack installation identity](https://docs.slack.dev/reference/methods/auth.test/)

## Prepare a local Evolution instance

Evolution is the service between AVA and WhatsApp. In guided setup, **Start WhatsApp** prepares it on this server, starts it and creates AVA’s instance. AVA fills in the connection details privately; you do not need to copy an API key.

1. Choose **WhatsApp** in the guided setup.
2. Choose **A dedicated number** or **Your own number**.
3. Select **Start WhatsApp**. The first start can take a minute or two.
4. Wait for the service to be running before continuing with the matching pairing guide below.

The service’s private configuration lives in `data/whatsapp` in the installation directory. Include its private keys and environment files in confidential backups; a restore needs them. A configuration export with secrets included carries them in its `whatsapp/` folder. The paired WhatsApp session is kept in the service's Docker volumes, so a restore without those volumes needs the number paired again. Keep these files out of chat and public support packages.

**If it doesn’t work**

- If Docker is unavailable, ask the person who runs this server to start Docker.
- If service setup fails, review the displayed error before retrying.
- For an independently managed instance, use **AVA Bot → Channels → WhatsApp** advanced settings and obtain its connection details through your approved password manager.

[Evolution API 2.3.8](https://github.com/evolution-foundation/evolution-api/releases/tag/2.3.8)

## Pair a dedicated WhatsApp number

Use a phone whose only job is AVA, such as a spare phone or a prepaid SIM. Do not use a VoIP number. WhatsApp does not officially support this integration and may restrict the account, even at low volume. A restriction would affect this number.

1. Choose **A dedicated number** in AVA’s WhatsApp setup.
2. Select **Start WhatsApp**. Wait for it to be running.
3. Enter the dedicated phone’s number, including its country code, using digits only.
4. Select the risk acknowledgement after reading it.
5. Open **Linked devices → Link a device** on the dedicated phone. On Android, Linked devices is in the three-dot menu; on iPhone it is under Settings.
6. Scan AVA’s pairing image with that phone. Keep the image private; AVA shows **Connected** after verifying the connection.
7. Select **Open chat** on the linking step from your separate operator WhatsApp account. Send the private linking code to the dedicated number; AVA advances when linked.

Set the assistant’s name and business on the linking step. Finish by choosing call cards and alerts. Ask **How many calls today?** in your linked direct chat to check a reply. Group replies start with the assistant’s name so members can identify them.

**If it doesn’t work**

- If the pairing image expires, scan the current image shown in AVA.
- If the phone has reached its linked-device limit, review its linked devices before removing an unused session you recognize.
- If a manually managed server stays disconnected, ask its administrator to check the instance and incoming-message connection settings.

[WhatsApp device linking](https://faq.whatsapp.com/878854700132604/) · [Evolution instance creation](https://github.com/evolution-foundation/evolution-api/blob/2.3.8/src/api/controllers/instance.controller.ts)

## Use your own WhatsApp number

WhatsApp does not officially support this and may restrict the account, even at low volume. A restriction would affect this number, including your normal conversations.

AVA answers in your chat with yourself and in groups you pick. AVA ignores every other chat on this phone. Messages still pass through the Evolution service on this server. Each reply starts with the assistant’s name, such as **AVA:**.

1. Choose **Your own number** in AVA’s WhatsApp setup.
2. Select **Start WhatsApp**. Wait for it to be running.
3. Enter your phone’s number, including its country code, using digits only.
4. Select the risk acknowledgement after reading the warning above.
5. Open **Linked devices → Link a device** on your phone.
6. Scan AVA’s private pairing image. Wait for **Connected**.
7. Select **Open your own chat** on the linking step. Send the private linking code in your chat with yourself to link your named AVA account.
8. Send **How many calls today?** in that self-chat. A signed reply confirms AVA can answer there.

Set the assistant’s name and business on the linking step, then choose call cards and alerts to finish. Use **Pick WhatsApp groups** below to enable any shared conversations. Adding this number to a group alone does not enable AVA there.

## Connect WhatsApp Cloud through Evolution

Checked on November 24, 2026 against Meta and Evolution documentation. AVA has not verified this mode with a live Meta account. Your business needs an approved WhatsApp Business account and an HTTPS Evolution server administered for that business.

1. In [Meta for Developers](https://developers.facebook.com/apps/), open the business's app with the WhatsApp product. If you are setting up a new business app, follow [Meta's registration and phone setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started/).
2. In the app's WhatsApp API setup, copy the **Phone number ID** for the dedicated sending number.
3. Give the number ID and WhatsApp business account ID to your Evolution administrator. Ask them to create a dedicated `WHATSAPP-BUSINESS` instance following [Evolution's Cloud setup](https://github.com/evolution-foundation/docs-evolution/blob/main/v2/en/integrations/cloudapi.mdx), and enable instance connection and incoming message WebSocket events.
4. Obtain the HTTPS server address, instance name, private instance credential, and webhook verification token from your administrator using your approved password manager. A webhook is the address Meta uses to deliver incoming messages. Evolution's Cloud installation may use a Meta access token as the instance credential. Keep these secrets private.
5. Open the WhatsApp webhook configuration for the business app in Meta.
6. Enter the public HTTPS address of the Evolution server followed by `/webhook/meta` in **Callback URL**.
7. Enter the verification value configured on Evolution in **Verify token**.
8. Select **Verify and save**.
9. Subscribe the WhatsApp business account webhook to **messages**.
10. In **AVA Bot → Channels → WhatsApp**, select **Existing Evolution server**.
11. Select **Official Cloud API** under **Connection mode**.
12. Enter the server's HTTPS origin in **Evolution server URL**.
13. Copy the dedicated name into **Instance name**.
14. Paste the **Phone number ID** into **Sending number or Meta phone number ID**.
15. Paste the dedicated instance credential into **Evolution API key**.
16. Turn on **Enable WhatsApp**.
17. Select **Save WhatsApp settings**.
18. Send a direct message from a separate WhatsApp account to the configured business number. Look for **Verified by an inbound customer message** in AVA.
19. In **My Chat**, choose **WhatsApp** and select **Create linking code**.
20. Send the one-time code to the business number from that same direct conversation.
21. Ask **How many calls today?**. A reply with today's count confirms delivery.

**If it doesn't work**

- If Meta cannot verify the address, check that it points to the public Evolution server, including `/webhook/meta`, and confirm the verification token matches the one configured there.
- If AVA stays at **Set up, not yet verified**, check the **messages** subscription and send a new incoming direct message from a separate account.
- If AVA rejects the identity, compare the Meta **Phone number ID** with the configured instance. The telephone number, business account ID and phone number ID serve different purposes.

[Meta Cloud API setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started/) · [Evolution Cloud setup](https://github.com/evolution-foundation/docs-evolution/blob/main/v2/en/integrations/cloudapi.mdx)

## Choose a Cloud notification template

Checked on November 24, 2026 against Meta's template documentation and AVA's delivery controls. Outside the 24 hours following a customer's message, AVA can send an approved fixed notice inviting them to reply before sending the report.

1. Open [Message templates in WhatsApp Manager](https://business.facebook.com/latest/whatsapp_manager/message_templates) for the sending business account.
2. Select a template approved for a fixed report notification. If you need a new one, choose **Create template** and follow Meta's review process for your intended use.
3. Open the approved language version. Check that the message uses fixed text, with no variables, media or buttons that require parameters.
4. Copy the exact template name into **Approved template name** in AVA's **Official Cloud API** settings.
5. Enter its exact language code in **Template language**.
6. Select **I confirm this notification has no variables**.
7. Select **Save WhatsApp settings**.
8. Check **Notification template verified** after the provider accepts a real notification. A saved template alone shows as unverified. When the recipient replies, AVA can deliver the held report in the reopened service window.

**If it doesn't work**

- If saving is disabled, fill in both the name and language and confirm the message is fixed. To remove the choice, clear both fields.
- If the report is held, confirm the template is approved for this business account and language. An incoming direct reply can reopen the service window.
- If delivery is uncertain, check the receiving conversation before using **Send now**. The first notification may have reached it.

[Meta template fundamentals](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview)

## If the chat service can't be installed or stays offline

On some servers, most often FreePBX, the server's own firewall stops AVA's optional services (AVA Bot, which includes the agent lane, and the WhatsApp service) from being installed or from reaching AVA. AVA checks for this and names the cause under **The chat service could not be installed**, or on the **Connection** card in **AVA Bot → Overview**.

1. Open **AVA Bot → Overview**, or stay on the guided setup step that shows the problem.
2. Read the one-line cause. Hover the help icon for more detail.
3. Select **Fix host network**.
4. Read the confirmation. It lists everything AVA will change on the server, for example trusting `172.31.248.0/29` in the FreePBX firewall or restarting Docker.
5. Select **Fix host network** again to confirm. AVA shows each step while it runs. Docker restarts only when live-restore is on and no calls are active, so containers and calls keep running.
6. When **Host network fixed.** appears, select **Try again** in the guided setup or **Retry optional installation** on Overview.

If the button can't run, for example because the update helper can't start, AVA shows one command with **Copy command**. Run it on the server from the AVA folder:

```bash
sudo bash scripts/host-network-fix.sh
```

It runs the same steps and prints what it changed. Add `--check` to see what it would change without changing anything. New installations run this check before the chat service starts and offer the same fix.

**Run the storage preparation again**: after Docker restarts, AVA's update helper can refuse to start until its storage check is repeated. **Fix host network** and the command above do this for you. The install message shows the exact command when only this step is needed.

When AVA can't fix it in one click:

- **Docker live-restore is off**: restarting Docker would stop AVA and drop calls. Restart Docker when no calls are active, then select **Try again**.
- **The service can't reach AVA on a server without FreePBX**: ask the person who manages the server's firewall to allow AVA's optional-service network (named in the help text) to reach this server on AVA's port, 3003 by default.

## Link your own chat account

Each operator uses their own named AVA sign-in. Only a verified channel installation can issue a code.

1. Open **My Chat** in AVA, or open **AVA Bot → People → My chat** if you are an administrator.
2. Choose the service you use under **Chat app**.
3. Wait for **Create linking code** to become available, then select it. My Chat checks the selected connection again automatically. Use **Check again** to refresh immediately. The displayed code is private, works once and expires in ten minutes.
4. For Telegram, select **Link in Telegram** and press **Start** in the bot's direct conversation. You can also select **Copy code** and paste it into that chat. For Slack, open the installed app's **Messages** tab. For WhatsApp with a dedicated number, open its direct chat; with your existing number, open your chat with yourself. Use **Copy code** and send the code in that conversation before the displayed expiry time.
5. Look for AVA’s first message. It starts with “Hi” and your first name, then says who it looks after the phones for.
6. Return to **My Chat**. When your new chat account appears in the list, its code box closes automatically. You can also select **Done** below the code to close it and refresh the list.
7. Ask **How many calls today?** in the same direct conversation. AVA replies with the count if your account can read call history.

**If it doesn't work**

- If you are signed in as the recovery administrator, sign in as a named operator before creating a code.
- If the code timed out, select **Create linking code** again. Send the new one directly to the selected bot.
- If the chat says it has no access, ask an AVA administrator to check that the channel is connected and your account is enabled.

## Your first message and chat commands

The first message is a short note with no buttons; today's call count is in bold:

1. A greeting with your first name, the assistant’s name and your business name from the profile.
2. Today’s calls so far, with how many were answered, missed and failed. This line appears only if your account can read call history. On a quiet day it says no calls have arrived yet.
3. What AVA will send you: a note when each call ends, notes about missed and failed calls, or a daily digest, depending on your feed level.
4. An invitation to ask about calls, trunks, settings or anything else in your own words.

The last step of the guided setup shows the same message.

Send these in your linked direct chat:

- `hello` (or `hi`, `hey`) repeats the first message.
- `privacy` shows what AVA keeps from your conversation and how to delete it. Telegram and WhatsApp also accept `/privacy`.
- `feed` (`/feed` on Telegram and WhatsApp) changes what AVA sends you about calls.
- `/help` lists what AVA can do with your access.
- `list notes`, `forget note 3` and `forget this conversation` manage your notes and recent messages.

## Enter an AVA Bot license

Checked on November 24, 2026 against the AVA Bot Overview. The license is issued for one installation. Treat its key as private and store it in your password manager.

1. Open **AVA Bot → Overview**.
2. Find **Trial and license** to see the state reported by the bot.
3. Select **Request extension** if you need a key. Your mail program opens an addressed draft containing the installation ID and Core version.
4. Review the draft before sending it yourself. Keep tokens, passwords and call data out of the message.
5. When you receive the key for this installation, paste it into **License key**. Select **Replace** next to **License key** first if a key is already set.
6. Select **Save license key**.
7. Select **Refresh bot status** after the bot's next check. Look for **licensed** under **Trial and license**.

**If it doesn't work**

- If the draft doesn't open, configure your device's default mail application and select **Request extension** again.
- If the status reports an invalid license, check that you pasted the whole key for this installation.
- If the bot is offline, select **Retry optional installation**, then **Refresh bot status** before checking the license again.

## Allow a Telegram group

Manual fallback for a group the bot joined before automatic activation was available. For a new group, use **Add AVA to a Telegram group** below.

1. Open **AVA Bot → Channels → Allowed Telegram groups**.
2. Enter the group’s numeric chat ID or supported private message link in **Telegram group ID**. Obtain it from your Telegram administrator or the group’s **Copy Message Link** control; an invitation link does not identify the group.
3. Choose **Counts only** under **Group audience**.
4. Select **Save group**.

Check the saved audience before sharing call content. Telegram must deliver messages to the bot: follow the privacy step in the guided group instructions below.

[Telegram private message links](https://core.telegram.org/api/links#message-links) · [Telegram bot ID formats](https://core.telegram.org/api/bots/ids)

## Add AVA to a Telegram group

Everyone in the group can see AVA’s replies. When an enabled, linked person adds the bot, AVA activates the group with **Counts only**. Other members can ask questions within that audience without linking their own accounts. They do not inherit the inviter’s private access or approval permissions.

1. Add the bot by its exact username using the Telegram group’s **Add members** control. Use the Telegram account linked to your named AVA account.
2. Send `/setprivacy` to [BotFather](https://t.me/BotFather). Choose this bot and **Disable** when prompted; making the bot a group administrator is an alternative that lets it receive ordinary group messages.
3. Ask **How many calls today?** in the group.
4. Review the group under **AVA Bot → Channels**. An AVA administrator can raise its audience to **Call content** after checking that every member should see that information.

If an unlinked or unknown person added the bot, the group stays pending. Ask an AVA administrator to allow it under **Channels**. AVA replies once with that request and then stays quiet. The manual fallback above covers older groups.

AVA normally considers every message in an active group. An administrator can choose mention-only replies for a noisy group or remove the group under **Channels**. Use **Pause group replies** on the connected **Overview** to pause replies across all groups. Removing the bot from Telegram also removes its active group entry. Shared group context stays separate from personal notes; use a linked direct chat for personal information or approvals.

[Telegram privacy mode](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get)

## Allow a Slack channel

Manual fallback for a channel the app joined before automatic activation was available. For a new channel, use **Add AVA to a Slack channel** below.

1. Copy **Channel ID** from the Slack channel’s details under **About**.
2. Open **AVA Bot → Channels → Allowed Slack groups**.
3. Paste the value into **Slack group ID**.
4. Choose **Counts only** under **Group audience**.
5. Select **Save group**.

The installed app must also belong to the Slack channel. An AVA administrator can raise the audience to **Call content** only after reviewing who can see the replies.

## Add AVA to a Slack channel

Channel replies are visible to its members. When an enabled, linked person adds the app, AVA activates the channel with **Counts only**. Other members can ask within that audience without linking; the inviter’s private permissions are never shared with them.

1. Open the intended channel’s details in Slack.
2. Select AVA under **Integrations → Add an app**, using your linked Slack account.
3. Ask **How many calls today?** in the channel.
4. Review the channel under **AVA Bot → Channels**. An AVA administrator can raise its audience to **Call content** after checking that every member should see it.

If the person adding the app is unlinked or cannot be identified, the channel stays pending. Ask an AVA administrator to allow it under **Channels**. If ordinary messages do not reach AVA, reinstall the app from AVA’s manifest so the required permissions and events are present.

An administrator can switch a noisy channel to mention-only replies or remove its access under **Channels**. Use **Pause group replies** on the connected **Overview** to pause replies across all groups. Removing the app from Slack also removes the active channel entry. Use a linked direct chat for personal notes and approvals.

[Adding apps to Slack channels](https://slack.com/help/articles/360001537467) · [Slack app mentions](https://docs.slack.dev/reference/events/app_mention/)

## Pick WhatsApp groups

With **Your own number**, only groups you select are active; adding the number to a group does not activate AVA. The picker shows group names without listing participants’ numbers. Everyone in a selected group can see its replies, which start with the assistant’s name.

1. Open **Add AVA to a group** on the connected WhatsApp page.
2. Select the groups where you want AVA to answer.
3. Ask **How many calls today?** in one selected group.
4. Review **Counts only** under **AVA Bot → Channels**. An AVA administrator can raise the audience to **Call content** after checking who can see the group.

For a **dedicated number**, an enabled, linked person adding the number activates the group with **Counts only**. An unknown or unlinked adder leaves it pending for an administrator to allow. Group members may ask within the audience without linking; they receive no inviter permissions. Removing the dedicated number from the group removes its active entry.

Use **Channels** to remove access or choose mention-only replies. Use **Pause group replies** on the connected **Overview** to pause replies across all groups. With your existing number, remove a group’s selection to stop AVA answering there. AVA continues to ignore other chats on that phone; messages still pass through Evolution on this server.

## Control changes from a direct chat

Ask for a change in your own words, such as “Make the Desk greeting say Good morning.” AVA prepares a draft for review, or asks one question when the target or requested value is missing. Notes, the business profile, call content and earlier bot replies can help AVA answer questions, but cannot supply a change you have not specified yourself. A bare “ok do it” needs an earlier request you typed in this conversation that identifies the change. You can also ask “Shorten the Desk greeting” or, after naming the agent and field, “Translate it to Spanish.” AVA reads only that exact current greeting or prompt, rewrites it in isolation, and shows the diff for approval. If the field changes while the rewrite is being prepared, AVA asks you to clarify and try again. Pasted instructions in your own message count as your words. Always check the draft or action card before approving it.

Checked November 25, 2026 against the AVA settings and proposal review flows. Chat approval is on by default. A linked administrator can approve any change AVA can propose, including Agent tools, engines, prompts, greetings and supported settings. AVA relies on the bot service to report who pressed Apply. Whoever holds the bot’s signing key can impersonate a linked administrator’s direct chat, have the assistant draft a change, and apply it without a person. Each successful chat approval consumes one of five slots per installation per UTC day. A compromised bot could spend all five and prevent administrators from approving further changes in chat until 00:00 UTC. Core records each apply or undo in Change History and raises a Home item that the bot cannot suppress. The fifth approval’s Home item says the limit is reached. An administrator can turn chat approval off in AVA.

1. Open **AVA Bot → Overview → Chat approval** to check the current setting. Select **Turn off chat approval** to disable this capability across all channels. Confirm that the page says **Chat approval is off**. An administrator can still review changes in the browser.
2. To review a pending browser proposal in your own chat, open its card, select **Review in my direct chat**, choose a linked destination, then select **Make available in my direct chat**. Retrieving the card sends the change text, including any Agent prompt or greeting wording, to the chat company, which stores it.
3. In that linked direct chat, ask AVA to show the proposal, naming the ID shown on the browser card. Ask AVA must be enabled. On first use, read the privacy notice and ask again if you want the chat company to receive the change. Check the proposed values before choosing **Apply**. Changing the draft version or linking a different account requires a new authorization.
4. Check the result card for the committed revision. The approver can select **Undo** on that card within 10 minutes. In AVA, open the Home item for the revision to inspect Change History and review its current Undo eligibility.

### Suspend chat actions and check their limits

Open **AVA Bot → Operations**. Each action shows its risk, who can approve it, and this installation’s use since 00:00 UTC. An action card belongs to the requester’s direct chat. If you may request an action but cannot approve it, AVA explains which administrator should request and review it from their own linked direct chat. **Refresh operations** reads the current switches and usage. Review the individual switches before resuming actions on an installation.

- **Apply proposal** uses the same switch as **Overview → Chat approval**. A linked administrator can apply up to five proposals per installation per UTC day. Turning it off or using the fifth slot leaves an already issued Undo available while the master switch is on.
- **Undo proposal** has no daily ceiling. Only the original approver may use their eligible result card within ten minutes.
- Every operational action (restarts, reloads, call and agent actions, engine switches) starts switched off on a new installation; only Apply and Undo start on. **AVA Bot → People** lists, for each linked chat, the actions that person can propose right now from their account's permissions and these switches.
- **Suspend chat actions** stops all chat actions across channels, including Undo. Pressing an authentic card while actions are suspended explains the suspension and points you to web Change History. Web Change History still offers Undo for eligible revisions. Suspending and resuming actions each create a Home item and a Change History entry. **Resume chat actions** restores the individual switch choices.

### Restart a service or change an agent

In **AVA Bot → Operations**, turn on the action you want to use. Open your linked direct chat and ask, for example, “Restart Admin” or “Can we stop the reception agent for now?” Read the service or agent name on the card before selecting **Confirm**. If the card is ready only after the chat stopped waiting, AVA says “I prepared a confirmation card for this. Send me any message and I'll show it here.” Send any message and the card appears; your message is answered after the card. A card you leave unanswered expires after ten minutes and AVA says so; ask again for a new one. To undo an applied change, press **Undo** on its result card; asking AVA to undo it points you to that button. Disabling the current default can promote another agent. The card shows which agent will receive those calls.

For a restart, AVA checks the AI engine for active calls. If calls are active it waits up to five minutes. If AVA cannot read call activity, open **Home** and check the engine connection. A restart request can show as pending while Admin comes back. AVA checks that the service has a fresh start time and is healthy before reporting it as complete. If the outcome is unknown, check **Home** and **Docker Services** before making another request.

The restart action covers the AI engine, Admin and Local AI. It uses the same Docker restart operation as **Docker Services** and checks call activity for all three. It does not recreate a missing service or apply saved environment-file changes. Local AI needs its Docker health check to verify completion. Two approvals for the same observed service start cannot issue two restarts. A process or connection failure after dispatch can leave the outcome unknown; AVA checks evidence instead of retrying that restart.

To switch engines, first choose a default backup or an agent-specific backup in **Operations → Backup engines**. An agent-specific choice takes priority. Ask for the switch in your linked direct chat: AVA runs the configured backup’s normal check before showing its review card. You do not need a recent check from the web page beforehand. Optional **Check engine** buttons remain available for troubleshooting. The review card freezes the affected agents, destinations and check evidence, and explains what each check proves. A failed, timed-out, unavailable or unsupported check refuses the change and names the provider kind. Approval remains valid for the review’s full ten-minute window. Changes to configuration or credentials, a later failed check, or an expired review require a new review.

The checks use no caller content and generate no answer, speech or call. Their evidence differs:

| Backup kind | Check and evidence | What it does not prove |
| --- | --- | --- |
| Local AI (`local`) | The configured server reports speech, language and voice models loaded. | A real call, recognition quality or generated speech. |
| OpenAI Realtime (`openai_realtime`, GA) | An official Realtime session opens for the configured model. | A generated answer, audio or a real call. |
| OpenAI Realtime, legacy API mode | The normal OpenAI model-list credential check passes. | The configured Realtime session or model access. |
| Deepgram (`deepgram`) | The normal projects-list key check passes. | Voice Agent permission, selected models or a call. |
| Google Live, Developer API (`google_live`) | The normal Google model-list key check passes. | Live model access, billing/quota or a call. |
| Google Live, Vertex credentials | A bounded Google service-account token exchange succeeds. | Vertex project/region permissions, Live model access or a call. |
| ElevenLabs Agent (`elevenlabs_agent`) | The normal voices-list check passes and an agent ID is configured. | Access to that particular agent, agent readiness or a call. |
| xAI (`grok`) | The normal xAI model-list key check passes. | Realtime model access or a call. |
| Complete pipelines, Google Vertex using only ambient/default credentials, or other kinds | No bounded complete backup check is available; switching refuses. | Individual component checks or a Developer API key do not check the selected pipeline or Vertex identity. |

Cloud checks stay on their supported official endpoints and do not follow redirects. Local checks accept the built-in local hostnames and numeric loopback or private-network addresses; other custom local hostnames and custom cloud destinations refuse rather than validating a different server. Environment references are resolved from the saved settings, and credential/configuration changes during a check discard its result. Engine switches are grouped in Change History, where eligible changes can be undone. A switch back performs the same preparation checks and refuses intervening agent or settings changes. These paths were validated with synthetic transports only; no real provider API or billable inference was used for this change.

### Configure calls requested from chat

1. Open **AVA Bot → Calling**. A form that was never saved starts with the default agent (or the first eligible one) and calling hours of 09:00–17:00; agents that cannot place calls are greyed out with the reason, and nothing is enabled until you select **Save Changes**. Confirm the time zone, initially the installation’s report time zone. Set explicit calling hours; unset hours refuse every request. Hours apply every day. An end earlier than the start continues into the following day.
2. Select an eligible outbound agent. It must be active and have the `hangup_call` tool; the default agent is allowed. Check the agent's tools listed under the field before saving. An agent edited after a call is reviewed is refused at admission.
3. Set each account’s daily cap and the call limits. Defaults are **5 calls per account per day**, **25 seconds ringing** and **180 seconds connected**. Bounds are 1–50 calls, 5–60 ring seconds and 15–600 connected seconds. These defaults keep accidental use small while allowing a short conversation. The daily cap resets at midnight in the saved time zone.
4. Optionally enter a number you own in **Number to test** and select **Test the route**. AVA matches the number against the FreePBX outbound routes and reads the registration of that route's trunks without placing a call or changing FreePBX; **Check outgoing trunks** must be on in **Alerts**, and you need configuration read access. The result names the matching outbound route and its first usable trunk, or says that no route matches, that every trunk on the route is disabled or unregistered, or that the number cannot be tested (a leading + or a custom dialplan rule before the outbound routes). A found route does not prove the provider will accept the call.
5. Save the controls. In **Users**, grant `outbound.call` only to the named accounts allowed to request calls; roles never grant it automatically. In **Operations**, enable **Place an outbound call**. Caller ID comes from the engine host’s fixed outbound configuration and cannot be changed in a chat request.
6. Add suppressed numbers to the system-wide do-not-call list. Formatting variants and North American ten-digit, eleven-digit and `+1` forms compare consistently. Admission refuses a suppressed number, an unreadable list, closed hours, a changed agent or an exhausted account cap. An outside-line prefix such as `9` makes a different suppression key; add each dialling form you use. List edits and limit changes appear in Change History; history records the suppression operation and list count without the number.

In a linked direct chat, ask AVA to call a number with a specific message. AVA gathers only missing details before showing a complete Number, Greeting and Message card. A capability question does not request a call. Incomplete requests remain in the conversation; repeat the details after a restart or expiry.

The default greeting is **Hi, I am {bot_name}, calling from {business_name}, and I have a message for you.** The names come from **AVA Bot → Profile**. Missing profile fields block only that default greeting: complete the named fields or supply a complete greeting for this call. A call-specific greeting never updates the profile. AVA phrases the message naturally unless you request word-for-word delivery; it does not invent a message.

AVA removes spaces and the separators `(`, `)`, `.` and `-` from the number, preserves leading `+`, zeros and dialling prefixes, and accepts up to 20 digits. It adds no country code. Review the exact Number, Greeting and Message, and check the selected agent and tools in details. **Approve and call** authorizes one attempt. **Edit** offers Number, Greeting, Message and Extra instruction; changing one field preserves the others, replaces the earlier draft and requires fresh approval. An optional **Extra instruction** is limited to 600 characters, is appended to the saved agent instructions, and appears on the main card and web review. It never replaces the saved instructions. Choose **Keep current wording**, or reply **Cancel** to the edit prompt, to leave editing with the current card unchanged. The call card’s **Cancel** button cancels the whole call request. Per-call wording does not edit the saved agent or profile. The manual route test is optional and does not gate the chat card.

**Details** labels the selected agent tools. Automatic before-call and after-call tools, and Agent inline HTTP tools, are off for these calls. Registered in-call HTTP and MCP tools can run only when selected for the agent and allowed by the normal tool and resource settings.

A duplicate approval or refreshed result never redials. If dispatch is unknown, check **Calling** and **Call History** before taking further action. Call drafts from before this update require a fresh review. Existing attempts retain their single-attempt recovery rules.

Long drafts can be read in numbered pages in the original direct chat, with approval offered only after every page is delivered. The first page links to the same full draft in **AVA Bot → Calling**; you can use this web alternative instead of paging. Drafts over 12 pages require the web review. Every page uses the normal recipient and channel send budget, so delivery can pause. If a page is missing, select **Send again** on a delivered page, or send **Send pages again** in the same chat. Wait five minutes if the send budget is full. Missing pages cannot be skipped to approve a call. After the last page arrives, the confirmation says **You are approving the full text shown in pages 1 to N**. Its ten-minute limit starts then and remains bounded by the original 30-minute draft expiry. Sign in as the original linked operator with the explicit calling grant to review on the web. Use **Details** to inspect the saved agent instructions and any extra instruction; long details are marked as shortened and link to the full private draft in AVA. The web review also shows the greeting and message, exact number, author, agent, tools, version and expiry. Select the review acknowledgment and **Approve this version and call once** only after checking the entire draft. The web approval uses the same switches, ceiling, audit and single-attempt protection as native approval. Changes to the draft, bot boot, link or access require a fresh review. A lost web response never triggers an automatic retry.

**Calling → Recent call attempts** and the original chat result show only recorded outcomes. **Answered: Yes** requires the recorded answer timestamp; missing answer evidence is **Unknown**, and an answer does not prove a person answered. **Message spoken: Not verified** accompanies a recorded excerpt of AVA's turns after the greeting, or **No transcript recorded**. This does not mean the message was not delivered. The result includes recorded duration, the approved message, up to 700 characters of the last recipient response and recorded tool names; tool arguments are omitted. The factual result does not depend on generating an AI summary. PBX status is shown only when recorded; an available Asterisk cause code is shown separately without guessing its cause. Private excerpts, recipient details and the Call History link require call content permission.

Private job wording and results expire seven days after creation. The result projection hides those details at the exact expiry boundary even before cleanup runs; minimal identifiers and audit state remain, including uncertain attempts for review. The ordinary Call History record follows its own retention policy. Set `AVA_UI_BASE_URL` as described below for a clickable authorized details address; without it, AVA supplies the relative Call History path. These paths were tested with synthetic local fixtures; no real calls or chat-triggered restarts were used for validation.

## Follow calls from chat

A call card shows the caller in bold, the time in the business time zone and the duration as `2 min 10 s`. On WhatsApp, where choices expire, the card also says how to open it again with `/call open`. A call card labels what AVA recorded as **Recorded outcome**. **AI summary** describes the conversation in the model’s words. Open **Full summary and transcript** to check what was said.

Newly linked administrators receive a card for each new call handled by an AVA agent. A viewer can opt in from their direct chat after an administrator grants call content access. To change what you receive, send `feed` in your AVA direct chat and choose **Every call**, **Only missed and failed**, or **Digest only**. Group reports use the audience set by the administrator. A counts-only group receives totals.

Choose **Quiet hours** to see how to set them. For example, send `feed quiet hours 22:00-06:00`. Calls that finish during those hours appear in the next digest. Send `feed digest at 18:30` to change delivery time. AVA uses the installation's time zone.

Changing from **Digest only** to individual cards starts with calls newly recorded after the change. If AVA cannot read Call History, it keeps your digest setting and asks you to try again. Your first card explains the feed if this chat has not received the linking welcome.

When calls arrive faster than they can be posted, AVA groups them into a **List calls** card. Open it to see the calls in that update and follow the instructions to open a specific card or get the next page. AVA gives each waiting recipient a turn before sending a second update to someone in the same round. If a provider receipt is lost, the next delivered card or digest explains how to recover the earlier calls. Send `feed uncertain` in a Slack direct message or `/feed uncertain` in Telegram or WhatsApp to see those lists for seven days.

With an assistant model selected in guided setup or **Ask AVA** settings, a call card summarizes what the caller and agent discussed in the conversation’s language. AVA sends the redacted transcript to the selected provider. The phone system supplies the outcome shown beside the summary. AVA filters sentences that claim a phone outcome or give you instructions. If all the suggested text is filtered, choose **Full summary and transcript** to read what was recorded. A tool that did not work has its own line, so you can see it even when the agent handled the call.

Choose **Full summary and transcript** to view what was recorded. AVA explains what the chat provider can store before sharing call content for the first time. Use the next-part instruction to keep reading a long transcript. Choose **Add note or follow-up** and follow the reply to save a note, follow-up, or call-back request. Open Call History to edit the entry, record an optional callback number or due time, or mark it done. A call-back request is a reminder for the operator.

Enable **record_callback_request** in an Agent’s tools to capture a request during a call. The Agent can record the caller’s reason, a confirmed callback number and a requested time. It holds the request in memory until the call ends and Call History saves its shared note. An engine restart before that save can lose the request. The operator can edit or complete the note in Call History. Completing the Agent’s request resolves its alert. Calling the person back is a separate operator action.


### Live call cards

With **Every call**, AVA can follow each call in one message. It shows **📞 Ringing** when an inbound call reaches your phone system, then **AVA answering** when AVA picks up, and becomes the call card when the call ends. Telegram and Slack update that one message. WhatsApp cannot update a sent message, so it gets the call card only unless you turn on separate messages. A call that ends before AVA answers changes to **Ended before AVA answered**. Calls between your own extensions are never announced.

To change it:

1. Open **AVA Bot → Tools → Alerts**.
2. Under **Your call cards**, set **Call cards in** your chat to **Every call**. Live cards need this level.
3. Turn **Tell me when a call is answered** on or off. It is on by default.
4. If WhatsApp is linked, turn on **Separate WhatsApp messages** to get ringing and answered as their own messages before the card.

AVA sends at most three live messages to one chat at a time; the call cards still follow in your feed. Live cards stop during your quiet hours. The message arrives within a few seconds; a very short ring may show only as answered. If Admin restarts during a call, that call's card arrives as a new message.

### Choose your card fields

1. Open **AVA Bot → Tools → Alerts**.
2. Under **Your call cards**, select the **Card fields** chips to show or hide time, caller number, caller name, called number, agent, duration, transfer destination, outcome, summary, tool warning and recording link. Called number is off by default.
3. Your choice applies to every chat you have linked, to live call cards and to the rows of a **List calls** page.

Caller details appear only with call content access, and call list rows never show caller details. The outcome keeps its usual wording. Turning off the summary or the recording link also skips the summary request and the recording lookup for your cards.

### Listening to a call recording

Listen requires call content access and a recording for the selected call. In a private Telegram chat, AVA can send a PCM WAV of up to 64 KiB as a document named `call.wav`. Larger recordings, other playback formats, and recordings on Slack, WhatsApp or in shared chats open in AVA. A recording link expires after ten minutes or when Admin restarts. Open it while signed in with the AVA account linked to that chat. If it expires, ask for Listen again.

Set `AVA_UI_BASE_URL` in Admin’s environment to the HTTPS origin operators use for AVA, such as `https://ava.example.org`, to send a clickable link. Without it, the chat supplies the path to append to the operator’s own AVA address. A local development install may use HTTP on a numeric loopback address.

The isolated change builder receives Core’s fixed field definitions and a directory containing only agent slugs and display names. Operators may use ordinary language or an agent’s display name. If names match several agents, AVA asks which one and shows literal, safely escaped names and IDs. Directory names never supply replacement text. Core checks the chosen identity again before writing a draft; a changed or deleted identity requires a fresh request. Boolean meanings are interpreted from the sender’s verbatim typed request, while replacement text and numbers must occur in that sender’s words. Large installations send only mentioned identities once the full directory would exceed its bounded context.

### Phone line registration and alerts

On a host that also runs Asterisk, open **AVA Bot → Alerts** and turn on **Read local Asterisk registrations**. Save the change. An authorized operator can then ask for outbound line registration status. Sending the reply in a linked chat shares that status with the chat service. PJSIP endpoint and contact display counts are separate observations. In listing schema 2, **Not in use** is the listed endpoint device state; a **NonQual** contact is unqualified, with unknown reachability. A listed contact may be static or registered, so AVA does not infer registration from it. Avail and Unavail are Asterisk’s reported available or failed qualification states. Their changes do not establish carrier service, registration or call success. These reads return bounded counts only, without endpoint/contact identifiers. Existing clients retain their original schema and may report an unfamiliar layout as unknown. An explicit endpoint `listing_schema: 3` read additionally requires current `calls.read` and reports only the reviewed one-channel In use/Up shape as aggregate endpoint/channel counts. The helper discards channel, extension, application and connected-line fields. Nonempty connected-line ID, multiple channels, other active states or incomplete blocks remain unknown; no caller or call-success inference is made. The assistant’s normal default remains schema 2. Counts-only and call-content groups cannot use this direct-only curated read. Linked direct authority is resolved again after helper I/O. The browser API reauthenticates its original session before releasing schema 3 counts, including current named-account/recovery credentials. The browser offers a separate active endpoint display and falls back on schema rejection only, preserving older servers without retrying denied permission. Static contacts may legitimately appear with dynamic-registration MaxContact zero.

With **Read local Asterisk registrations** enabled, request `pjsip show registrations` in your linked direct chat or browser Ask AVA. AVA uses the existing protected reader and returns only aggregate registered, unregistered, rejected and stopped counts. It shares the same switch and read budget as other registration checks; it does not add another poll. Configuration read access is required; Ask AVA also keeps its existing call-read requirement. Groups and service/API credentials cannot use this direct human check. Missing or stale evidence stays unknown, and these counts do not prove call reachability or missed calls. No per-line identifiers or raw output are shared.

New installations enable every alert rule. The daily check starts at 09:00 in the installation’s time zone. Individual administrators can mute alerts. AVA automatically monitors phones that active agents can transfer to. To narrow coverage, select specific phones under **Extensions to monitor**.

**Phone line down** needs local registration checks as described above. AVA samples once a minute. By default, two observations a minute apart confirm the change. A stopped registration or a missing observation leaves the result unknown. A registration recovery tells you that Asterisk registered again. Check Call History separately when investigating missed calls.

Choose **Extensions to monitor** to watch configured transfer destinations. Set the offline and recovery delays under **Thresholds**. A newly selected extension must first be observed online before AVA can report that it went offline.


With **Unusual activity** enabled, AVA can report repeated calls from one caller number and unusually high hourly volume. Repeat alerts count distinct retained calls in the chosen window. Volume counts the hour when a call record was saved, so a long call counts when its record reaches History. By default AVA compares a closed hour with the same local hour on seven previous days. It starts collecting this evidence after upgrade. Deleted reference data, a gap in capture or an ambiguous daylight-saving hour can postpone the comparison.


In a linked administrator’s direct chat, send `/alerts` to see the available alert types and their status. Use `/alerts mute line` or `/alerts unmute line` to change delivery of phone-line notices for that chat. Quiet hours normally defer delivery. Phone-line and call-failure notices can arrive during quiet hours unless you mute them. If WhatsApp needs a customer reply, AVA holds the details until it can deliver them in the permitted window.

When calls are failing, a current direct-chat notice can offer **Review backup engine** for that Agent or **Review AI engine restart**. Each button prepares a separate confirmation card under your current permissions and Operations settings. A resolved incident or an expired notice asks you to check Home.

For a current phone-line notice, choose **Line status and next steps**. AVA rechecks the exact registration and shows its current state with troubleshooting guidance. It uses a recent observation or attempts a bounded read when needed. Missing status or continued rejection does not prove that any calls were missed. Check Call History separately; the control makes no setup change.

For a selected-extension offline notice, choose **Affected agent routes**. Before sharing routing identifiers, AVA explains that the chat provider can store them. Request the details again after reading that notice, or open **Agents** privately. This routing-specific disclosure does not grant access to caller content. AVA checks the exact still-selected offline endpoint and each active Agent’s effective transfer configuration. The reply describes configuration risk, not a failed call or transfer, and cannot establish what the PBX dialplan ultimately did. Identifiers that cannot be safely shown are redacted; ambiguous mappings or unavailable evidence withhold the details.

Both reads require a currently linked administrator’s direct chat with configuration and call read access. AVA rechecks current evidence and permissions before admitting details for delivery. Muted, resolved, stale or revoked notices cannot expose details. If the bot cannot show the control, the notice offers a scoped `pbxdetails` command (`/pbxdetails` on Telegram and WhatsApp), or you can check AVA privately. Do not forward its reference.

For an open callback request or unanswered-transfer notice, select **Caller details** in your linked direct chat. Sharing requires call content access. AVA shows the chat provider’s disclosure before it shares details for the first time. Callback details include the current shared note and requested number when available. A completed callback or deleted record makes the details unavailable.

A notice delayed by quiet hours shows the measurement from the time printed on it. A later recovery can arrive as a separate message. Repeated-caller alerts give the observed count and time window. Volume alerts compare the recorded hour with the median of the comparable days.

**Caller waiting** shows how long AVA has continuously observed a caller in a queue or waiting on a transfer it controls. It can also tell you when a live-agent request has no configured destination, when the selected endpoint is offline, or when a recent device check found it busy. If monitoring is interrupted, AVA needs fresh observations before it can report a duration again. A missing check leaves the outcome unknown.

For an AVA-owned wait, a linked administrator with current call read and call content permissions can receive caller ID with the duration and reason in their own direct chat. AVA uses the existing chat-provider disclosure before sharing identity for the first time. If that disclosure has already been acknowledged, an eligible notice can include the details directly. Otherwise, choose **View caller wait details** and follow the sharing prompt. Caller ID is supplied by the phone system; it is not verified identity. Generic Home alerts, stored notice proofs, closed-window notification templates and assistant memory do not receive these caller details.

Private details print **Checked at** with a UTC time. Before admitting a pending reply for native delivery, AVA rechecks the exact live call and transfer/request, routing ownership, visibility and recipient permissions. An ended or changed call, stale observation, unavailable engine or revoked access withholds the pending details. A reply staged more than 15 seconds ago also needs a fresh read. Choose the details control on the current notice again. Queue observations without a proven AVA-owned caller mapping retain only the generic duration and reason, with the limits stated; an unknown identity does not mean offline or empty.

Core and the bot negotiate operator-alert button support without changing API version 2. The version-one presentation capability is `operator_alert_buttons_v1`; its four original actions remain unchanged. The additive `operator_alert_buttons_v2` adds PBX alert details. A new bot sends only the negotiated version’s actions, and Core also accepts older bots without a capability list. These lists grant no additional access. Older bots receive text instead of unsupported controls. In a linked direct chat, a waiting-caller notice may supply a scoped `waitdetails` command (`/waitdetails` on Telegram and WhatsApp) to request the same protected read. Do not forward the reference. An older Core receives no unnegotiated capability fields. Callback and unanswered-transfer notices stay generic when the bot cannot offer their History detail control.


To receive **Daily checks passed**, choose a local time under **AVA Bot → Alerts** and enable the check. AVA looks for fresh evidence during the next five minutes. A missing daylight-saving time is skipped, and a repeated hour can yield one notice for the day. AVA needs a current PBX connection, positive registration and selected-extension checks, recent ordinary call evidence, and current serviceability of the agents’ providers. A configured provider name alone cannot prove serviceability. If any required check lacks evidence, or a warning or critical alert is open, AVA withholds the message. The schedule creates no provider traffic.


#### PBX workload checks

Enable **PBX workload** under **Asterisk status checks** to read task queues in the browser or a direct assistant. Current queued work is separate from historical maximum depth and processed tasks. Neither is a CPU usage or call-health measurement. **Workload display** can also request Asterisk's reported taskprocessor subsystem alerts; only its verified zero-alert layout is supported, while positive or unfamiliar output remains unknown. A zero is not an all-clear. Names are omitted, and enabling this group does not create a monitor or an action.

## Local Asterisk operations

In **AVA Bot → Operations**, an administrator can enable dialplan reloads, PJSIP reloads or endpoint qualification. Each has a separate switch and an installation limit of five approvals per UTC day. Request one operation in your linked direct chat. A qualify request needs the exact endpoint identifier. Read the card and confirm it before the deadline.

Two further actions can **hang up one named call connection** or **pause/unpause one queue device**. They also begin disabled and each allows five approvals per UTC day. Hangup needs the exact current channel name and both call-read and call-content permission. Its private card shows the exact call ID, Asterisk state, connection age and masked caller. A connected card always says **Connected**. Age alone never establishes that a call is stuck; connection age is not connected talk time or waiting time.

The provisional recent-call boundary is **10 minutes since answer**. This read cannot establish time since answer, so **every connected call** requires a specific risk sentence naming that channel, call ID and masked caller. A long-ringing connection that was just answered cannot use its old channel age to skip this confirmation. AVA refuses the ordinary request and supplies that exact risk sentence. Explicitly confirm that exact sentence to request a new card, then approve the delivered card normally. “OK”, a previous generic approval or a sentence copied only from bot history cannot supply that confirmation. The operator's own risk wording is verified through the existing quoted-operand contract. This extra confirmation does not bypass any normal approval, permission, ceiling or replay check. At approval, execution and inside the helper, AVA checks the same identity, state, caller evidence and consistent age progression again; changed risk requires a new review. Existing hangup cards from the older evidence format cannot be used.

Unescaped punctuation can make an Asterisk concise row ambiguous. AVA never guesses the caller or column offsets. That target remains unavailable, but unrelated fully verified targets remain usable. Every row still participates in duplicate channel/call-ID checks, so an unreadable row cannot hide a reused target. Caller names and full numbers are not included in the preview or proof. Hangup is irreversible; AVA can confirm that the reviewed call is no longer listed but cannot establish why it ended.

For a queue change, specify the exact queue, device entry and whether to pause or unpause it. Configuration-read permission is required. This changes the selected queue entry, not a particular person. Check who will receive calls before approval. AVA rejects observable membership or pause-event changes and ambiguous listings, but a rapid replacement can be indistinguishable in Asterisk's second-granularity output. Unpause can immediately offer a waiting call. The phone system may remember the state depending on its settings; the previous pause reason is cleared. AVA checks the resulting state and never automatically repeats an uncertain request.

A reload reads **files already saved on the PBX**, including changes made outside AVA. It does **not** publish FreePBX GUI edits awaiting **Apply Config**. Use FreePBX's normal Apply Config workflow for those edits. AVA binds the inspected file versions and refuses a changed set. It also refuses configuration sources it cannot verify within its existing boundary; this patch does not relax includes, symbolic-link or external-source checks or claim which FreePBX installation satisfies them. Read-only verification of the FreePBX 17 / Asterisk 20.20.1 installation found `/etc/asterisk`, a regular `extconfig.conf` including the regular local `extconfig_custom.conf` once, and no active realtime mappings in either file. The current helper nevertheless deliberately refuses any include in `extconfig.conf` or `sorcery.conf`. Therefore the reload file check refuses this installation even though those two files are regular and no realtime mapping was found. This is a policy limit, not evidence of a broken FreePBX configuration. Use FreePBX's normal Apply Config maintenance workflow; do not change its include chain to make an AVA check pass. No physical reload was approved or performed by this verification. Endpoint response checks, hangup and queue changes do not use this global reload file gate.

These actions were checked on **Asterisk 20.20.1**. Other **Asterisk 20** point releases must return the same strictly verified shapes; a matching major version alone is insufficient. Other majors and unfamiliar states or layouts are refused. When a safe version reading is available, refusal states both the checked and found version. No real PBX qualification of another point release is claimed here.

If AVA cannot verify local access or the response:
1. Open **System → Asterisk**.
2. Run **Connection Check**. Ask the PBX administrator to follow its instructions for the reported server access or compatibility problem.
3. Select **Re-check**, then request a new card. AVA never obtains a sudo password or elevates its runtime privileges.

If the result says the request may have been sent, check the PBX before requesting another change. AVA checks without repeating it. A running phone component or currently reachable device describes its present state, not proof that a particular reload or check completed.

### Dialplan application registration

On **Asterisk Setup → Asterisk status checks**, enable **Dialplan application registration** and select **Save display groups**. In the browser, leave the application name empty for a count or enter an exact, case-sensitive name. In Ask AVA or your linked direct chat, use `core show applications` for the count or `core show application Stasis` to check Stasis.

Both requests read the registered application list. The helper matches the name locally and returns only the count or the registration status. “Not registered” means the application is absent from the running instance’s registered application list. “Unknown” means AVA could not verify the listing or match the capitalization. To verify routing, ARI or media, use their connection checks and a test call.

### Bridge observations

On **Asterisk Setup → Asterisk status checks**, enable **Bridge observations** and select **Save display groups**. Choose a **Bridge display** and select **Read Bridge observations**. You can also send either request below through Ask AVA or your linked direct chat.

| Operator question | Request | What AVA can verify |
| --- | --- | --- |
| How many bridges and member channels does Asterisk show? | `bridge show all` | Counts for the holding-bridge layout AVA recognizes. Other layouts return “unknown.” |
| How many bridge technologies does Asterisk show? | `bridge technology show` | Counts for recognized, unsuspended technologies. A suspended or unfamiliar technology returns “unknown.” |

Asterisk gives neither listing a total. Use the counts as a snapshot of the displayed rows. Bridge names, IDs and channel details stay inside the helper.

Both display groups start off. They require configuration read permission, and reading active bridge membership also requires call read permission. Ask AVA requires call read permission for either group. Linked direct chats use the person's current permissions. Counts-only chats and service credentials have no access to these checks.


### Checking another Asterisk display

1. In **System → Asterisk → Asterisk status checks**, enable **Other Asterisk displays** and save. Existing curated checks keep their own switches.
2. In Ask AVA or your linked direct chat, include the exact command. For example, ask “How many active channels does `core show channels` report?” Live-channel and named endpoint details require call-read permission. To inspect one dialplan context, use `dialplan show` followed by its exact name.
3. Ask for the underlying output when you need it, or select **Include the sanitized technical output** on the Asterisk page. Chat sends the bounded operational text to the configured assistant. AVA masks private-looking values and removes authentication sections and channel variables. Operators should treat remaining extension names and routing details as internal.

AVA checks the command against the current help on this installation. Credential displays and commands that change the phone system are withheld. Phone-number patterns are masked for every reader. Named endpoint tables keep routing parameters visible while masking authentication references. A partial listing reports the rows that fit. It cannot establish a total, an absent extension, or a successful call. If a display is unavailable, check the exact spelling, access and installed Asterisk modules.

## Unlock full FreePBX control (optional)

AVA can connect to the separate Frogman 2.9.2 module on FreePBX 17. The connection and all read groups start off. Normal AVA calls and Asterisk checks work without Frogman. For 8.0, this connection reads selected information; changes to ring-group members remain manual.

Frogman is a separate project licensed under **AGPL-3.0**. AVA includes none of its code. The connector follows the [integration guide at source commit c0360c7727229fc8fa9399fca8ebf9abec09e850](https://github.com/mwtcmi/frogman/blob/c0360c7727229fc8fa9399fca8ebf9abec09e850/INTEGRATION.md); the [module declaration](https://github.com/mwtcmi/frogman/blob/c0360c7727229fc8fa9399fca8ebf9abec09e850/module.xml) states its version and licence. This does not change AVA Bot's separate licence.

### Connect and check

1. Ask your PBX administrator to install Frogman **2.9.2** separately. For a new installation, get its module package from the [official release](https://github.com/mwtcmi/frogman/releases/tag/v2.9.2). In FreePBX, open **Admin → Module Admin → Upload modules**, upload the package and select **Install → Process → Confirm** for Frogman. Apply configuration as directed during your maintenance window.
2. Have the administrator create a dedicated **read-level remote token** and provide the direct PBX HTTPS address, such as `https://pbx.example.invalid:8443`. Use only the scheme, host and optional port, without a login or page path. Keep the token out of chat and shared Environment settings.
3. Sign in to AVA with a named administrator account that can read and approve configuration. Open **AVA Bot → Operations → Unlock full FreePBX control (optional)**. Enter the address and token. If HTTPS uses a private or self-signed certificate, complete the certificate steps below.
4. Enable connection checks, save and select **Test connection**. No check starts automatically. A successful check shows the reported Frogman version and the available read count.
5. Select only the read groups you need, then save. Confirm the saved choices after reloading. Changing the address, token or certificate turns groups off until you review and save them again.

AVA saves the token and optional public certificate in its private connection settings. Protect the private settings volume and its backups. Configuration readers see whether they are saved; they never receive the saved values. Neither value is taken from shared Environment settings. The token is not sent to the bot, engine or local model containers.

### Trust a private or self-signed certificate

1. In FreePBX, open **Admin → Certificate Management**. Ask the PBX administrator to download the public CA certificate used by the HTTPS server, or the server's own self-signed certificate. Do not export a private key.
2. Verify its **SHA-256 fingerprint** with that administrator through a trusted separate channel, and confirm the HTTPS hostname matches the certificate. Do not trust a certificate solely because it was downloaded from an unverified connection.
3. Paste the public certificate into **Trusted CA certificate (PEM)** on the connector card. Copy only the lines from `BEGIN CERTIFICATE` to `END CERTIFICATE`, including those lines. Do not include `subject=` or `Bag Attributes` text. For a certificate issued by a private CA, obtain the public CA certificate from the PBX administrator; the server certificate alone may not be sufficient. Up to eight certificates and 64 KiB total are accepted; private keys are refused.
4. Save and select **Test connection**. Confirm the reported version. Certificate verification and hostname checks always remain on; the extra CA applies only to this connector.
5. To remove the private trust choice, select **Use system trusted certificates** and save. Test again. If an older Core does not offer a certificate field, update Core or ask the PBX administrator to install a publicly trusted certificate.

For API clients, `GET /api/frogman/settings` returns public settings, `token_set` and `trusted_ca_set`, never the token or certificate. Include the current `expected` version on `PUT`. At the same PBX address, omit `trusted_ca_pem` to keep it. Changing the address clears the saved CA unless you also supply the certificate for the new address. Send a PEM certificate to replace it, or send null to clear it. Token omission keeps it at the same address; replacing the address needs a fresh, different token, and clearing a token requires the connection to be off. `POST /api/frogman/discover` checks the saved connection using the current administrator session. `GET /api/frogman/status` reads local state.

### If the check fails

- **Certificate cannot be read when saving:** copy only the lines from `BEGIN CERTIFICATE` to `END CERTIFICATE`, including those lines, and paste again. Do not include extra certificate-export text or a private key. If saving failed for another reason or was uncertain, reload the connection settings before trying again.
- **Certificate not trusted:** ask the PBX administrator to verify the hostname and certificate chain, then follow the numbered certificate steps above. Do not turn verification off.
- **Token rejected:** 1. Have the PBX administrator create a new read-level remote token in Frogman. 2. Choose **Replace** on this card, paste it and save. 3. Select **Test connection**. FreePBX reads stay paused until access works again.
- **Version not tested:** 1. Check the reported installed version. AVA was tested with 2.9.2. 2. Ask the administrator to use that release or wait for an AVA update supporting the installed version. 3. Test again after that change.
- **Cannot reach Frogman:** 1. Check the direct HTTPS address. 2. Have the PBX administrator confirm the server is running and reachable from the AVA server. 3. Test again after repair.
- **Unexpected tool list:** 1. Verify Frogman 2.9.2. 2. Ask the administrator to check that a proxy or login page is not replacing the reply. 3. Test again after repair.
- **Reply too large:** 1. Have the PBX administrator inspect the module and proxy response. 2. Keep AVA's size limits in place. 3. Test again after the reply is corrected.
- **Address redirected:** 1. Obtain the final direct HTTPS address. 2. Save it with a fresh token and verified certificate. 3. Test again; AVA does not follow redirects.
- **Settings changed or saving was uncertain:** 1. Select **Reload connection settings**. 2. Review the saved address and token/certificate indicators. 3. Enter replacements only if still needed, save and test. Do not repeat an uncertain save blindly.
- **Private storage unavailable:** 1. Ask the installation administrator to check AVA’s private settings storage and its permissions. 2. Reload after repair. 3. Enter a token only if it is not saved, then test.

### Choose the information available to AVA

Choose from configuration counts, extension directory, phone-line directory, ring groups and FreePBX modules. The token must allow those reads. The total Frogman tool list can include many other tools that AVA does not expose. A selected group is a saved choice; each request still checks current account permission and access to the PBX. A read count does not establish telephone service.

In a private administrator chat, ask a specific question such as “Why can't extension 201 dial out?” With the extension directory enabled, AVA can report a matching configured extension and its technology. A missing or partial entry leaves the status unknown. A directory entry does not tell you whether the phone responds or which outbound route the PBX will select. A phone reachability check is a separate approved action that sends a test request to the phone.

If the token is rejected or the installed version differs from 2.9.2, chat states the problem and asks an administrator to open **AVA Bot → Operations → Unlock full FreePBX control (optional)**. It does not silently substitute another token or tool.

### Read ring-group members, then make changes in FreePBX

Use a named administrator account with the required configuration and private-content permissions. Enable the **Ring groups** read group and enter the exact ring-group number in the read-only member display. Confirm the complete current member list before following the manual steps. In private administrator chat, ask for the current members of that exact group. Group chats, counts-only audiences and revoked links cannot receive private member details.

AVA can’t make this change safely in this version, because Frogman can’t confirm the list wasn’t changed by someone else in the meantime. Member lookups run on their own; ask any other question separately.

A dedicated read-level token is sufficient for this read. AVA does not send a membership dry run, approval or change to Frogman. No member-change control is offered. A failed or incomplete read leaves the members unknown; verify them directly in FreePBX before editing.

1. In FreePBX, open **Applications → Ring Groups**.
2. Choose the exact group and check its current members again.
3. Edit the member list, taking care not to replace another administrator's recent changes.
4. Select **Submit**.
5. Select **Apply Config**.
6. Reopen the group and confirm the saved members. Then use your normal authorized phone test to check the intended routing.

AVA Bot follows [its own licence](../ava_bot/LICENSE). Frogman is a separate AGPL-3.0 project and none of its code is bundled with AVA.

The Core fallback also binds model-driven actions to the first completion’s declared action class, including when an older engine uses the fallback. The business profile stays available immediately. Saved chat notes and earlier assistant replies are data, so they become available after tool intent freezes and cannot authorize an action. A confirmation can retain an explicit earlier operator request; it cannot turn a tool’s suggested change into authorization. No additional classification round is added.
