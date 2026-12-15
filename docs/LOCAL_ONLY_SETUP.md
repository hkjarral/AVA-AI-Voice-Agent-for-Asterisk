# Fully Local Setup Guide

Run Asterisk AI Voice Agent completely on-premises with no cloud APIs.

This is the **canonical guide** for all local deployment topologies:

- [CPU-Only](#topology-1-cpu-only-single-machine) — everything on one machine, no GPU
- [GPU (same machine)](#topology-2-gpu-same-machine) — Asterisk + AI engine + GPU inference on one box
- [Split-Server (remote GPU)](#topology-3-split-server-remote-gpu) — PBX on one machine, GPU inference on another
- [Large MoE LLM on a small GPU](#optional-large-moe-models-on-a-small-gpu) — optional llama.cpp server for a bigger model, with any GPU topology

### CPU image security updates

Rebuild installed CPU Local AI images with their original backend flags. Both
stages install `libzstd1` and require `1.5.7+dfsg-1+deb13u1` or later to
address an information disclosure in Zstandard decompression.
[Debian advisory for CVE-2026-124851](https://security-tracker.debian.org/tracker/CVE-2026-124851)

Both stages also require `libc6` and `libc-bin` at `2.41-12+deb13u5` or later.
These checks apply with cached base images and with native-build backends
disabled. If the build reports an older package, check that the configured
Trixie security mirror is up to date, then rebuild. Preserve model volumes and
configuration, build the replacement before recreation, drain calls, and keep
unused services stopped.

These package floors apply to the Debian Trixie CPU image. The Ubuntu CUDA
image, Bookworm services and Python dependencies have separate security
updates and validation.

## Overview

For authenticated batch uploads using your installed local STT backend, see the
[OpenAI-compatible transcription API](OpenAI-Compatible-Transcription.md).
It has no cloud fallback or transcription UI; live calls take priority over its
single isolated batch worker. Preserve backend profiles/models during upgrades.

A fully local deployment uses:
- **STT**: Faster Whisper (recommended with GPU), Vosk, or Sherpa-ONNX
- **LLM**: Phi-3 Mini or other GGUF models via llama.cpp
- **TTS**: Kokoro (recommended) or Piper

## Choose Your Topology

| Topology | Hardware | Latency | Best For |
|----------|----------|---------|----------|
| **CPU-Only** | 8GB+ RAM, modern CPU | 5-15s per turn | Privacy, testing, low-volume |
| **GPU (same box)** | NVIDIA RTX 3060+ | 0.5-2s per turn | Production local, best UX |
| **Split-Server** | PBX box + remote GPU | 1-3s per turn | PBX on VPS, GPU on beefy box |

---

## Prerequisites (All Topologies)

- Docker and Docker Compose v2
- Asterisk 18+ with ARI enabled
- `sudo ./preflight.sh --apply-fixes` run at least once

---

## Topology 1: CPU-Only (Single Machine)

Everything runs on one machine with no GPU.

### Prerequisites

- 8GB+ RAM (16GB recommended)
- Modern CPU (2020+) for reasonable LLM inference speed
- No GPU required

### 1. Environment Variables (.env)

```bash
# STT — Vosk is CPU-friendly; Faster Whisper also works on CPU but is slower without GPU
LOCAL_STT_BACKEND=vosk
LOCAL_STT_MODEL_PATH=/app/models/stt/vosk-model-en-us-0.22

# TTS — Kokoro (premium quality) or Piper (lightweight)
LOCAL_TTS_BACKEND=kokoro
KOKORO_VOICE=af_heart

# LLM — Small model for CPU; TinyLlama for speed, Phi-3 for quality
LOCAL_LLM_MODEL_PATH=/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf
LOCAL_LLM_GPU_LAYERS=0
LOCAL_LLM_CONTEXT=512
LOCAL_LLM_MAX_TOKENS=32

# WebSocket — default host-network loopback
LOCAL_WS_URL=ws://127.0.0.1:8765

# No cloud providers needed
# OPENAI_API_KEY=
# DEEPGRAM_API_KEY=
```

### 2. Start Services

```bash
docker compose -p asterisk-ai-voice-agent up -d --build local_ai_server ai_engine admin_ui
```

### 3. Verify

```bash
docker logs local_ai_server | grep -E "STT|LLM|TTS"
# Expected:
#   ✅ STT model loaded: vosk-model-en-us-0.22
#   ✅ LLM model loaded: phi-3-mini-4k-instruct.Q4_K_M.gguf
#   ✅ TTS backend: Kokoro initialized
```

**Expected latency:** 5-15s per turn on modern CPU, depending on model size.

---

## Topology 2: GPU (Same Machine)

Asterisk, `ai_engine`, and `local_ai_server` all on one box with an NVIDIA GPU.

### Prerequisites

- NVIDIA GPU: RTX 3060 (12GB VRAM) minimum, RTX 4060 Ti+ recommended
- NVIDIA drivers installed (`nvidia-smi` must work)
- [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html) installed

**Quick nvidia-container-toolkit install (Debian/Ubuntu):**

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | \
  sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

### 1. Run Preflight

```bash
sudo ./preflight.sh --apply-fixes
# Preflight detects GPU and sets GPU_AVAILABLE=true in .env
```

> **Tip:** If this machine is a dedicated GPU inference server (no Asterisk), use `--local-server` to skip Asterisk/Admin UI checks:
> ```bash
> sudo ./preflight.sh --apply-fixes --local-server
> ```

### 2. Environment Variables (.env)

```bash
# STT — Faster Whisper is best with GPU (CUDA acceleration)
LOCAL_STT_BACKEND=faster_whisper
LOCAL_STT_MODEL_PATH=base
# Alternatives: tiny, small, medium, large-v3

# TTS — Kokoro HuggingFace mode (auto-downloads, best quality)
LOCAL_TTS_BACKEND=kokoro
KOKORO_MODE=hf
KOKORO_VOICE=af_heart

# LLM — GPU-accelerated inference
LOCAL_LLM_MODEL_PATH=/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf
LOCAL_LLM_GPU_LAYERS=-1          # -1 = AVA auto-selects a conservative layer count
LOCAL_LLM_CONTEXT=4096           # larger context with GPU headroom
LOCAL_LLM_MAX_TOKENS=150

# WebSocket — default host-network loopback
LOCAL_WS_URL=ws://127.0.0.1:8765
```

### 3. Build with GPU Compose Overlay

The GPU compose file (`docker-compose.gpu.yml`) builds a CUDA-enabled `local_ai_server` image using `Dockerfile.gpu`:

The GPU image packages Python 3.11.15 in both build and runtime stages because
WebSockets 17.4 requires Python 3.11 or newer. It retains CUDA 12.4.1/cuDNN and
does not use Ubuntu 22.04's Python 3.10. A digest-pinned uv bootstrap downloads
the managed interpreter during the build; the runtime contains the interpreter
and venv at the same paths, without requiring uv or host Python. Both stages
point Python TLS at Ubuntu's maintained CA bundle. Native GPU
inference still requires the NVIDIA driver/toolkit and separate hardware testing.

<a id="v774-dependency-and-gpu-compatibility"></a>

#### v7.7.5 dependency and GPU compatibility

The dependency set introduced in v7.7.4 remains in v7.7.5. Rebuild installed
Local AI images with the original backend flags when upgrading from an older image to receive
Torch 2.13.0, TorchAudio 2.11.0, Transformers 5.10.1 and Hugging Face Hub 1.27.0.
Both Dockerfiles constrain optional installs to the shared pins. MeloTTS includes
SoXR for its BERT path, and the existing T-one source revision is adapted to Hub
1.x. Faster-Whisper can reuse its persistent model cache after an HTTPX proxy
connection failure; a missing cache still needs model access.

Locally stored Kokoro models select CUDA when available and CPU otherwise. If
moving the model to CUDA fails, initialization logs a warning and retries on CPU
so limited VRAM or an unusable CUDA runtime can retain speech output. The chosen
device is logged; real-GPU inference and call latency still require hardware checks.

Torch and TorchAudio in the CUDA image use official CUDA 12.6 (`cu126`) wheels;
the image base remains CUDA 12.4.1/cuDNN and managed Python 3.11.15. Hosted GPU
packaging checks cover installed versions, imports, cuDNN loading, resampling
and llama.cpp linkage on a CPU runner. They do not establish physical-GPU
inference or compatibility with every installed NVIDIA driver. Preserve your
previous image/model set and qualify the selected hardware/backends before
rollout. The [v7.7.5 matrix](baselines/golden/v7.7.5-validation-matrix.md) records
existing evidence and the maintainer's waiver of additional deployment, runtime,
live-call and upgrade testing only. Required CI, image and security checks remain
mandatory publication gates; this waiver does not satisfy or waive them.
Only load trusted model artifacts; the dependency update does not make arbitrary
model code or pickle files safe.

> AVA's supported GPU image is NVIDIA CUDA-only. AMD/ROCm and Apple Metal are
> not currently implemented by the Docker deployment path; those hosts must use
> CPU mode unless they maintain a custom inference server.

The default llama.cpp build remains portable across supported NVIDIA GPUs. If a
source build fails or you deliberately want to target one GPU generation, set
`LLAMA_CUDA_ARCHITECTURES` before building (for example `70` for Tesla
V100/V100S). This is a build-time CMake value, not the number of LLM layers, and
changing it requires rebuilding `local_ai_server`.

```bash
docker compose -p asterisk-ai-voice-agent \
  -f docker-compose.yml -f docker-compose.gpu.yml \
  up -d --build local_ai_server

```

Start `ai_engine` and `admin_ui` (no GPU needed for these):

```bash
docker compose -p asterisk-ai-voice-agent up -d --build ai_engine admin_ui
```

### 4. Verify GPU is Accessible

```bash
# Check container sees GPU
docker compose -p asterisk-ai-voice-agent \
  -f docker-compose.yml -f docker-compose.gpu.yml \
  exec local_ai_server nvidia-smi

# Check models loaded
docker logs local_ai_server | grep -E "STT|LLM|TTS|GPU|CUDA"
```

**Expected latency:** ~500ms-2s per turn. Community-validated on RTX 4090: ~665ms E2E with Faster Whisper + Phi-3 + Kokoro.

---

## Topology 3: Split-Server (Remote GPU)

PBX + `ai_engine` on Machine A, `local_ai_server` on Machine B (GPU box).

This is common for production: a small VPS runs Asterisk/ai_engine, and a beefy box (or cloud GPU) handles inference.

### Machine B (GPU Server) — local_ai_server only

Before updating or rolling back this host, pause new calls and drain active calls
on every engine that uses it. No local `ai_engine` exists to verify remote call
state, so the updater refuses Local AI runtime changes unless the operator has
verified that drain and explicitly sets `AAVA_UPDATE_FORCE_ACTIVE_CALLS=true`.
An image-only build does not recreate the service. See the
[upgrade recovery procedure](CLI_TOOLS_GUIDE.md#interrupted-docker-builds-and-same-version-recovery).

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk

# --local-server skips Asterisk/Admin UI checks (not needed on GPU-only box)
sudo ./preflight.sh --apply-fixes --local-server
```

**.env on GPU machine:**

```bash
# Bind to all interfaces so the PBX machine can reach us
LOCAL_WS_HOST=0.0.0.0
LOCAL_WS_PORT=8765
LOCAL_WS_AUTH_TOKEN=<generate-a-strong-random-token>

# STT/TTS/LLM config (same as Topology 2)
LOCAL_STT_BACKEND=faster_whisper
LOCAL_STT_MODEL_PATH=base
LOCAL_TTS_BACKEND=kokoro
KOKORO_MODE=hf
KOKORO_VOICE=af_heart
LOCAL_LLM_MODEL_PATH=/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf
LOCAL_LLM_GPU_LAYERS=-1
LOCAL_LLM_CONTEXT=4096
```

**Start local_ai_server with GPU:**

```bash
docker compose -p asterisk-ai-voice-agent \
  -f docker-compose.yml -f docker-compose.gpu.yml \
  up -d --build local_ai_server
```

### Machine A (PBX Server) — ai_engine + admin_ui only

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
sudo ./preflight.sh --apply-fixes
```

**.env on PBX machine:**

```bash
# Point to the remote GPU server
LOCAL_WS_URL=ws://<gpu-machine-ip>:8765
LOCAL_WS_AUTH_TOKEN=<same-token-as-gpu-machine>
LOCAL_WS_CONNECT_TIMEOUT=5.0
LOCAL_WS_RESPONSE_TIMEOUT=10.0
```

**Start only ai_engine + admin_ui (no local_ai_server):**

```bash
docker compose -p asterisk-ai-voice-agent up -d --build ai_engine admin_ui
```

### Network Requirements

- **Port 8765/tcp** open from Machine A → Machine B
- **Auth token** must match on both sides (`LOCAL_WS_AUTH_TOKEN`)
- **Latency**: ideally same LAN (<5ms RTT); works over WAN but adds to E2E

### Security

When `LOCAL_WS_HOST=0.0.0.0`, the inference server is exposed on the network. **Always set `LOCAL_WS_AUTH_TOKEN`** and restrict access via firewall:

```bash
# On GPU machine — only allow PBX machine IP
sudo ufw allow from <pbx-machine-ip> to any port 8765
```

---

## Verify Each Component

### Quick Check (recommended)

One command to verify STT, LLM, and TTS are all working:

```bash
# GPU on same host
agent check --local

# Remote GPU server
agent check --remote <gpu-ip>

# Without the Go CLI binary (standalone script)
python3 scripts/check_local_server.py --local
python3 scripts/check_local_server.py --remote <gpu-ip>
```

See [CLI Tools Guide](CLI_TOOLS_GUIDE.md#local-ai-server-round-trip) for full flag reference.

The Admin UI connects directly to the configured Local AI WebSocket URL, including
remote URLs. It ignores environment and system proxy settings for these connections,
preserving the behavior used before WebSockets 17. Other HTTP clients retain their
existing proxy behavior.

### Manual Verification (advanced)

The commands below test each component individually. The server uses **WebSocket** (not HTTP), so these commands use Python with the `websockets` library (pre-installed in the container).

> **Remote testing:** Replace `ws://127.0.0.1:8765` with `ws://<gpu-ip>:8765` to test from another machine. If `LOCAL_WS_AUTH_TOKEN` is set, add auth (see [auth example](#with-authentication) below).

### 1. Status Check (are models loaded?)

```bash
docker exec local_ai_server python3 -c "
import asyncio, json, websockets
async def main():
    ws = await websockets.connect('ws://127.0.0.1:8765', open_timeout=5, max_size=None)
    await ws.send(json.dumps({'type': 'status'}))
    r = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    await ws.close()
    m = r.get('models', {}); g = r.get('gpu', {})
    for k in ('stt','llm','tts'):
        info = m.get(k, {})
        print(k.upper() + ':', info.get('backend','?'), '| loaded=' + str(info.get('loaded')), '|', info.get('display','?'))
    print('GPU:', g.get('name','none'), '| usable=' + str(g.get('runtime_usable')))
asyncio.run(main())
"
```

Expected:

```text
STT: faster_whisper | loaded=True | Faster-Whisper (base)
LLM: loaded=True | phi-3-mini-4k-instruct.Q4_K_M.gguf | gpu_layers=50
TTS: kokoro | loaded=True | Kokoro (af_heart, mode=hf)
GPU: NVIDIA GeForce RTX 4090 | usable=True
```

### 2. Test LLM (text generation)

```bash
docker exec local_ai_server python3 -c "
import asyncio, json, websockets, time
async def main():
    ws = await websockets.connect('ws://127.0.0.1:8765', open_timeout=5, max_size=None)
    t0 = time.time()
    await ws.send(json.dumps({'type': 'llm_request', 'text': 'Say hello in one sentence.', 'mode': 'llm'}))
    r = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
    await ws.close()
    print('LLM response:', r.get('text', '')[:200])
    print('Latency: %.2fs' % (time.time() - t0))
asyncio.run(main())
"
```

Expected: a text response in <1s on GPU, 5-15s on CPU.

### 3. Test TTS (speech synthesis)

```bash
docker exec local_ai_server python3 -c "
import asyncio, json, websockets, time
async def main():
    ws = await websockets.connect('ws://127.0.0.1:8765', open_timeout=5, max_size=None)
    t0 = time.time()
    await ws.send(json.dumps({'type': 'tts_request', 'text': 'Hello, this is a test of text to speech.', 'response_format': 'json'}))
    r = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
    await ws.close()
    print('TTS audio:', r.get('byte_length', 0), 'bytes |', r.get('encoding'), r.get('sample_rate_hz'), 'Hz')
    print('Latency: %.2fs' % (time.time() - t0))
asyncio.run(main())
"
```

Expected: audio bytes > 0, encoding=mulaw, sample_rate=8000, latency <0.5s on GPU.

### 4. Test STT (speech recognition — full round-trip)

This generates speech via TTS, then feeds it back into STT to verify the full audio pipeline:

```bash
docker exec local_ai_server python3 -c "
import asyncio, json, websockets, time, base64, audioop
async def main():
    # Generate test audio via TTS
    ws1 = await websockets.connect('ws://127.0.0.1:8765', open_timeout=5, max_size=None)
    await ws1.send(json.dumps({'type': 'tts_request', 'text': 'Hello, this is a test of the speech recognition system.', 'response_format': 'json'}))
    tts = json.loads(await asyncio.wait_for(ws1.recv(), timeout=15))
    audio_mulaw = base64.b64decode(tts.get('audio_data', ''))
    await ws1.close()
    print('TTS generated:', len(audio_mulaw), 'bytes')

    # Convert mulaw 8kHz -> PCM16 16kHz for STT
    pcm16k, _ = audioop.ratecv(audioop.ulaw2lin(audio_mulaw, 2), 2, 1, 8000, 16000, None)

    # Send to STT on a fresh connection
    ws2 = await websockets.connect('ws://127.0.0.1:8765', open_timeout=5, max_size=None)
    await ws2.send(json.dumps({'type': 'set_mode', 'mode': 'stt'}))
    await asyncio.wait_for(ws2.recv(), timeout=5)
    t0 = time.time()
    await ws2.send(json.dumps({'type': 'audio', 'data': base64.b64encode(pcm16k).decode(), 'mode': 'stt', 'rate': 16000}))

    transcript = ''
    try:
        while True:
            raw = await asyncio.wait_for(ws2.recv(), timeout=10)
            if isinstance(raw, str):
                msg = json.loads(raw)
                if msg.get('type') == 'stt_result' and msg.get('is_final') and msg.get('text', '').strip():
                    transcript = msg['text']
                    break
    except asyncio.TimeoutError:
        pass
    await ws2.close()
    print('STT result:', repr(transcript) if transcript else '(no transcript)')
    print('Latency: %.2fs' % (time.time() - t0))
asyncio.run(main())
"
```

Expected: transcript should closely match the TTS input text.

### With Authentication

If `LOCAL_WS_AUTH_TOKEN` is set (required for split-server), add auth before any request:

```bash
# Add this after connecting, before sending any other message:
# await ws.send(json.dumps({'type': 'auth', 'auth_token': 'YOUR_TOKEN'}))
# r = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
# assert r.get('status') == 'ok', f"Auth failed: {r}"

# Example: remote status check with auth
python3 -c "
import asyncio, json, websockets
async def main():
    ws = await websockets.connect('ws://<gpu-ip>:8765', open_timeout=5, max_size=None)
    await ws.send(json.dumps({'type': 'auth', 'auth_token': 'YOUR_TOKEN'}))
    auth = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    assert auth.get('status') == 'ok', 'Auth failed: ' + str(auth)
    await ws.send(json.dumps({'type': 'status'}))
    r = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
    await ws.close()
    print(json.dumps(r, indent=2))
asyncio.run(main())
"
```

> **Note:** For remote testing without `websockets` installed, use `pip3 install websockets` or run via `docker exec` on the GPU machine.

---

## AI Agent Configuration (config/ai-agent.yaml)

This applies to **all topologies**. The key settings:

```yaml
default_provider: local
active_pipeline: local_only

# Both transports are supported for pipelines. ExternalMedia + file playback is
# the most extensively validated local-only baseline; AudioSocket + file
# playback is supported as documented in Transport-Mode-Compatibility.md.
audio_transport: externalmedia

providers:
  local:
    type: full
    enabled: true
    capabilities: [stt, llm, tts]
    base_url: ${LOCAL_WS_URL:-ws://127.0.0.1:8765}
    auth_token: ${LOCAL_WS_AUTH_TOKEN:-}

  local_stt:
    type: local
    enabled: true
    capabilities: [stt]
    ws_url: ${LOCAL_WS_URL:-ws://127.0.0.1:8765}
    auth_token: ${LOCAL_WS_AUTH_TOKEN:-}

  local_llm:
    type: local
    enabled: true
    capabilities: [llm]
    ws_url: ${LOCAL_WS_URL:-ws://127.0.0.1:8765}
    auth_token: ${LOCAL_WS_AUTH_TOKEN:-}

  local_tts:
    type: local
    enabled: true
    capabilities: [tts]
    ws_url: ${LOCAL_WS_URL:-ws://127.0.0.1:8765}
    auth_token: ${LOCAL_WS_AUTH_TOKEN:-}

pipelines:
  local_only:
    stt: local_stt
    llm: local_llm
    tts: local_tts
    options:
      stt:
        streaming: true
        chunk_ms: 160
        stream_format: pcm16_16k
        mode: stt
      llm:
        # NOTE: Do NOT include OpenAI model names or URLs here.
        # The local LLM path is configured via LOCAL_LLM_MODEL_PATH in .env
        temperature: 0.7
        max_tokens: 150
      tts:
        format:
          encoding: mulaw
          sample_rate: 8000

contexts:
  default:
    provider: local
    greeting: |
      Hello! I'm your AI assistant running completely locally.
      How can I help you today?
    prompt: |
      You are a helpful AI assistant. Be concise and friendly.
      Keep responses under 2 sentences when possible.
```

> **Transport note:** ExternalMedia RTP + file playback remains the most extensively validated local-only pipeline path. AudioSocket + pipeline file playback is also supported; use the release-specific validation matrix in [Transport Compatibility](Transport-Mode-Compatibility.md) when choosing a production baseline.

### Important: Do NOT include cloud model names

```yaml
# ❌ WRONG - causes validation errors
pipelines:
  local_only:
    options:
      llm:
        model: gpt-4o-mini
        base_url: https://api.openai.com/v1

# ✅ CORRECT - model path is set via LOCAL_LLM_MODEL_PATH in .env
pipelines:
  local_only:
    options:
      llm:
        temperature: 0.7
        max_tokens: 150
```

---

## Model Downloads

Models are **not bundled** in Docker images. Download them via:

1. **Admin UI → Models Page** (recommended — visual download + progress)
2. **Setup script**: `./scripts/model_setup.sh`
3. **Manual download** into `./models/{stt,tts,llm}/`

### Supported STT Models

**Faster Whisper** (recommended with GPU — CUDA accelerated):
- `tiny.en`, `tiny`, `base`, `small`, `medium`, `large-v3`
- Set `LOCAL_STT_BACKEND=faster_whisper` and `LOCAL_STT_MODEL_PATH=base`
- GPU builds include Faster Whisper by default (`docker-compose.gpu.yml`)
- CPU builds: set `INCLUDE_FASTER_WHISPER=true` before building
- `tiny.en` is the fastest CPU demo option. Pair it with `FASTER_WHISPER_DEVICE=cpu` and `FASTER_WHISPER_COMPUTE_TYPE=int8` (or pick those in the Models page Device/Compute selectors). See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md#local-ai-server-local-pipelines) for the full matrix. Faster-Whisper downloads model weights on first load into `models/stt/faster_whisper_cache`; apply the model once after deployment to pre-warm that cache before a live demo.

**Vosk** (CPU-friendly, offline, good accuracy):
- `vosk-model-en-us-0.22` (English, recommended)
- `vosk-model-small-en-us-0.15` (English, smaller/faster)
- `vosk-model-nl-0.22` (Dutch)
- See [Vosk Models](https://alphacephei.com/vosk/models)

**Sherpa-ONNX Streaming** (lower latency):
- `sherpa-onnx-streaming-zipformer-en-2023-06-26` (English)
- Use with `SHERPA_MODEL_TYPE=online`
- Best fit for the existing online Sherpa backend

**Sherpa-ONNX Offline Transducer** (VAD-gated):
- `sherpa-onnx-zipformer-en-2023-06-26` (English verification model)
- `sherpa-onnx-zipformer-gigaspeech-2023-12-12` (English fallback)
- `sherpa-onnx-zipformer-ru-2024-09-18` (Russian follow-up after English passes)
- Use with `SHERPA_MODEL_TYPE=offline`
- Offline mode requires a non-streaming transducer model. Do not point offline mode at `sherpa-onnx-streaming-*` models.
- Typical offline tuning knobs:
  - `SHERPA_VAD_MODEL_PATH=/app/models/vad/silero_vad.onnx`
  - `SHERPA_VAD_THRESHOLD=0.35`
  - `SHERPA_VAD_MIN_SILENCE_MS=700`
  - `SHERPA_VAD_MIN_SPEECH_MS=200`
  - `SHERPA_OFFLINE_PREROLL_MS=350`
  - `SHERPA_OFFLINE_DEBUG_SEGMENTS=true` for targeted diagnostics only
- See [Sherpa-ONNX Models](https://github.com/k2-fsa/sherpa-onnx/releases)

<a id="sherpa-onnx-offline-sensevoice-vad-gated-multilingual"></a>

**Sherpa-ONNX Offline SenseVoice** (VAD-gated, multilingual):
- `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17` (~155 MB, original SenseVoiceSmall export; Chinese, English, Japanese, Korean, Cantonese)
- Use with `SHERPA_MODEL_TYPE=offline`; no extra dependencies beyond the bundled `sherpa-onnx`
- SenseVoice is detected automatically when the model directory contains `model.onnx` or `model.int8.onnx` plus `tokens.txt` (no `encoder*.onnx`)
- `SHERPA_SENSE_VOICE_LANGUAGE=auto` (or `zh`, `en`, `ja`, `ko`, `yue` to pin a language)
- `SHERPA_SENSE_VOICE_USE_ITN=true` adds punctuation and digit formatting (the Cantonese fine-tuned `...-int8-2025-09-09` export also loads, but does not produce punctuation)
- Emotion and audio-event tags are not added to transcripts; they are logged at debug level
- The same VAD tuning knobs as the offline transducer apply. Offline initialization requires a Silero VAD file at `SHERPA_VAD_MODEL_PATH`. When unset, the server uses `/app/models/vad/silero_vad.onnx` and downloads it if missing. Manual installs outside `/app` should set an existing VAD file path or make the default location writable; download or file-creation failure prevents initialization.
- Language and punctuation can also be changed from the Models page, Environment page or Health widget; the status panel shows the effective values. The Local Provider editor links to these global controls. Saving a provider does not apply them.
- A directory with both `encoder*.onnx` and `model.onnx` loads as a transducer (a warning names the ignored file). A `model.onnx` without SenseVoice metadata is rejected at startup with the missing keys listed
- Each decoded segment logs `call_id`, `audio_ms`, `decode_ms` and the real-time factor at INFO level

**T-one** (Russian telephony streaming CTC):
- Requires rebuild: `docker compose build --build-arg INCLUDE_TONE=true local_ai_server`
- Set `LOCAL_STT_BACKEND=tone`
- Provide:
  - `TONE_MODEL_PATH=/app/models/stt/t-one`
  - `TONE_DECODER_TYPE=beam_search` or `greedy`
  - `TONE_KENLM_PATH=/app/models/stt/t-one/kenlm.bin` when using `beam_search`
- T-one expects 8 kHz audio internally; `local_ai_server` handles 16 kHz to 8 kHz conversion and 300 ms chunk framing.
- Recommended for Russian community validation when you want the upstream T-one path instead of Sherpa/Whisper.

**Kroko Embedded** (optional, requires rebuild):
- `docker compose build --build-arg INCLUDE_KROKO_EMBEDDED=true local_ai_server`
- Models: Download from Admin UI → Models Page

**Whisper.cpp** (optional, GGML-based offline STT):
- Uses `pywhispercpp` with GGML Whisper models (e.g., `ggml-base.bin`, `ggml-small.bin`)
- Set `LOCAL_STT_BACKEND=whisper_cpp` and `LOCAL_WHISPER_CPP_MODEL_PATH=/app/models/stt/ggml-base.bin`
- Requires rebuild: `docker compose build --build-arg INCLUDE_WHISPER_CPP=true local_ai_server`

### Supported LLM Models (GGUF)

- `qwen2.5-1.5b-instruct-q4_k_m.gguf` (**recommended for CPU** — 940MB, ~15-30 tok/s, reliable tool calling)
- `phi-3-mini-4k-instruct.Q4_K_M.gguf` (good quality but slow on CPU ~0.8 tok/s — better with GPU)
- `tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf` (smallest, fastest on CPU, lower quality)
- `phi-3-mini-128k-instruct.Q4_K_M.gguf` (larger context, GPU recommended)
- Any llama.cpp compatible GGUF model

> **CPU Performance Note:** Qwen 2.5-1.5B delivers ~7-9s per voice response with streaming overlap enabled (vs 19-24s with Phi-3). The Setup Wizard auto-recommends this model for CPU-only deployments. Enable `streaming.pipeline_streaming_overlap: true` and `streaming.pipeline_filler_enabled: true` in `ai-agent.yaml` for best perceived latency.

### Supported TTS Models

**Kokoro** (recommended — premium quality):
- **HuggingFace mode** (recommended): `KOKORO_MODE=hf` — auto-downloads from HF Hub
- **Local mode**: `KOKORO_MODE=local` — uses pre-downloaded model files
- **API mode** (not fully local): `KOKORO_MODE=api`
- Voices: `af_heart`, `af_bella`, `am_adam`, `bf_emma`, `bm_george`, etc.

**Piper** (lightweight, many languages):
- `en_US-lessac-medium.onnx` (English, recommended)
- Various voices/languages available

---

## Runtime Mode (LOCAL_AI_MODE)

The `local_ai_server` runtime mode controls which components are preloaded at startup:

| Mode | Components | When to Use |
|------|-----------|-------------|
| `full` | STT + LLM + TTS | GPU hosts, or CPU hosts with ≥16GB RAM |
| `minimal` | STT + TTS only | CPU-only hosts with limited RAM (skips LLM preload, except a remote LLM) |

**Default behavior** (if `LOCAL_AI_MODE` is unset):
- `GPU_AVAILABLE=true` → defaults to `full`
- `GPU_AVAILABLE=false` → defaults to `minimal`

Set explicitly in `.env` to override: `LOCAL_AI_MODE=full`

---

## Verify and Test

### Health Check

```bash
curl http://localhost:15000/health
# Expected: {"status":"healthy"}
```

### Place a Test Call

See [Installation Guide](INSTALLATION.md#first-successful-call-canonical-checklist) for the full first-call checklist.

### Community Test Report

After a successful call, generate a report for the Community Test Matrix:

```bash
agent rca --local
# Or run directly:
python3 scripts/local_test_report.py --project-root .
```

This outputs hardware, model, latency, and tool-call data for [COMMUNITY_TEST_MATRIX.md](COMMUNITY_TEST_MATRIX.md).

---

## Optional: Large MoE Models on a Small GPU

A Mixture-of-Experts model such as Qwen3-30B-A3B activates only about 3B of its
30B parameters per token. With llama.cpp's `--n-cpu-moe`, attention and the KV
cache stay on the GPU while the expert weights live in system RAM, so a model far
larger than the card's VRAM still answers at conversational speed. The built-in
`local_ai_server` LLM does not do this split, so this setup runs the official
llama.cpp server next to it and uses it as an OpenAI-compatible LLM in a modular
pipeline. STT and TTS keep using `local_ai_server`.

Contributor-measured example (one host, not release qualification; your numbers will differ): Qwen3-30B-A3B-Instruct-2507
Q4_K_M on an 8 GB NVIDIA GPU, expert weights in DDR4 system RAM, about 240
tokens/s prompt processing and 17 tokens/s generation.

**Requirements**

- NVIDIA driver and nvidia-container-toolkit, as for [Topology 2](#topology-2-gpu-same-machine)
- GPU with 8 GB VRAM or more (attention layers, KV cache)
- Free system RAM of roughly the model file size plus a few GB (about 22 GB for a 30B Q4_K_M model)
- A GGUF build of an instruct MoE model with a tool-calling chat template

**1. Download the model**

This example uses the Q4_K_M quantisation (about 18.6 GB) from the public
[unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF](https://huggingface.co/unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF)
repository, which downloads without a Hugging Face account. From the repository root:

```bash
mkdir -p models/llm
curl -L -C - -o models/llm/Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf \
  https://huggingface.co/unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF/resolve/main/Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf
```

`-C -` resumes an interrupted download. Any other instruct MoE GGUF works the same
way: put it in `./models/llm/` (or set `LLAMA_MOE_MODELS_DIR`) and use its file name below.

**2. Start the llama.cpp server**

```bash
LLAMA_MOE_MODEL_FILE=Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf \
  docker compose -f docker-compose.yml -f docker-compose.llama-moe.yml up -d llama_moe

# Wait for "server is listening" (docker logs -f llama_moe), then check
curl -s http://127.0.0.1:8081/health
curl -s http://127.0.0.1:8081/v1/models
```

Put `LLAMA_MOE_MODEL_FILE` in `.env` so later `docker compose` commands find it.
The health check answers `{"status":"ok"}` once the model is loaded, and
`/v1/models` lists the `local-moe` alias used below.

The overlay ([docker-compose.llama-moe.yml](../docker-compose.llama-moe.yml)) reads
these optional variables from `.env` or the shell:

| Variable | Default | Purpose |
|----------|---------|---------|
| `LLAMA_MOE_MODEL_FILE` | (required) | GGUF file name inside the models directory |
| `LLAMA_MOE_MODELS_DIR` | `./models/llm` | Host directory mounted read-only at `/models` |
| `LLAMA_MOE_PORT` | `8081` | Listen port (the healthcheck follows it) |
| `LLAMA_MOE_HOST` | `127.0.0.1` | Listen address; keep it on loopback unless a firewall protects it |
| `LLAMA_MOE_ALIAS` | `local-moe` | Model name the API reports; use it as `chat_model` |
| `LLAMA_MOE_CPU_MOE_LAYERS` | `99` | Layers whose experts stay in RAM; lower it to move some experts to spare VRAM |
| `LLAMA_MOE_CTX` | `16384` | Total context, shared by the parallel slots |
| `LLAMA_MOE_PARALLEL` | `2` | Parallel request slots |
| `LLAMA_MOE_THREADS` | `8` | CPU threads for the expert layers, about the physical core count |
| `LLAMA_MOE_IMAGE` | `ghcr.io/ggml-org/llama.cpp:server-cuda-v1.1.1` | llama.cpp server image; set a newer `server-cuda-v<version>` tag to upgrade |

If you add your own arguments, keep each one a separate quoted string in the
`command:` list, and keep the healthcheck URL on the same port as `--port`. On a
multi-socket server, `--numa distribute` can help generation speed.

**3. Point a pipeline at it**

Add the provider and pipeline to `config/ai-agent.local.yaml` (or paste them in the
Admin UI **Raw YAML** editor). `chat_base_url` uses the overlay's port and
`chat_model` its alias; change both if you changed `LLAMA_MOE_PORT` or `LLAMA_MOE_ALIAS`.

```yaml
providers:
  moe_llm:
    type: openai
    enabled: true
    capabilities: [llm]
    chat_base_url: http://127.0.0.1:8081/v1
    chat_model: local-moe
    api_key: not-needed   # the overlay runs the server without an API key

pipelines:
  local_moe:
    stt: local_stt
    llm: moe_llm
    tts: local_tts
    options:
      llm:
        temperature: 0.7
        max_tokens: 200
      stt:
        streaming: true
        chunk_ms: 160
        stream_format: pcm16_16k
        mode: stt
      tts:
        format:
          encoding: mulaw
          sample_rate: 8000

active_pipeline: local_moe
```

Tool calls work through the server's `--jinja` chat template. The first turn of
a call reads the whole system prompt and tool schemas, so keep prompts focused;
later turns reuse the server's prompt cache.

**4. Apply the configuration**

Restart the AI Engine so it loads the new provider and pipeline: follow the
Admin UI's apply/restart prompt after saving, or run:

```bash
docker compose restart ai_engine
```

Agents own their provider or pipeline, so in **Agents** set the Agent you will call
to **[Pipeline] local_moe** (`active_pipeline` above only changes the engine default).

**5. Place a test call**

Call the Agent as in [First successful call](FIRST_CALL.md#4-install-the-generated-dialplan-and-route-a-test-call):
listen for the greeting, ask a simple question and hear a relevant reply. While
the call runs, `docker logs -f llama_moe` should show a request for each caller
turn. If the Agent does not answer, check that `curl -s http://127.0.0.1:8081/health`
still reports ok and look for the pipeline error in **Call History** or
`docker logs ai_engine`.

**Optional: share the server with `local_ai_server`**

Full Local agents and the `local_llm` pipeline adapter use `local_ai_server`'s
own LLM. To serve them from the same llama.cpp server instead of loading a
second model, set in `.env`:

```bash
LOCAL_LLM_BACKEND=openai_compatible
LOCAL_LLM_BASE_URL=http://127.0.0.1:8081   # as seen from local_ai_server; /v1 is optional
LOCAL_LLM_MODEL=local-moe                  # the alias from /v1/models; empty uses the first one
#LOCAL_LLM_API_KEY=                        # only if the server requires a key
LOCAL_LLM_CONTEXT=8192                     # the server's context per slot
```

Over `http://` the API key travels in clear text, so use `https://` or a
loopback/private-LAN address; the standard `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`
environment variables apply to these requests.

Then recreate the container: `docker compose up -d --force-recreate local_ai_server`.
`local_ai_server` then loads no GGUF, also with `LOCAL_AI_MODE=minimal`. It sends
chat and completion requests with the `LOCAL_LLM_*` sampling settings
(`MAX_TOKENS`, `TEMPERATURE`, `TOP_P`, `REPEAT_PENALTY`, `STOP_TOKENS`,
`INFER_TIMEOUT_SEC`); GPU layers and the model are set on the llama.cpp
server. `local_ai_server` still trims the conversation to `LOCAL_LLM_CONTEXT`
tokens, which defaults to 8192 in this mode. Without the server's tokenizer it
can only estimate: a text counts as the larger of its word count and a third of
its character count, so compact JSON (tool schemas) is trimmed earlier than its
word count suggests. Set it to the server's context per slot
(`LLAMA_MOE_CTX` / `LLAMA_MOE_PARALLEL`, for example 8192). The installer
writes `LOCAL_LLM_CONTEXT=512` or `1024` for a local GGUF, which would trim
every remote prompt hard, so raise it; `local_ai_server` logs a warning when it
is below 2048 in this mode.
Calls are still serialized one at a time inside `local_ai_server`.
The Admin UI Models page shows the LLM as `local-moe (remote)`, and the Local
provider's **Currently Loaded** panel shows `local-moe` with a Remote badge.
It counts as loaded while
`/v1/models` answers and lists the model; otherwise the error is shown there.
Leave `LOCAL_LLM_CHAT_FORMAT` empty so the server's own `--jinja` template is
used. Without `LOCAL_LLM_BACKEND`, `local_ai_server` loads its own GGUF as
before; a value other than `llama_cpp` or `openai_compatible` stops
`local_ai_server` at startup, and so does a `LOCAL_LLM_BASE_URL` that is not a
plain `http(s)://host[:port]` URL.

---

## Troubleshooting

### Validation Errors

If you see "Pipeline LLM validation FAILED" but calls still work:
- Confirm `LOCAL_WS_URL` matches your Docker networking mode:
  - Host networking (default): `LOCAL_WS_URL=ws://127.0.0.1:8765`
  - Bridge networking: `LOCAL_WS_URL=ws://local_ai_server:8765`

### Slow LLM Responses

- **Add a GPU** — this is the single biggest improvement (10-30x faster)
- Reduce `LOCAL_LLM_MAX_TOKENS` (24-32 for CPU)
- Use a smaller model (TinyLlama 1.1B for CPU)
- Set `LOCAL_LLM_CONTEXT=512` on CPU
- See [Topology 2](#topology-2-gpu-same-machine) for GPU setup

### Only Greeting Heard, Then Silence

First verify the configured transport and playback combination against the current [Transport Compatibility](Transport-Mode-Compatibility.md) matrix. ExternalMedia RTP + file playback is the conservative local-only baseline:

```yaml
# In config/ai-agent.yaml
audio_transport: externalmedia    # conservative local-only baseline
downstream_mode: file
```

See [Transport Compatibility](Transport-Mode-Compatibility.md) for the full matrix.

### Call Drops After Greeting

1. Local AI server running: `docker ps | grep local`
2. WebSocket accessible from `ai_engine`:
   ```bash
   docker exec -i ai_engine python -c "
   import asyncio, json, websockets
   async def main():
       ws = await websockets.connect('ws://127.0.0.1:8765')
       await ws.send(json.dumps({'type':'status'}))
       print(await ws.recv())
       await ws.close()
   asyncio.run(main())
   "
   ```
3. Models loaded: `docker logs local_ai_server | tail -50`

### Split-Server: Cannot Connect

- Verify `LOCAL_WS_HOST=0.0.0.0` on GPU machine
- Verify `LOCAL_WS_AUTH_TOKEN` matches on both machines
- Test connectivity: `curl -v telnet://<gpu-ip>:8765` (should connect)
- Check firewall: port 8765/tcp must be open

---

## Hardware Recommendations

| Topology | CPU | RAM | GPU | Disk |
|----------|-----|-----|-----|------|
| CPU-Only | 4+ cores (2020+) | 8-16GB | None | 5GB |
| GPU (same box) | 4+ cores | 8-16GB | RTX 3060+ (12GB VRAM) | 10GB |
| Split-Server (PBX) | 2+ cores | 4GB | None | 2GB |
| Split-Server (GPU) | 4+ cores | 8-16GB | RTX 3060+ (12GB VRAM) | 10GB |
| Large MoE LLM (llama.cpp, [above](#optional-large-moe-models-on-a-small-gpu)) | 8+ cores | 32GB+ | 8GB+ VRAM | 25GB |

For detailed capacity planning, see [Hardware Requirements](HARDWARE_REQUIREMENTS.md).

---

## Related Documentation

- [Hardware Requirements](HARDWARE_REQUIREMENTS.md) — detailed specs and cloud sizing
- [Local Profiles](LOCAL_PROFILES.md) — build profiles (local-core vs local-full)
- [Transport Compatibility](Transport-Mode-Compatibility.md) — validated transport + playback combos
- [Ollama Setup](OLLAMA_SETUP.md) — use Ollama as LLM instead of llama.cpp
- [Configuration Reference](Configuration-Reference.md) — all settings explained
- [Community Test Matrix](COMMUNITY_TEST_MATRIX.md) — validated hardware/model combos
- [Troubleshooting Guide](TROUBLESHOOTING_GUIDE.md) — common issues and solutions
