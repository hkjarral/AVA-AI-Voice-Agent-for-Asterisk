# Developing an AVA Bot channel

A channel translates between one messaging service and AVA Bot's events and replies. Core resolves each sender's current account and group audience over the local API. Treat the message body, sender identity, conversation, group and button binding as separate fields. Derive identity and conversation metadata from the authenticated transport.

Channels (`ava_bot/channels/`) and the agent lane (`ava_bot/harness/`) share one
optional AVA Bot service and Elastic License 2.0. The supervisor in
`ava_bot/supervisor.py` manages their lifecycles separately; restarting the service
restarts both modules. Docker health checks channels; agent-lane readiness is
reported separately. MIT Core and voice calls do not depend on this package.

## Adapter and registration

Use the protocol in `ava_bot/channels/base.py`. An adapter has a stable name, four capabilities, lifecycle methods, text/card delivery and a synchronous health snapshot. An adapter can reuse `ManagedChannel` for deduplication, acknowledgements and reconnects. The in-memory `FakeChannel` shows the complete peer interface without an external account. Each instance owns one transport connection.

For example, a maintainer adding Discord can define a `DiscordChannel(ManagedChannel)` and its peer in `ava_bot/channels/discord.py`. The peer's `connect` authenticates and waits for a confirmed ready state. Its `receive` yields an `EventDelivery` with the native event ID, original occurrence time as UTC epoch seconds, native bot flag, typed event and an asynchronous acknowledgement. Its `close`, `send` and optional edit implementation operate on that connection. The adapter must never register inbound HTTP routes or contact its service on import.

Map a direct message to `Message(author_id, channel_id, None, text, reply_to)`. For a group message, fill `group` with the stable destination ID used in the Core allowlist. A component interaction produces a `ButtonPress` carrying the actor, conversation and the original item, version, hash and action. Preserve the original binding server-side if the provider's callback payload is too short. Return a `SentRef(conversation, native_message_id)` from delivery. Never infer an approval target from the label, sender's most recent conversation, or a bare number.

Decorate the new class with `@register_channel` from `base.py`. Add the single line `from . import discord` to `ava_bot/channels/registry.py`. Creating the object must leave it idle until `start(on_event)`. `stop()` releases the connection, interrupts retries and finishes pending tasks. A transport without native edit support may omit editing and advertise `edit_message=False`.

## Delivery behavior

Call `send_reply` with the channel, conversation and reply. A channel without buttons receives a numbered text card. Keep its returned message reference bound to the exact card before accepting a numbered response in Core. Pass an existing reference as `replace=` to update a message. Channels without edits send a new message. A group or proactive delivery requires its corresponding capability and Core's current authorization.

The managed receiver acknowledges duplicates, bot echoes and pre-activation deliveries without dispatching them. It acknowledges new deliveries before handing them to a bounded worker queue. Queued events retain order while the receiver can acknowledge the next event. Within an activation, the receiver accepts deliveries up to 24 hours old and holds up to 65,536 native IDs. A full deduplication window leaves new events unacknowledged for upstream redelivery. Reconnects keep that window and back off from one second up to one minute. Health exposes bounded error categories. Private payloads and credentials do not belong in those categories.

## Contract tests

The adapter file and its registry import are the two product-file changes. A real contribution also needs a test driver and a test harness entry.

1. Create a protocol-specific driver in `ava_bot/tests/discord_contract.py` (replace `discord` with your channel name). Use [the Telegram test driver](../../ava_bot/tests/telegram_contract.py) as a working example. Have your driver accept the shared suite’s events, encode them as native messages or button interactions and collect acknowledgements and outgoing native payloads. Return your actual adapter and this driver from the harness. For an adapter whose constructor accepts the native connection as its first argument, use this harness:

   ```python
   from ava_bot.channels.discord import DiscordChannel

   # Define DiscordTestPeer in this test file.
   def discord_harness(clock):
       peer = DiscordTestPeer()
       channel = DiscordChannel(peer, clock=lambda: clock[0], sleep=peer.sleep)
       return channel, peer
   ```

2. In `ava_bot/tests/test_channel_contract.py`, import the driver and add the entry immediately after the existing `HARNESSES` definition, before the parametrized fixture:

   ```python
   from ava_bot.tests.discord_contract import discord_harness

   HARNESSES["discord"] = discord_harness
   ```

3. From the repository root, run `python -m pytest -q ava_bot/tests/test_channel_contract.py`. Every registered adapter must have a harness. If the registration test reports an extra channel name, add its matching driver entry. Do not remove the equality check. The shared tests exercise activation, sender identity, button binding, acknowledgements, replay handling, reconnects and shutdown. Use an in-memory peer and invented events. No account or network connection is required.

Keep the test driver under `ava_bot/tests/` so the bot’s Docker build excludes it. Put provider-specific assertions there too, including the native payload sent for a button or card. The Discord filenames above illustrate the extension process. The runnable Discord exercise is a throwaway contribution and is excluded from the released bot.

The public contributor policy covers the separately licensed bot directory. See [CONTRIBUTING.md](../../CONTRIBUTING.md).
