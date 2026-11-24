# AVA Bot

AVA Bot sends its channel events to Core over the private Compose network. Core links the native channel identity to a current AVA account and checks its permissions. The bot's key identifies the service only.

## Signing chat requests

The bot owns `/var/lib/ava-bot/bot.key` (32 raw Ed25519 seed bytes, mode 0600) on its private 0700 state volume. It publishes `/run/ava-chat-public/bot.pub` (32 raw public bytes, mode 0644) on a dedicated volume. Both mounts are writable in the bot. Admin mounts only the public volume, read-only.

Call `BotPairing.ensure()` before starting a channel. A completed first start reopens the same key on restart. An interrupted first start finishes the staged publish. A conflicting pair refuses to sign and requires the operator re-pair operation, which calls `BotPairing.rotate()`. Rotate the bot identity only after Core has invalidated its former authority.

`BotPairing.signed_json(method, path, payload)` returns the exact JSON body bytes and headers. Use that body unchanged for one POST to the configured Core service. Generate a new nonce and signature for each new request. An ambiguous delivery is not permission to repeat an operator action. Allowed paths are `/internal/chat/redeem` and `/internal/chat/message`.

The signed ASCII bytes are `METHOD + LF + PATH + LF + BODY_SHA256 + LF + TIMESTAMP + LF + NONCE`, with no trailing newline. The SHA-256 digest and Ed25519 signature are lowercase hex. Timestamps use UTC epoch seconds and nine fractional digits; nonces contain 16 cryptographically random bytes encoded in lowercase hex. The JSON content type and the four `X-AVA-` headers carry the digest (`Content-SHA256`), timestamp, nonce and signature. The receiving service verifies the original Compose peer, freshness and nonce and rejects attempted account-delegation headers.

The language-neutral fixtures in `tests/fixtures/chat_signing_vectors.json` contain a **public RFC 8032 test seed** and exact expected signatures for two bodies, including UTF-8 text. Core and bot test this data independently. Run the bot tests from the repository root with `python -m pytest -q ava_bot/tests`.

This directory uses the [Elastic License 2.0](LICENSE). See the [channel development guide](../docs/contributing/channel-development.md).
