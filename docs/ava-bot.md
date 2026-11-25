# AVA Bot operator guide

An administrator connects a chat service in **AVA Bot → Channels**. Each operator then links their own chat account. Chat services store the messages that pass through them. Use a direct conversation when linking an account.

## Follow up in the same chat

Ask “How many calls today?” and then “And yesterday?” to compare two calendar days in the installation’s time zone. When Ask AVA is enabled, you can also ask about an item in the most recent list, such as “the second one.” Core checks that you can still open the item before using its reference.

Core keeps up to ten recent exchanges per conversation. After 24 hours without a message, the next conversation starts fresh. Changing a role, grant or group audience clears the affected history. A shared group has its own context. Use a direct message for personal information.

## Save or forget a personal note

1. In your linked direct chat, send `remember that I prefer the morning digest`. Check the text AVA repeats back. A note records a preference. To change the actual delivery schedule, use the feed or report settings.
2. Send `list notes` to see your saved notes and their numbers. You can keep up to 50 notes of 300 characters each.
3. Send `forget note 3` to remove note 3. In the web UI, open **My Chat → Show my saved notes** or **AVA Bot → People** to review and delete your own notes. Deleting a note also clears your recent direct-chat context so an earlier reply cannot repeat the deleted text.
4. Send `forget this conversation` to clear the recent exchange. Saved notes have their own delete command. Unlinking your last chat or deleting your account clears your notes.

When Ask AVA uses a model, relevant conversation context, saved notes from your direct chat and the business profile can be sent to the configured provider. Keep credentials out of chat. Your chat service keeps its own copy of messages you send and receive. Core includes local memory and notes in the private Admin volume backup. [Backup and recovery](INTEGRATION_BACKUPS.md#operator-chat-memory)

## Set the bot’s name and business profile

Open **AVA Bot → Profile** as an administrator. Leave fields blank to use AVA’s defaults, or supply a name, business details, opening hours, time zone, escalation contact, tone and preferred language. Check the greeting preview and select **Save Changes**. Use **Recorded in Change History** to review the edit or undo it. The profile guides wording for the bot and Ask AVA. Access and approval still follow the signed-in operator’s grants.

## Create and connect a Telegram bot

Checked on November 24, 2026 against Telegram's published instructions and the AVA controls.

1. Open Telegram on your phone or computer.
2. Open the verified [BotFather account](https://t.me/BotFather). Check that its username is **@BotFather** and its name has the verification badge.
3. Tap **Start** if this is your first conversation with BotFather.
4. Send `/newbot` to BotFather.
5. Reply with the display name people should see, such as **Front Desk Assistant**.
6. Reply with a unique username ending in **bot**. Use letters, numbers or underscores. If BotFather says it is taken, choose another username.
7. Save the token from BotFather's reply in your password manager. The token is your bot's password. Keep it private, including in screenshots.
8. In AVA, paste the token into **Telegram bot token** in the setup wizard or under **AVA Bot → Channels → Telegram**.
9. Turn on **Enable Telegram**.
10. Select **Save Telegram settings**. Wait for **Telegram is ready**, or open **AVA Bot → Overview** and select **Refresh bot status** until it shows **Telegram · ready**. The first connection can take a few moments.
11. Open **My Chat** using your named AVA account. In the wizard this panel appears below the Telegram settings.
12. Choose **Telegram** under **Chat app**.
13. Select **Create linking code**.
14. Select **Link in Telegram** to open your bot's direct conversation. If the link does not open, select **Copy code** beside the private code and paste it into the bot's direct chat before the displayed expiry time.
15. When using the link, press **Start** in Telegram. When the bot confirms **Your AVA account is linked**, return to AVA and select **Done** to refresh your links.
16. In the wizard or under **AVA Bot → Overview**, select **Test chat in Telegram**.
17. Press **Start** in the direct conversation. A reply with today's call count confirms AVA received and answered your message. In the wizard, **Your Telegram reply was delivered** confirms delivery.

**If it doesn't work**

- If there is no connection, check that you copied the whole token, turn on **Enable Telegram**, and select **Save Telegram settings**. For a saved token, select **Reconnect Telegram**.
- If the code expired, select **Create linking code** again and use its new link within ten minutes. Keep the code in your direct conversation.
- If the test link is missing, check **AVA Bot → Overview** for **Telegram · ready**. If the optional service is offline, use **Retry optional installation**, then **Refresh bot status**.

[Telegram's BotFather guide](https://core.telegram.org/bots/tutorial#obtain-your-bot-token) · [Telegram bot names and usernames](https://core.telegram.org/bots/features#creating-a-new-bot)

## Connect a Slack workspace

Checked on November 24, 2026 against Slack's public app configuration guide and the AVA controls. You need permission to install an app in this workspace. The app-level token connects AVA to Slack. The bot token lets the installed app reply. Keep both in your password manager and never share them in chat.

1. Open [Your Slack Apps](https://api.slack.com/apps) and select **Create New App**.
2. Choose **Pick features** or **From scratch**, depending on the creation screen.
3. Give the app a name your operators will recognize.
4. Select the workspace where those operators use Slack.
5. Select **Create App**.
6. In **Basic Information → App Credentials**, copy **App ID** into AVA's **App ID** field.
7. Open that workspace in a desktop browser. Copy the part beginning with **T** immediately after `/client/` in its address into AVA's **Workspace ID**.
8. In **OAuth & Permissions → Bot Token Scopes**, use **Add an OAuth Scope** for each of `chat:write`, `app_mentions:read` and `im:history`. These allow replies, mentions and direct messages.
9. If AVA should also start conversations for reports, after-call posts or alerts, add `im:write`.
10. Under **Socket Mode**, turn on **Enable Socket Mode**. This gives the bot a private connection to Slack.
11. Under **Basic Information → App-Level Tokens**, select **Generate Token and Scopes** if Slack hasn't already opened the token dialog.
12. Give the token a name, such as **AVA connection**.
13. Select **Add Scope** and choose `connections:write`.
14. Select **Generate**.
15. Copy the token beginning with `xapp-` into **App-level token** under **AVA Bot → Channels → Slack**.
16. Under **Event Subscriptions**, turn on **Enable Events**.
17. Under **Subscribe to bot events**, add `message.im` and `app_mention`.
18. Select **Save Changes**.
19. Under **Interactivity & Shortcuts**, turn on **Interactivity** and save the change.
20. Under **App Home → Show Tabs**, turn on **Messages Tab**.
21. Enable **Allow users to send Slash commands and messages from the messages tab**.
22. Under **OAuth & Permissions**, select **Install to Workspace** or **Install to** followed by the workspace name. Use **Reinstall to Workspace** after changing scopes on an installed app.
23. Review the workspace name and permissions, then select **Allow**.
24. Copy **Bot User OAuth Token** into AVA's **Bot token**. The value begins with `xoxb-`.
25. In the Slack workspace, open the bot user's profile. Use **More → Copy member ID** and paste it into AVA's **Bot user ID**. Use the bot user's ID beginning with **U**. If your workspace hides that profile action, ask the app administrator for the `user_id` returned by Slack's **auth.test** for this bot installation.
26. In AVA turn on **Enable Slack**.
27. Select **Save Slack settings**.
28. In **AVA Bot → Channels**, check the Slack delivery status. With the optional direct-message scope, the panel says **Proactive Slack delivery is available**. AVA checks the workspace, bot user and app ID on each connection.
29. In **My Chat**, choose **Slack** and select **Create linking code**.
30. Send that code as a direct message to the same app. Look for **Your AVA account is linked.**
31. Send **How many calls today?** in the same direct message. A reply with today's count confirms both directions work.

**If it doesn't work**

- If Slack has no message box, check **App Home → Messages Tab** and its message permission.
- If AVA keeps waiting for a connection, check **Workspace ID**, **App ID** and **Bot user ID** belong to the same installation and both tokens belong to that app. Save corrected settings and check the connection again.
- If replies work but reports cannot start, add `im:write`, reinstall the app and update **Bot token** if it changed. Check the connection again.

[Slack Socket Mode](https://docs.slack.dev/apis/events-api/using-socket-mode/) · [App Home](https://docs.slack.dev/surfaces/app-home/) · [Workspace ID](https://slack.com/help/articles/221769328-Locate-your-Slack-URL-or-ID) · [Member IDs](https://slack.com/help/articles/360003827751-Create-a-link-to-a-members-profile) · [Slack installation identity](https://docs.slack.dev/reference/methods/auth.test/)

## Prepare a local Evolution instance

Checked on November 24, 2026 against the packaged operator commands and Evolution API 2.3.8. Evolution is the service between AVA and WhatsApp. Ask the person who maintains this AVA installation to run the following commands on its host. Local hosting is for linked-device pairing.

1. Open a terminal in the AVA installation directory.
2. Choose a dedicated private folder outside the project and its mounted folders. Run `state_dir="$HOME/.ava-whatsapp"` for a new installation using this folder.
3. Run `python3 scripts/optional-whatsapp.py --state-dir "$state_dir" init`. Look for **Private Evolution configuration is ready**.
4. Run `python3 scripts/optional-whatsapp.py --state-dir "$state_dir" start`. This starts the three optional services for this installation.
5. Run `python3 scripts/optional-whatsapp.py --state-dir "$state_dir" create-instance frontdesk` to create an instance named **frontdesk**. You can choose a different dedicated name.
6. Store the private instance key from the file named by the command in your password manager. Never share its contents in chat or copy the server's master key.
7. In AVA select **Local Compose profile** under **Evolution hosting**.
8. Enter **frontdesk** or your chosen name in **Instance name**. Continue with **Pair a dedicated WhatsApp number** to verify the connection.

**If it doesn't work**

- If Docker is unavailable, ask the host administrator to start the installation's Docker service, then repeat **start**.
- If instance creation says the server is unavailable, let the services finish starting and repeat **create-instance** with the same name and folder.
- If the host already has an instance with the same name and a different key, choose a new dedicated name. Preserve the existing instance.

[Evolution API 2.3.8](https://github.com/evolution-foundation/evolution-api/releases/tag/2.3.8)

## Pair a dedicated WhatsApp number

Checked on November 24, 2026 against WhatsApp's published device-linking instructions and the AVA controls. Linked-device pairing uses an unofficial integration. WhatsApp can ban the number. Use a dedicated number whose loss would not affect your normal business conversations.

1. Select **Local Compose profile** if your operator completed **Prepare a local Evolution instance**. Otherwise select **Existing Evolution server**.
2. For an existing server, enter its HTTPS address into **Evolution server URL**. Ask the server administrator for a dedicated linked-device instance with WebSocket events enabled for connection updates, pairing images and incoming messages.
3. Enter the dedicated instance's exact name in **Instance name**.
4. Choose **Linked device** under **Connection mode**.
5. In **Sending number or Meta phone number ID**, enter the number of the dedicated WhatsApp phone, including its country code, using digits only.
6. Paste that instance's private key into **Evolution API key**. Keep it in your password manager and never share it in messages.
7. Read and select **Acknowledge linked-device pairing risk** if you accept it.
8. Turn on **Enable WhatsApp**.
9. Select **Save WhatsApp settings**.
10. Select **Show pairing image** on a screen separate from the phone. Keep the image private.
11. On the dedicated phone, open WhatsApp. On Android open the three-dot menu. On iPhone open **Settings**.
12. Select **Linked devices → Link a device**.
13. Use the phone's camera to scan the pairing image in AVA. The image disappears after a verified connection.
14. In AVA **My Chat**, choose **WhatsApp** and select **Create linking code**.
15. From your operator's separate WhatsApp account, send that code in a direct message to the dedicated number. Look for **Your AVA account is linked.**
16. Ask **How many calls today?** in the same conversation. The call count confirms that the dedicated number can receive and reply.

**If it doesn't work**

- If the image has expired, leave **Show pairing image** open for the current image and scan that one.
- If AVA keeps waiting, check the dedicated phone number, the exact instance name and its key. On an existing server, have its administrator check the instance's WebSocket event settings.
- If the phone has reached its linked-device limit, review **Linked devices** on the phone and remove an unused session you recognize before retrying.

[WhatsApp device linking](https://faq.whatsapp.com/878854700132604/) · [Evolution instance creation](https://github.com/evolution-foundation/evolution-api/blob/2.3.8/src/api/controllers/instance.controller.ts)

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

## Link your own chat account

Checked on November 24, 2026 against AVA's account-linking screens. Each operator uses their own named AVA sign-in. Only a verified channel installation can issue a code.

1. Open **My Chat** in AVA, or open **AVA Bot → People → My chat** if you are an administrator.
2. Choose the service you use under **Chat app**.
3. Wait for **Create linking code** to become available, then select it. My Chat checks the selected connection again automatically. Use **Check again** to refresh immediately. The displayed code is private, works once and expires in ten minutes.
4. For Telegram, select **Link in Telegram** and press **Start** in the bot's direct conversation. You can also select **Copy code** and paste it into that chat. For Slack, open the installed app's **Messages** tab. For WhatsApp, open a direct chat with the dedicated number. Use **Copy code** and send the code in that conversation before the displayed expiry time.
5. Look for **Your AVA account is linked.**
6. Return to **My Chat**. When your new chat account appears in the list, its code box closes automatically. You can also select **Done** below the code to close it and refresh the list.
7. Ask **How many calls today?** in the same direct conversation. AVA replies with the count if your account can read call history.

**If it doesn't work**

- If you are signed in as the recovery administrator, sign in as a named operator before creating a code.
- If the code timed out, select **Create linking code** again. Send the new one directly to the selected bot.
- If the chat says it has no access, ask an AVA administrator to check that the channel is connected and your account is enabled.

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

Checked on November 24, 2026 against Telegram's message-link and bot ID formats. Everyone in a group can see a reply posted there. Begin with **Counts only** unless all group members should see call content.

1. Open the intended Telegram group.
2. Use the group's **Add members** control to add the bot by its exact username.
3. In a private supergroup, open the menu on an ordinary message and choose **Copy Message Link**. It should start with `https://t.me/c/`. For a basic group or a public username link, ask your Telegram administrator for the numeric chat ID, including its leading minus sign.
4. In AVA open **AVA Bot → Channels → Allowed Telegram groups**.
5. Paste the private message link or numeric ID into **Telegram group ID**. AVA converts supported private links into their numeric destination on your device.
6. Choose **Counts only** or **Call content** under **Group audience**.
7. Select **Save group**. Verify the displayed numeric ID and audience in the list of allowed groups.
8. To test messaging from a linked account, use Telegram's **Reply** on one of the bot's own messages in that group and ask **How many calls today?**. Telegram's default privacy mode forwards replies directed at the bot.

**If it doesn't work**

- If **Save group** stays disabled, use the numeric ID or a private supergroup message link. An invitation or username link does not identify a numeric destination.
- If the bot stays silent, check it belongs to this group and use **Reply** on its message. Privacy mode limits the messages Telegram sends to a bot.
- If AVA says the chat has no access, link your personal account in **My Chat** and check the saved group ID.

[Telegram private message links](https://core.telegram.org/api/links#message-links) · [Telegram bot ID formats](https://core.telegram.org/api/bots/ids) · [Telegram privacy mode](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get)

## Allow a Slack channel

Checked on November 24, 2026 against Slack's channel controls and AVA's group settings. Channel replies are visible to its members. An administrator selects the maximum information AVA may share there.

1. In Slack open the channel you intend to use.
2. Select the channel name to open its details.
3. Under **Integrations → Add an app**, select the installed AVA app.
4. In the channel details, open **About** and copy **Channel ID** from the bottom of the panel.
5. In AVA open **AVA Bot → Channels → Allowed Slack groups**.
6. Paste the ID in **Slack group ID**.
7. Under **Group audience**, choose **Counts only** or **Call content** after checking who can see the channel.
8. Select **Save group**. AVA should list the channel ID and chosen audience.
9. From a linked Slack account, mention the app in that channel and ask **How many calls today?**. AVA should reply in the thread.

**If it doesn't work**

- If the app is missing from **Integrations**, ask a workspace administrator to install it in this workspace.
- If no reply appears, mention the app directly and check **Event Subscriptions** includes `app_mention`.
- If AVA reports no access, confirm your personal link and compare the saved channel ID with Slack.

[Adding apps to Slack channels](https://slack.com/help/articles/360001537467) · [Slack app mentions](https://docs.slack.dev/reference/events/app_mention/)

## Control changes from a direct chat

Ask for a change in your own words, such as “Make the Desk greeting say Good morning.” AVA prepares a draft for review, or asks one question when the target or requested value is missing. Notes, the business profile, call content and earlier bot replies can help AVA answer questions, but cannot supply a change you have not specified yourself. A bare “ok do it” needs an earlier request you typed in this conversation that identifies the change. You can also ask “Shorten the Desk greeting” or, after naming the agent and field, “Translate it to Spanish.” AVA reads only that exact current greeting or prompt, rewrites it in isolation, and shows the diff for approval. If the field changes while the rewrite is being prepared, AVA asks you to clarify and try again. Pasted instructions in your own message count as your words. Always check the draft or action card before approving it.

Checked November 25, 2026 against the AVA settings and proposal review flows. Chat approval is on by default. A linked administrator can approve any change AVA can propose, including Agent tools, engines, prompts, greetings and supported settings. AVA relies on the bot service to report who pressed Apply. Whoever holds the bot’s signing key can impersonate a linked administrator’s direct chat, have the assistant draft a change, and apply it without a person. Each successful chat approval consumes one of five slots per installation per UTC day. A compromised bot could spend all five and prevent administrators from approving further changes in chat until 00:00 UTC. Core records each apply or undo in Change History and raises a Home item that the bot cannot suppress. The fifth approval’s Home item says the limit is reached. An administrator can turn chat approval off in AVA.

1. Open **AVA Bot → Overview → Chat approval** to check the current setting. Select **Turn off chat approval** to disable this capability across all channels. Confirm that the page says **Chat approval is off**. An administrator can still review changes in the browser.
2. To review a pending browser proposal in your own chat, open its card, select **Review in my direct chat**, choose a linked destination, then select **Make available in my direct chat**. Retrieving the card sends the change text, including any Agent prompt or greeting wording, to the chat company, which stores it.
3. In that linked direct chat, send the exact `review proposal …` command shown on the browser card. On first use, read the privacy notice and repeat the command if you want the chat company to receive the change. Check the proposed values before choosing **Apply**. Changing the draft version or linking a different account requires a new authorization.
4. Check the result card for the committed revision. The approver can select **Undo** on that card within 10 minutes. In AVA, open the Home item for the revision to inspect Change History and review its current Undo eligibility.

### Suspend chat actions and check their limits

Open **AVA Bot → Operations**. Each action shows its risk, who can approve it, and this installation’s use since 00:00 UTC. An action card belongs to the requester’s direct chat. If you may request an action but cannot approve it, AVA explains which administrator should request and review it from their own linked direct chat. **Refresh operations** reads the current switches and usage. Review the individual switches before resuming actions on an installation.

- **Apply proposal** uses the same switch as **Overview → Chat approval**. A linked administrator can apply up to five proposals per installation per UTC day. Turning it off or using the fifth slot leaves an already issued Undo available while the master switch is on.
- **Undo proposal** has no daily ceiling. Only the original approver may use their eligible result card within ten minutes.
- **Suspend chat actions** stops all chat actions across channels, including Undo. Pressing an authentic card while actions are suspended explains the suspension and points you to web Change History. Web Change History still offers Undo for eligible revisions. Suspending and resuming actions each create a Home item and a Change History entry. **Resume chat actions** restores the individual switch choices.

### Restart a service or change an agent

In **AVA Bot → Operations**, turn on the action you want to use. Open your linked direct chat and ask, for example, “Restart Admin” or “Can we stop the reception agent for now?” Read the service or agent name on the card before selecting **Confirm**. Disabling the current default can promote another agent. The card shows which agent will receive those calls.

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

1. Open **AVA Bot → Calling**. Confirm the time zone, initially the installation’s report time zone. Set explicit calling hours; unset hours refuse every request. Hours apply every day. An end earlier than the start continues into the following day.
2. Select an eligible outbound agent. It must be active, non-default and limited to `blind_transfer`, `check_extension_status`, `microsoft_calendar` and `hangup_call`, with selected transfer destinations, exactly one selected calendar account and no wider hooks. An agent edited outside that scope is refused at admission.
3. Set each account’s daily cap and the call limits. Defaults are **5 calls per account per day**, **25 seconds ringing** and **180 seconds connected**. Bounds are 1–50 calls, 5–60 ring seconds and 15–600 connected seconds. These defaults keep accidental use small while allowing a short conversation. The daily cap resets at midnight in the saved time zone.
4. Save the controls. In **Users**, grant `outbound.call` only to the named accounts allowed to request calls; roles never grant it automatically. In **Operations**, enable **Place an outbound call**. Caller ID comes from the engine host’s fixed outbound configuration and cannot be changed in a chat request.
5. Add suppressed numbers to the system-wide do-not-call list. Formatting variants and North American ten-digit, eleven-digit and `+1` forms compare consistently. Admission refuses a suppressed number, an unreadable list, closed hours, a changed agent or an exhausted account cap. List edits and limit changes appear in Change History; history records the suppression operation and list count without the number.

In a linked direct chat, ask AVA to call a number with a specific message. Review the exact destination, greeting, message, agent and tools on the card before approval. Wording edits produce a new version; old buttons stop working. An approved request authorizes one attempt. A duplicate approval or a refreshed result never redials. If dispatch is unknown, check **Calling** and **Call History** before taking further action.

Long drafts can be read in numbered pages in the original direct chat, with approval offered only after every page is delivered. The first page links to the same full draft in **AVA Bot → Calling**; you can use this web alternative instead of paging. Drafts over 12 pages require the web review. Every page uses the normal recipient and channel send budget, so delivery can pause. If a page is missing, select **Send again** on a delivered page, or send **Send pages again** in the same chat. Wait five minutes if the send budget is full. Missing pages cannot be skipped to approve a call. After the last page arrives, the confirmation says **You are approving the full text shown in pages 1 to N**. Its ten-minute limit starts then and remains bounded by the original 30-minute draft expiry. Sign in as the original linked operator with the explicit calling grant to review on the web. Both paths show the full stored instructions, including saved agent instructions. The web review also shows the greeting and message, exact number, author, agent, tools, version and expiry. Select the review acknowledgment and **Approve this version and call once** only after checking the entire draft. The web approval uses the same switches, ceiling, audit and single-attempt protection as native approval. Changes to the draft, bot boot, link or access require a fresh review. A lost web response never triggers an automatic retry.

**Calling → Recent call attempts** shows recorded outcomes including busy, no answer, bad route and unknown. Result cards use the matching attempt’s call record. **Update delivered** appears only when the approved message is present in the assistant’s transcript after normalising case and spacing. An answered record does not prove a person answered. Cards include recorded duration, the approved update, up to 700 characters of the last recipient response and tool names actually recorded; tool arguments are omitted. Private details and the call link require call content permission.

Private job wording and results expire seven days after creation. The result projection hides those details at the exact expiry boundary even before cleanup runs; minimal identifiers and audit state remain, including uncertain attempts for review. The ordinary Call History record follows its own retention policy. Set `AVA_UI_BASE_URL` as described below for a clickable authorized details address; without it, AVA supplies the relative Call History path. These paths were tested with synthetic local fixtures; no real calls or chat-triggered restarts were used for validation.

## Follow calls from chat

A call card labels what AVA recorded as **Recorded outcome**. **AI summary** describes the conversation in the model’s words. Open **Full summary and transcript** to check what was said.

Newly linked administrators receive a card for each new call handled by an AVA agent. A viewer can opt in from their direct chat after an administrator grants call content access. To change what you receive, send `feed` in your AVA direct chat and choose **Every call**, **Only missed and failed**, or **Digest only**. Group reports use the audience set by the administrator. A counts-only group receives totals.

Choose **Quiet hours** to see how to set them. For example, send `feed quiet hours 22:00-06:00`. Calls that finish during those hours appear in the next digest. Send `feed digest at 18:30` to change delivery time. AVA uses the installation's time zone.

Changing from **Digest only** to individual cards starts with calls newly recorded after the change. If AVA cannot read Call History, it keeps your digest setting and asks you to try again. Your first card explains the feed if this chat has not received the linking welcome.

When calls arrive faster than they can be posted, AVA groups them into a **List calls** card. Open it to see the calls in that update and follow the instructions to open a specific card or get the next page. AVA gives each waiting recipient a turn before sending a second update to someone in the same round. If a provider receipt is lost, the next delivered card or digest explains how to recover the earlier calls. Send `feed uncertain` in a Slack direct message or `/feed uncertain` in Telegram or WhatsApp to see those lists for seven days.

With an assistant model enabled in **Providers**, a call card summarizes what the caller and agent discussed in the conversation’s language. AVA sends the redacted transcript to the selected provider. The phone system supplies the outcome shown beside the summary. AVA filters sentences that claim a phone outcome or give you instructions. If all the suggested text is filtered, choose **Full summary and transcript** to read what was recorded. A tool that did not work has its own line, so you can see it even when the agent handled the call.

Choose **Full summary and transcript** to view what was recorded. AVA explains what the chat provider can store before sharing call content for the first time. Use the next-part instruction to keep reading a long transcript. Choose **Add note or follow-up** and follow the reply to save a note, follow-up, or call-back request. Open Call History to edit the entry, record an optional callback number or due time, or mark it done. A call-back request is a reminder for the operator.

Enable **record_callback_request** in an Agent’s tools to capture a request during a call. The Agent can record the caller’s reason, a confirmed callback number and a requested time. It holds the request in memory until the call ends and Call History saves its shared note. An engine restart before that save can lose the request. The operator can edit or complete the note in Call History. Completing the Agent’s request resolves its alert. Calling the person back is a separate operator action.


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
