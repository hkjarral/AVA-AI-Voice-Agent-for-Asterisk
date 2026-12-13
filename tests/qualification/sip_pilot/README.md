# Supervised SIP pilot

This advisory fixture exercises inbound PJSIP on an isolated Asterisk 20.20.1.
It never connects to an installed PBX. It covers the local-hybrid pipeline,
caller receipt and teardown, excluding FreePBX-generated routing, PSTN trunks,
charged APIs, perceived voice quality and deployment qualification.

## Before running

Use a trusted, reviewed checkout on a dedicated Linux x86_64 lab during an
exclusive test window. Docker access is privileged. Never run a contributor's
launcher or payload on a privileged host. The test uses a local Unix daemon,
a free loopback namespace, a Debian 12 AVA engine image with Python 3.11 and
an offline Local AI image with Faster-Whisper and Piper. Use approved, locally
present image IDs and model files. The engine image supplies the interpreter
and dependencies. A tmpfs under `/app` receives the selected Git source.
The Asterisk executable, Debian amd64 shared libraries including Asterisk
modules, and XML documentation must match that runtime. See the read-only
mounts in [run.sh](run.sh). No package downloads or system changes are needed.

Check host resources, Docker identity, idle state, installed service health and
restoration options first. Budget at least 4 GiB of free memory and two CPU
cores per container. If an installed service is unhealthy, active or under
maintenance, defer. Use a dedicated model directory containing only
`stt/faster_whisper_cache` (tiny.en) and `tts/en_US-lessac-medium.onnx` with
its JSON companion. Never supply a production data directory, .env or secrets.
Record the model hashes and Asterisk package version with the run.

Set these environment variables from an independently verified inventory.

| Variable | Value |
|---|---|
| `PILOT_HEAD` | Reviewed full 40-character commit at HEAD |
| `PILOT_DAEMON` | Expected local Docker daemon ID |
| `PILOT_ENGINE`, `PILOT_LOCAL` | Full local image IDs including the sha256 prefix |
| `PILOT_MODELS` | Absolute directory for offline test models |

From the repository root, run one transport at a time. Inspect the first
result and confirm the host remains healthy and idle before the second.

```sh
bash tests/qualification/sip_pilot/run.sh websocket
bash tests/qualification/sip_pilot/run.sh audiosocket
```

## What counts

* Each run starts an empty database, a standalone Asterisk confined to
  loopback and an offline model service sharing only its network namespace.
  The runner uses the shipped hybrid configuration with a test Agent, wideband
  profile, streaming STT and no tools. An HTTP stub returns a fixed response
  only when the last user turn contains the expected color. No paid service
  or external destination is reachable.
* The caller originates a real PJSIP leg to the fixture's own PCMU endpoint.
  The caller leg uses [AudioSocket framing](https://docs.asterisk.org/Configuration/Channel-Drivers/AudioSocket/)
  to exchange 8 kHz PCM in memory for both transports. Only the engine-facing
  transport changes. Ten echo controls require the ordered 700/1300 Hz marker
  and no AVA history. Controls alone cannot qualify an engine transport.
* Three hybrid trials follow. The caller checks the greeting for “garden”,
  sends a synthesized utterance about a blue bicycle and checks the reply for
  “bicycle” and “pickup”. A separate offline transcription of received audio
  uses the same local model. Check voiced duration, gaps and clipping in the
  receipts when investigating ambiguous results. Timing is measured from
  each listening window, excluding caller synthesis and preceding turns.
* Each turn requires one completed history record on the expected route,
  the recognized word “blue”, no tool or transfer, and recorded stages through
  hangup. The pilot checks idle channels, bridges, sessions, playbacks and
  timers plus stable history after a grace interval. This bounded observation
  cannot rule out later writes or long-term resource growth. Playback and
  provider session counts come from the engine's loopback `/sessions/stats`
  endpoint. A missing response blocks the run.

The first failure stops the batch. Preserve every private output directory,
including failed setups. The launcher prints its location. Pair each start
with a terminal record in `receipts.jsonl`. A missing record means interrupted
or unobserved. Check the first missing stage against the engine and Asterisk
logs in `evidence.tar`. Check the stub log and `local-ai.log` (captured directly from startup) for recognition failures.
No recordings are enabled. Logs can contain synthetic transcripts and local
metadata. Share only sanitized counts and timings.

The launcher stops only the containers whose IDs it created. Independent
deadlines bound both containers even if the launcher dies. On interruption
check `docker ps -a --filter label=ava.sip-pilot`, compare IDs to the private
identity file, and verify removal and host health before retrying. Keep the
signals advisory. A control failure, cleanup failure or unexplained regression
blocks expansion of this pilot. The ordinary test suite runs only the offline
checks in [test_sip_pilot.py](../../test_sip_pilot.py).
