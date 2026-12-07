# AVA Bot reasoning harness

The AVA agent is the optional reasoning service behind AVA Bot conversations. Core admits each turn, holds the authority, taint and budget state, and runs every read and action. The agent builds the prompt, runs the loop and sends the reply back to Core. It has no direct database, shell or network access beyond Core.

The harness is packaged under `ava_bot.harness` in the AVA Bot image.
`AVA_AGENT_STATE` defaults to `/var/lib/ava-bot/harness`; `AVA_PRIVATE_MOUNT`
defaults to `/var/lib/ava-bot` and must name the exact writable persistent mount.
The state directory must be owned by the process user with mode 0700. Symlinks,
unmounted state, nested mounts, tmpfs, and public or trust state paths are refused.

## Keys and signing

The agent owns `/var/lib/ava-bot/harness/agent.key` (32 raw Ed25519 seed bytes, mode 0600) on its private 0700 volume. It publishes `/run/ava-agent-public/agent.json` (mode 0644) as `{"keys":[{"key_id","public_key","created_at"}]}`, with the raw 32-byte public key in base64. Core reads the public key and admits the agent through `/internal/agent/bootstrap`. This is separate from linking a person to a chat.

Core signs its requests to the agent with its own agent-command key. Core writes the public half to `/run/ava-agent-trust/keys.json` in the same shape, which the agent mounts read-only. During rotation the file lists two keys. The agent accepts a key only while its optional `not_after` is absent or in the future. Both files are rewritten atomically.

Both directions sign the ASCII bytes `METHOD + LF + PATH + LF + BODY_SHA256 + LF + TIMESTAMP + LF + NONCE`. Requests are POST only, with no query string, a JSON body of at most 131072 bytes, a timestamp within 60 seconds and a nonce that is not repeated within 10 minutes per key. The headers are `X-AVA-Signature`, `X-AVA-Key-Id` (the first 16 hex characters of the SHA-256 of the raw public key), `X-AVA-Timestamp` and `X-AVA-Nonce`. Every turn, conversation, investigation and epoch selector travels in the signed body.

## Endpoints

The agent listens on `AVA_AGENT_LISTEN` (default `172.31.248.3:3010`) and answers only Core-signed requests:

- `/turn` accepts a turn and returns 202 after the acceptance and the message are saved. Repeating a turn id does not run it again. Before bootstrap it returns 503 `not_ready`.
- `/resume` reports an approval outcome. Only `executed` starts the verification phase; `deferred` keeps the turn waiting.
- `/cancel` stops a turn without replying.
- `/revoke` deletes the events, summaries, stored results and turn records of the listed investigations and returns the counts.
- `/health` reports `starting`, `bootstrapped` or `degraded`, the API version and live turns.

## How a turn runs

The agent fetches the turn context from Core, checks the per-turn limits and the investigation budget Core sends, and runs up to 6 model rounds, 12 tool executions and 8 tool calls per round within 220 seconds. Calls beyond 8 in one round are not run and are reported to the model as errors. Core remains the authority on every budget.

The tool list comes only from the `tools` field of Core's turn context. When the subject changes, or the investigation budget runs out, the agent asks Core to close the investigation and open a new one (`/internal/agent/investigation`). Only a budget close carries the last summary into the new investigation.

## When a topic is finished

A final reply carries `subject_closed: true` when the topic is finished, and Core then closes the investigation as `finished`. That holds when all of these are true:

1. The turn answered the question directly: no approval card is pending and no verification is running.
2. The reply carries none of the kernel's own offer markers: a "Say continue" or "Say new topic" line, the topic-limit line, a last line that offers more ("Want the details?"), or a question back to the person.
3. The reply is not the short tier of a longer answer: no tool result this turn held more than three records and more records than the reply has lines. "more" then stays on the topic.
4. The investigation has had only this one turn.

The next message then opens a fresh investigation. Its first turn receives the chat's last six exchanges from Core (`recent`), shown to the model as a short block and never stored, so a follow-up such as "which one was missed?" keeps its context without one investigation running all day.

The prompt is rebuilt every round from Core's context, the latest summary and every later event. The history is condensed when it reaches 48 messages, 96 KiB or 70% of the model's context, whichever comes first. A tool call and its result are never split. An incomplete summary is retried once over a smaller window.

Results Core marks sensitive stay in memory for the turn only; the event log keeps a neutral receipt. Results over 8 KiB are stored separately and shown as a pointer. Stored results expire after 7 days and events after 30 days.

When an approval card is prepared, the agent sends an interim reply and waits. After an executed action it runs at most three read-only rounds and six read-only tool executions. These do not use up the original turn's allowance but count toward the investigation budget. Core evaluates the action's post-condition, and the reply reports Core's result: verified, not verified or inconclusive. If a final reply claims a change that Core has not executed, the agent replaces that claim with a fixed line.

Replies are plain text and carry the call, revision and alert ids found in tool results. Each reply is saved before delivery and retried until Core accepts it. After a restart, the agent asks Core which saved turns are still live, drops the rest and resumes from the last event.

The agent never starts a trial or reads a licence key. It shows the licence state Core sends. When it has lapsed, the agent replies with the AVA Bot licence line.

## Tests

Run from the repository root:

```
python -m pytest -q ava_bot/tests
```

The tests use an in-process fake Core that verifies the agent's signatures.

This directory uses the [Elastic License 2.0](LICENSE).
