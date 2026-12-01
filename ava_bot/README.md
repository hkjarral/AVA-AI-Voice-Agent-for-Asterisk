# AVA Bot

AVA Bot sends its channel events to Core over the private Compose network. Core links the native channel identity to a current AVA account and checks its permissions. The bot's key identifies the service only.

## Signing chat requests

The bot owns `/var/lib/ava-bot/bot.key` (32 raw Ed25519 seed bytes, mode 0600) on its private 0700 state volume. It publishes `/run/ava-chat-public/bot.pub` (32 raw public bytes, mode 0644) on a dedicated volume. Both mounts are writable in the bot. Admin mounts only the public volume, read-only.

Call `BotPairing.ensure()` before starting a channel. A completed first start reopens the same key on restart. An interrupted first start finishes the staged publish. A conflicting pair refuses to sign and requires the operator re-pair operation, which calls `BotPairing.rotate()`. Rotate the bot identity only after Core has invalidated its former authority.

`BotPairing.signed_json(method, path, payload)` returns the exact JSON body bytes and headers. Use that body unchanged for one POST to the configured Core service. Generate a new nonce and signature for each new request. An ambiguous delivery is not permission to repeat an operator action. The signing allowlist covers `/internal/chat/control`, `/internal/chat/redeem`, `/internal/chat/message`, `/internal/chat/deliveries` and `/internal/chat/proposal-decision`.

The signed ASCII bytes are `METHOD + LF + PATH + LF + BODY_SHA256 + LF + TIMESTAMP + LF + NONCE`, with no trailing newline. The SHA-256 digest and Ed25519 signature are lowercase hex. Timestamps use UTC epoch seconds and nine fractional digits; nonces contain 16 cryptographically random bytes encoded in lowercase hex. The JSON content type and the four `X-AVA-` headers carry the digest (`Content-SHA256`), timestamp, nonce and signature. The receiving service verifies the original Compose peer, freshness and nonce and rejects attempted account-delegation headers.

The language-neutral fixtures in `tests/fixtures/chat_signing_vectors.json` contain a **public RFC 8032 test seed** and exact expected signatures for the fixed service paths, including UTF-8 text. Core and bot test this data independently. Run the bot tests from the repository root with `python -m pytest -q ava_bot/tests`.

This directory uses the [Elastic License 2.0](LICENSE). See the [channel development guide](../docs/contributing/channel-development.md).

## Install, disable or retry

The supported installer and updater attempt the optional bot after mandatory services succeed. A tagged release pulls the image with the same release tag. A source checkout builds its local bot directory. An image or bridge failure prints a warning and leaves Core running. Retry from the project directory with `./scripts/optional-bot.sh`. This command targets only AVA Bot and returns a nonzero exit status on failure. Set `AVA_BOT_ENABLED=false` in the project’s `.env` and rerun the command to stop the bot while retaining its state.

Plain `docker compose up` starts the default services. The bot belongs to the `ava-bot` profile, which lets the installer handle its image separately. The idle process pairs locally and polls the configured numeric Compose gateway every 15 seconds. It contacts Telegram only after a compatible Core returns an enabled Telegram configuration. A failed control check or disabled channel closes the connection. Tokens stay in memory and are fetched again after restart.

Protocol v2 binds Telegram traffic to the numeric bot ID returned by getMe. Corresponding credentials for the same bot can retain existing links when Core confirms that identity. A different bot requires new links and group approvals. The username is only used to build a start link.

After Telegram verifies the bot and accepts its first update poll, Core records the install’s first connection time. The bot uses that time across restarts and token changes. Once the trial and grace period expire, messages receive renewal instructions. A successful Telegram send is acknowledged to Core using its one-time delivery receipt.

The bot and its vendored assistant harness share one optional `ava_bot` service and a dedicated IPv4 bridge on Linux. The harness listener derives the package address on port 3010; a stale legacy `AVA_AGENT_PEER_IP` does not select its listener. Core accepts either configured private agent peer with the agent signature and pins pushes only after an accepted incoming bootstrap or heartbeat. Core probes do not pin or renew heartbeat freshness. By default the host-side bridge address is `172.31.248.1`, and Core admits the bot's original socket peer at `172.31.248.2`. If `172.31.248.0/29` overlaps an existing network, set `AVA_CHAT_BOT_SUBNET`, `AVA_CHAT_BOT_GATEWAY` and `AVA_CHAT_BOT_PEER_IP` together to free addresses in one private subnet. Recreate Admin to apply a changed peer setting, then run the bot retry command. The host-network Admin listener must be reachable on the configured bridge gateway and `UVICORN_PORT`. An Admin listener restricted to host loopback cannot serve a bridge peer.

## Telegram delivery

AVA uses Telegram's long-polling Bot API. No public webhook or inbound port is needed. Create a bot through BotFather and enter its token in the local Admin UI. With group privacy mode enabled, Telegram delivers only commands addressed to the bot, replies intended for it, and messages sent through it. To let AVA read every message in a group, send `/setprivacy` to BotFather and choose **Disable**, or make the bot a group administrator. Core decides which groups AVA answers in. Send a direct message to redeem a linking code. [Telegram bot privacy FAQ](https://core.telegram.org/bots/faq#what-messages-will-my-bot-get) and [start links](https://core.telegram.org/bots/features#deep-linking).

Telegram confirms an update when the bot requests a higher offset. AVA confirms each update before dispatch and answers a button callback before running its action. Buttons carry a short random reference to the original message, action, item, version and hash. Editing the message replaces its buttons. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates).

## Groups

When someone adds the bot to a Telegram group or invites it to a Slack channel, the bot tells Core which group it joined and who added it (`group_joined`). When it leaves or is removed, the bot sends `group_left`. Core activates the group when a linked AVA account added it, and otherwise lists it for an administrator to allow. The bot reports only changes to its own membership and ignores other members joining or leaving.

## Slack delivery

AVA connects through Socket Mode, so no public URL is needed. Create the app from the manifest in the Admin UI and enter the app-level token (`xapp-`) and bot token (`xoxb-`). On each connection the bot reads the workspace and bot user from `auth.test`, the app from `bots.info`, and checks that the Socket Mode connection names the same app. A token pair from two different apps is refused. Team, app and bot user IDs typed in the Admin UI must match. The app needs the scopes `chat:write`, `app_mentions:read`, `im:history`, `users:read`, `channels:read`, `groups:read`, `channels:history` and `groups:history`; `im:write` allows AVA to start a direct message. A message that mentions AVA in a channel is handled once.


## Review a configuration change in chat

In a linked administrator’s direct chat, ask AVA to draft a supported change or ask it to show a known pending proposal by its ID. Review the exact fields, before and after values, and reasons. Choose **Apply** on Telegram or Slack, or reply directly to that card with `apply`. A standalone `apply` or `approve` works only as the first message after your confirmed card in the same conversation and thread. Review the new card if the proposal changes or the ten-minute confirmation expires.

A successful apply returns a revision and an **Undo** action. On WhatsApp, reply to the result with `undo`. An intervening edit can prevent Undo. Change History records the account and channel, and Activity links to the revision. Other eligible administrators can opt into change alerts. The Admin UI remains available for long diffs that cannot fit in a chat card.
