from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
import re
import time
import threading
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from websockets.exceptions import ConnectionClosed
import websockets.client as ws_client

from constants import DEBUG_AUDIO_FLOW, PCM16_TARGET_RATE, SENSE_VOICE_LANGUAGES

# Rich-transcription markers such as <|en|><|NEUTRAL|><|Speech|><|withitn|>.
_SENSE_VOICE_TAG_RE = re.compile(r"<\|[^|<>]*\|>")


def normalize_sense_voice_language(value: Optional[str]) -> str:
    """Return a supported SenseVoice language hint, falling back to ``auto``."""
    lang = str(value or "").strip().lower()
    return lang if lang in SENSE_VOICE_LANGUAGES else "auto"


def strip_sense_voice_tags(text: str) -> str:
    """Remove SenseVoice language/emotion/event markers from a transcript."""
    if not text:
        return ""
    return " ".join(_SENSE_VOICE_TAG_RE.sub(" ", text).split())


# Metadata keys sherpa-onnx 1.13.4 reads (and exits the process on if missing)
# when constructing a SenseVoice OfflineRecognizer.
SENSE_VOICE_REQUIRED_METADATA = (
    "vocab_size",
    "lfr_window_size",
    "lfr_window_shift",
    "normalize_samples",
    "with_itn",
    "without_itn",
    "lang_auto",
    "lang_zh",
    "lang_en",
    "lang_ja",
    "lang_ko",
    "lang_yue",
    "neg_mean",
    "inv_stddev",
)

_ONNX_METADATA_PROPS_FIELD = 14  # ModelProto.metadata_props


def _read_varint(fh: Any) -> Optional[int]:
    result = 0
    shift = 0
    while True:
        byte = fh.read(1)
        if not byte:
            return None
        value = byte[0]
        result |= (value & 0x7F) << shift
        if not value & 0x80:
            return result
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _parse_string_entry(raw: bytes) -> Tuple[str, str]:
    """Decode an ONNX StringStringEntryProto (key=1, value=2)."""
    key, value = "", ""
    fh = io.BytesIO(raw)
    while True:
        tag = _read_varint(fh)
        if tag is None:
            break
        field, wire = tag >> 3, tag & 7
        if wire != 2:
            raise ValueError("unexpected wire type in metadata entry")
        length = _read_varint(fh)
        data = fh.read(length or 0)
        if field == 1:
            key = data.decode("utf-8", "replace")
        elif field == 2:
            value = data.decode("utf-8", "replace")
    return key, value


def read_onnx_metadata(path: str) -> Dict[str, str]:
    """Read ``metadata_props`` from an ONNX file without loading the graph.

    Walks the top-level protobuf fields and seeks past everything except
    metadata entries, so a large model costs only a few small reads. Raises
    ``ValueError`` if the file is not a parseable ONNX ModelProto.
    """
    metadata: Dict[str, str] = {}
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        while fh.tell() < size:
            tag = _read_varint(fh)
            if tag is None:
                break
            field, wire = tag >> 3, tag & 7
            if field == 0:
                raise ValueError("invalid field number")
            if wire == 0:
                if _read_varint(fh) is None:
                    raise ValueError("truncated varint")
            elif wire == 1:
                fh.seek(8, os.SEEK_CUR)
            elif wire == 5:
                fh.seek(4, os.SEEK_CUR)
            elif wire == 2:
                length = _read_varint(fh)
                if length is None or fh.tell() + length > size:
                    raise ValueError("truncated length-delimited field")
                if field == _ONNX_METADATA_PROPS_FIELD:
                    key, value = _parse_string_entry(fh.read(length))
                    if key:
                        metadata[key] = value
                else:
                    fh.seek(length, os.SEEK_CUR)
            else:
                raise ValueError(f"unsupported wire type {wire}")
    return metadata


def missing_sense_voice_metadata(path: str) -> Optional[List[str]]:
    """Return missing/invalid metadata keys; None if the ONNX file is unreadable.

    sherpa-onnx 1.13.4 native metadata readers exit on empty/negative integers
    or unparsable comma-separated float vectors. Reject them before construction.
    """
    try:
        metadata = read_onnx_metadata(path)
    except (OSError, ValueError):
        return None
    invalid = []
    vector_lengths = {}
    for key in SENSE_VOICE_REQUIRED_METADATA:
        value = metadata.get(key, "").strip()
        if key in {"neg_mean", "inv_stddev"}:
            try:
                parts = [part.strip() for part in value.split(",") if part]
                # Match C++ decimal parsing, not Python-only forms such as 1_000.
                decimal = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
                valid = bool(parts) and all(re.fullmatch(decimal, part) for part in parts)
                if valid:
                    values = [float(part) for part in parts]
                    valid = all(math.isfinite(part) and abs(part) <= float(np.finfo(np.float32).max) for part in values)
                    vector_lengths[key] = len(values)
            except ValueError:
                valid = False
        else:
            valid = bool(re.fullmatch(r"\+?[0-9]+", value)) and int(value) <= 2**31 - 1
            if valid and key in {"vocab_size", "lfr_window_size", "lfr_window_shift"}:
                valid = int(value) > 0
        if not valid:
            invalid.append(key)
    if "lfr_window_size" not in invalid:
        # from_sense_voice uses 80 mel bins; CMVN maps both vectors to this width.
        expected_dim = 80 * int(metadata["lfr_window_size"].strip())
        for key in ("neg_mean", "inv_stddev"):
            if key not in invalid and vector_lengths.get(key) != expected_dim:
                invalid.append(key)
    # The optional native blank_id reader can also terminate on a negative value.
    blank = metadata.get("blank_id", "").strip()
    if blank and (not re.fullmatch(r"\+?[0-9]+", blank) or int(blank) > 2**31 - 1):
        invalid.append("blank_id")
    return invalid


class KrokoSTTBackend:
    """
    Kroko ASR streaming STT backend via WebSocket.
    """

    def __init__(
        self,
        url: str,
        api_key: Optional[str] = None,
        language: str = "en-US",
        endpoints: bool = True,
    ):
        self.base_url = url
        self.api_key = api_key
        self.language = language
        self.endpoints = endpoints
        self._subprocess: Optional[asyncio.subprocess.Process] = None

    def build_connection_url(self) -> str:
        if "app.kroko.ai" in self.base_url:
            params = (
                f"?languageCode={self.language}"
                f"&endpoints={'true' if self.endpoints else 'false'}"
            )
            if self.api_key:
                params += f"&apiKey={self.api_key}"
            return f"{self.base_url}{params}"
        return self.base_url

    async def connect(self) -> Any:
        url = self.build_connection_url()
        from urllib.parse import urlsplit
        try:
            remote = urlsplit(self.base_url)
            authority = f"{remote.scheme}://{remote.hostname}" if remote.hostname else "configured endpoint"
        except ValueError:
            authority = "configured endpoint"
        logging.info("🎤 KROKO - Connecting to %s", authority)

        ws = await ws_client.connect(url)

        if "app.kroko.ai" in self.base_url:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=5.0)
                data = json.loads(msg)
                if data.get("type") == "connected":
                    logging.info(
                        "✅ KROKO - Connected to hosted API, session=%s", data.get("id")
                    )
            except asyncio.TimeoutError:
                logging.warning("⚠️ KROKO - No connected message received, continuing")
        else:
            logging.info("✅ KROKO - Connected to on-premise server")

        return ws

    @staticmethod
    def pcm16_to_float32(pcm16_audio: bytes) -> bytes:
        samples = np.frombuffer(pcm16_audio, dtype=np.int16)
        float_samples = samples.astype(np.float32) / 32768.0
        return float_samples.tobytes()

    async def send_audio(self, ws: Any, pcm16_audio: bytes) -> None:
        if ws is None:
            logging.warning("🎤 KROKO - Cannot send audio, no WebSocket connection")
            return

        float32_audio = self.pcm16_to_float32(pcm16_audio)
        await ws.send(float32_audio)

        if DEBUG_AUDIO_FLOW:
            logging.debug(
                "🎤 KROKO - Sent %d bytes PCM16 → %d bytes float32",
                len(pcm16_audio),
                len(float32_audio),
            )

    async def receive_transcript(
        self, ws: Any, timeout: float = 0.1
    ) -> Optional[Dict[str, Any]]:
        if ws is None:
            return None

        try:
            msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
            data = json.loads(msg)
            if DEBUG_AUDIO_FLOW:
                logging.debug("🎤 KROKO - Received: %s", data)
            return data
        except asyncio.TimeoutError:
            return None
        except json.JSONDecodeError as exc:
            logging.warning("⚠️ KROKO - Invalid JSON response: %s", exc)
            return None
        except ConnectionClosed:
            logging.warning("⚠️ KROKO - Connection closed")
            return None
        except Exception as exc:
            logging.error("❌ KROKO - Receive error: %s", exc)
            return None

    async def close(self, ws: Any) -> None:
        if ws:
            try:
                await ws.close()
                logging.info("🎤 KROKO - Connection closed")
            except Exception:
                logging.debug("KROKO - Close error (ignored)")

    async def start_subprocess(self, model_path: str, port: int = 6006) -> bool:
        kroko_binary = "/usr/local/bin/kroko-server"

        if not os.path.exists(kroko_binary):
            logging.warning(
                "⚠️ KROKO - Binary not found at %s, using external server", kroko_binary
            )
            return False

        if not os.path.exists(model_path):
            logging.error("❌ KROKO - Model not found at %s", model_path)
            return False

        try:
            logging.info("🚀 KROKO - Starting embedded server on port %d", port)

            self._subprocess = await asyncio.create_subprocess_exec(
                kroko_binary,
                f"--model={model_path}",
                f"--port={port}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            await asyncio.sleep(2.0)

            if self._subprocess.returncode is not None:
                stderr = await self._subprocess.stderr.read()
                logging.error("❌ KROKO - Subprocess failed: %s", stderr.decode())
                return False

            logging.info(
                "✅ KROKO - Embedded server started (PID=%d)", self._subprocess.pid
            )
            return True

        except Exception as exc:
            logging.error("❌ KROKO - Failed to start subprocess: %s", exc)
            return False

    async def stop_subprocess(self) -> None:
        if self._subprocess:
            try:
                self._subprocess.terminate()
                await asyncio.wait_for(self._subprocess.wait(), timeout=5.0)
                logging.info("🛑 KROKO - Subprocess stopped")
            except asyncio.TimeoutError:
                self._subprocess.kill()
                logging.warning("⚠️ KROKO - Subprocess killed (timeout)")
            except Exception as exc:
                logging.error("❌ KROKO - Error stopping subprocess: %s", exc)
            finally:
                self._subprocess = None


class SherpaONNXSTTBackend:
    """Local streaming STT backend using sherpa-onnx."""

    def __init__(self, model_path: str, sample_rate: int = PCM16_TARGET_RATE):
        self.model_path = model_path
        self.sample_rate = sample_rate
        self.recognizer = None
        self._initialized = False

    def initialize(self) -> bool:
        try:
            import sherpa_onnx

            if not os.path.exists(self.model_path):
                logging.error("❌ SHERPA - Model not found at %s", self.model_path)
                return False

            tokens_file = self._find_tokens_file()
            encoder_file = self._find_encoder_file()
            decoder_file = self._find_decoder_file()
            joiner_file = self._find_joiner_file()

            if not all([tokens_file, encoder_file, decoder_file, joiner_file]):
                missing = []
                if not tokens_file:
                    missing.append("tokens.txt")
                if not encoder_file:
                    missing.append("encoder*.onnx")
                if not decoder_file:
                    missing.append("decoder*.onnx")
                if not joiner_file:
                    missing.append("joiner*.onnx")
                logging.error("❌ SHERPA - Missing model files: %s", ", ".join(missing))
                return False

            logging.info("📁 SHERPA - Model files found:")
            logging.info("   tokens: %s", tokens_file)
            logging.info("   encoder: %s", encoder_file)
            logging.info("   decoder: %s", decoder_file)
            logging.info("   joiner: %s", joiner_file)

            self.recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                tokens=tokens_file,
                encoder=encoder_file,
                decoder=decoder_file,
                joiner=joiner_file,
                num_threads=2,
                sample_rate=self.sample_rate,
                enable_endpoint_detection=True,
                decoding_method="greedy_search",
            )
            self._initialized = True
            logging.info(
                "✅ SHERPA - Recognizer initialized with model %s", self.model_path
            )
            return True
        except ImportError:
            logging.error("❌ SHERPA - sherpa-onnx not installed")
            return False
        except Exception as exc:
            logging.error("❌ SHERPA - Failed to initialize: %s", exc)
            return False

    def _find_file_by_pattern(self, directory: str, prefix: str, suffix: str = ".onnx") -> str:
        if not os.path.isdir(directory):
            return ""
        for filename in os.listdir(directory):
            if filename.startswith(prefix) and filename.endswith(suffix):
                return os.path.join(directory, filename)
        return ""

    def _find_tokens_file(self) -> str:
        if os.path.isdir(self.model_path):
            tokens_path = os.path.join(self.model_path, "tokens.txt")
            if os.path.exists(tokens_path):
                return tokens_path
        model_dir = os.path.dirname(self.model_path)
        tokens_path = os.path.join(model_dir, "tokens.txt")
        if os.path.exists(tokens_path):
            return tokens_path
        return ""

    def _find_encoder_file(self) -> str:
        search_dir = (
            self.model_path if os.path.isdir(self.model_path) else os.path.dirname(self.model_path)
        )
        exact = os.path.join(search_dir, "encoder.onnx")
        if os.path.exists(exact):
            return exact
        int8 = self._find_file_by_pattern(search_dir, "encoder", ".int8.onnx")
        if int8:
            return int8
        return self._find_file_by_pattern(search_dir, "encoder", ".onnx")

    def _find_decoder_file(self) -> str:
        search_dir = (
            self.model_path if os.path.isdir(self.model_path) else os.path.dirname(self.model_path)
        )
        exact = os.path.join(search_dir, "decoder.onnx")
        if os.path.exists(exact):
            return exact
        int8 = self._find_file_by_pattern(search_dir, "decoder", ".int8.onnx")
        if int8:
            return int8
        return self._find_file_by_pattern(search_dir, "decoder", ".onnx")

    def _find_joiner_file(self) -> str:
        search_dir = (
            self.model_path if os.path.isdir(self.model_path) else os.path.dirname(self.model_path)
        )
        exact = os.path.join(search_dir, "joiner.onnx")
        if os.path.exists(exact):
            return exact
        int8 = self._find_file_by_pattern(search_dir, "joiner", ".int8.onnx")
        if int8:
            return int8
        return self._find_file_by_pattern(search_dir, "joiner", ".onnx")

    def create_stream(self) -> Any:
        if not self._initialized or not self.recognizer:
            return None
        return self.recognizer.create_stream()

    def process_audio(self, stream: Any, pcm16_audio: bytes) -> Optional[Dict[str, Any]]:
        if stream is None or not self._initialized:
            return None

        try:
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0
            stream.accept_waveform(self.sample_rate, float_samples)
            if self.recognizer.is_ready(stream):
                self.recognizer.decode_stream(stream)

            result = self.recognizer.get_result(stream)
            if isinstance(result, str):
                text = result.strip()
            elif hasattr(result, "text"):
                text = result.text.strip() if result.text else ""
            else:
                text = str(result).strip() if result else ""

            if not text:
                return None

            is_final = self.recognizer.is_endpoint(stream)
            if is_final:
                self.recognizer.reset(stream)
                return {"type": "final", "text": text}
            return {"type": "partial", "text": text}
        except Exception as exc:
            logging.error("❌ SHERPA - Process error: %s", exc)
            return None

    def close_stream(self, stream: Any) -> None:
        pass

    def shutdown(self) -> None:
        self.recognizer = None
        self._initialized = False
        logging.info("🛑 SHERPA - Recognizer shutdown")


class SherpaOfflineSTTBackend:
    """
    Offline (non-streaming) STT backend using sherpa-onnx OfflineRecognizer + Silero VAD.

    Used for models that only support offline/batch inference (e.g., GigaAM for Russian).
    Silero VAD detects speech segments, and each complete segment is transcribed via
    OfflineRecognizer.from_transducer() or, for SenseVoice model directories,
    OfflineRecognizer.from_sense_voice().

    The OfflineRecognizer is shared across sessions (thread-safe for decode_stream).
    VAD instances are per-session to prevent cross-session contamination — create one
    via ``create_session_vad()`` and pass it into ``process_audio()`` / ``finalize()``.

    Requires:
      - Transducer model files (tokens.txt, encoder*.onnx, decoder*.onnx, joiner*.onnx), or
        SenseVoice model files (tokens.txt, model*.onnx) — detected automatically
      - Silero VAD model (silero_vad.onnx)
    """

    def __init__(
        self,
        model_path: str,
        vad_model_path: str,
        sample_rate: int = PCM16_TARGET_RATE,
        preroll_ms: int = 0,
        vad_threshold: float = 0.5,
        vad_min_silence_ms: int = 500,
        vad_min_speech_ms: int = 250,
        sense_voice_language: str = "auto",
        sense_voice_use_itn: bool = True,
    ):
        self.model_path = model_path
        self.vad_model_path = vad_model_path
        self.sense_voice_language = normalize_sense_voice_language(sense_voice_language)
        self.sense_voice_use_itn = bool(sense_voice_use_itn)
        # "transducer" or "sense_voice"; set by initialize() from the model directory layout.
        self.model_family = "transducer"
        self.sample_rate = sample_rate
        self.preroll_ms = max(0, int(preroll_ms))
        self._preroll_samples = int(self.sample_rate * (self.preroll_ms / 1000.0))
        self.vad_threshold = max(0.0, min(1.0, float(vad_threshold)))
        self.vad_min_silence_ms = max(0, int(vad_min_silence_ms))
        self.vad_min_speech_ms = max(0, int(vad_min_speech_ms))
        self.recognizer = None
        self._vad_config = None  # Stored for per-session VAD creation
        self._initialized = False
        self._min_audio_length = int(sample_rate * 0.25)
        self._debug_segments = str(os.getenv("SHERPA_OFFLINE_DEBUG_SEGMENTS", "")).strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        self._vad_chunk_count = 0

    def initialize(self) -> bool:
        try:
            import sherpa_onnx

            if not os.path.exists(self.model_path):
                logging.error("❌ SHERPA-OFFLINE - Model not found at %s", self.model_path)
                return False

            if not self.vad_model_path or not os.path.exists(self.vad_model_path):
                logging.error(
                    "❌ SHERPA-OFFLINE - Silero VAD model not found at %s. "
                    "Download from: https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
                    self.vad_model_path,
                )
                return False

            sense_voice_file = self._find_sense_voice_model()
            if sense_voice_file:
                self.recognizer = self._create_sense_voice_recognizer(sherpa_onnx, sense_voice_file)
            else:
                self.recognizer = self._create_transducer_recognizer(sherpa_onnx)
            if self.recognizer is None:
                return False

            # Store VAD config for per-session creation (no shared VAD instance).
            self._vad_config = sherpa_onnx.VadModelConfig()
            self._vad_config.silero_vad.model = self.vad_model_path
            self._vad_config.silero_vad.threshold = self.vad_threshold
            self._vad_config.silero_vad.min_silence_duration = self.vad_min_silence_ms / 1000.0
            self._vad_config.silero_vad.min_speech_duration = self.vad_min_speech_ms / 1000.0
            self._vad_config.silero_vad.max_speech_duration = 20.0
            self._vad_config.sample_rate = self.sample_rate

            # Validate VAD config by creating (and discarding) a test instance.
            _test_vad = sherpa_onnx.VoiceActivityDetector(self._vad_config, buffer_size_in_seconds=30)
            del _test_vad

            self._initialized = True
            logging.info(
                "✅ SHERPA-OFFLINE - OfflineRecognizer (%s) + Silero VAD initialized with model %s "
                "(preroll_ms=%d threshold=%.2f min_silence_ms=%d min_speech_ms=%d)",
                self.model_family,
                self.model_path,
                self.preroll_ms,
                self.vad_threshold,
                self.vad_min_silence_ms,
                self.vad_min_speech_ms,
            )
            return True
        except ImportError:
            logging.error("❌ SHERPA-OFFLINE - sherpa-onnx not installed")
            return False
        except Exception as exc:
            logging.error("❌ SHERPA-OFFLINE - Failed to initialize: %s", exc)
            return False

    def _find_sense_voice_model(self) -> str:
        """Return the SenseVoice ONNX file if the model dir uses the SenseVoice layout.

        SenseVoice exports ship a single ``model.onnx`` / ``model.int8.onnx`` plus
        ``tokens.txt``; transducer exports ship ``encoder*/decoder*/joiner*``.
        """
        model_file = self._find_onnx("model")
        if self._find_onnx("encoder"):
            if model_file:
                logging.warning(
                    "⚠️ SHERPA-OFFLINE - %s has both encoder*.onnx and %s; loading it as a transducer "
                    "and ignoring %s. Remove one of them if this is not intended.",
                    self.model_path,
                    os.path.basename(model_file),
                    os.path.basename(model_file),
                )
            return ""
        return model_file

    def _create_sense_voice_recognizer(self, sherpa_onnx: Any, model_file: str) -> Optional[Any]:
        tokens_file = self._find_file("tokens.txt", ".txt")
        if not tokens_file:
            logging.error("❌ SHERPA-OFFLINE - Missing model files: tokens.txt (SenseVoice)")
            return None

        # sherpa-onnx terminates the process on missing SenseVoice metadata, so
        # check it here and fail initialize() with a diagnostic instead.
        missing = missing_sense_voice_metadata(model_file)
        if missing is None:
            logging.error(
                "❌ SHERPA-OFFLINE - %s is not a readable ONNX model; expected a SenseVoice export "
                "or a transducer (encoder/decoder/joiner) directory.",
                model_file,
            )
            return None
        if missing:
            logging.error(
                "❌ SHERPA-OFFLINE - %s is not a SenseVoice export (missing/invalid metadata: %s). "
                "Offline mode supports SenseVoice (model.onnx + tokens.txt) and non-streaming "
                "transducers (encoder/decoder/joiner + tokens.txt).",
                model_file,
                ", ".join(missing),
            )
            return None

        logging.info("📁 SHERPA-OFFLINE - SenseVoice model files found:")
        logging.info("   tokens: %s", tokens_file)
        logging.info("   model: %s", model_file)
        logging.info("   vad: %s", self.vad_model_path)
        logging.info("   language: %s use_itn: %s", self.sense_voice_language, self.sense_voice_use_itn)

        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=model_file,
            tokens=tokens_file,
            num_threads=2,
            sample_rate=self.sample_rate,
            language=self.sense_voice_language,
            use_itn=self.sense_voice_use_itn,
            decoding_method="greedy_search",
        )
        self.model_family = "sense_voice"
        return recognizer

    def _create_transducer_recognizer(self, sherpa_onnx: Any) -> Optional[Any]:
        tokens_file = self._find_file("tokens.txt", ".txt")
        encoder_file = self._find_onnx("encoder")
        decoder_file = self._find_onnx("decoder")
        joiner_file = self._find_onnx("joiner")

        if not all([tokens_file, encoder_file, decoder_file, joiner_file]):
            missing = []
            if not tokens_file:
                missing.append("tokens.txt")
            if not encoder_file:
                missing.append("encoder*.onnx")
            if not decoder_file:
                missing.append("decoder*.onnx")
            if not joiner_file:
                missing.append("joiner*.onnx")
            logging.error("❌ SHERPA-OFFLINE - Missing model files: %s", ", ".join(missing))
            return None

        # Offline mode only supports non-streaming transducer models. Streaming
        # zipformer models belong in SherpaONNXSTTBackend.
        encoder_name = os.path.basename(encoder_file).lower()
        model_name = os.path.basename(os.path.normpath(self.model_path)).lower()
        is_streaming = "chunk" in encoder_name or "streaming" in model_name

        logging.info("📁 SHERPA-OFFLINE - Model files found:")
        logging.info("   tokens: %s", tokens_file)
        logging.info("   encoder: %s", encoder_file)
        logging.info("   decoder: %s", decoder_file)
        logging.info("   joiner: %s", joiner_file)
        logging.info("   vad: %s", self.vad_model_path)
        logging.info("   model type: %s", "streaming" if is_streaming else "offline")

        if is_streaming:
            logging.error(
                "❌ SHERPA-OFFLINE - Offline mode requires a non-streaming Sherpa transducer model. "
                "Got streaming model at %s. Use SHERPA_MODEL_TYPE=online for streaming models "
                "or switch SHERPA_MODEL_PATH to an offline model such as sherpa-onnx-zipformer-en-2023-06-26.",
                self.model_path,
            )
            return None

        recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            tokens=tokens_file,
            encoder=encoder_file,
            decoder=decoder_file,
            joiner=joiner_file,
            num_threads=2,
            sample_rate=self.sample_rate,
            decoding_method="greedy_search",
        )
        self.model_family = "transducer"
        return recognizer

    # ------------------------------------------------------------------
    # Per-session VAD lifecycle
    # ------------------------------------------------------------------

    def create_session_vad(self) -> Optional[Any]:
        """Create a per-session Silero VAD instance. Returns None on failure."""
        if not self._initialized or self._vad_config is None:
            return None
        try:
            import sherpa_onnx
            return sherpa_onnx.VoiceActivityDetector(self._vad_config, buffer_size_in_seconds=30)
        except Exception as exc:
            logging.error("❌ SHERPA-OFFLINE - Failed to create session VAD: %s", exc)
            return None

    # ------------------------------------------------------------------
    # File helpers
    # ------------------------------------------------------------------

    def _find_file(self, name: str, suffix: str) -> str:
        search_dir = self.model_path if os.path.isdir(self.model_path) else os.path.dirname(self.model_path)
        path = os.path.join(search_dir, name)
        if os.path.exists(path):
            return path
        return ""

    def _find_onnx(self, prefix: str) -> str:
        search_dir = self.model_path if os.path.isdir(self.model_path) else os.path.dirname(self.model_path)
        if not os.path.isdir(search_dir):
            return ""
        exact = os.path.join(search_dir, f"{prefix}.onnx")
        if os.path.exists(exact):
            return exact
        for filename in os.listdir(search_dir):
            if filename.startswith(prefix) and filename.endswith(".int8.onnx"):
                return os.path.join(search_dir, filename)
        for filename in os.listdir(search_dir):
            if filename.startswith(prefix) and filename.endswith(".onnx"):
                return os.path.join(search_dir, filename)
        return ""

    # ------------------------------------------------------------------
    # Audio processing (all methods require a per-session VAD)
    # ------------------------------------------------------------------

    def _transcribe_segment(self, speech_samples: np.ndarray) -> str:
        """Transcribe a single speech segment using a non-streaming recognizer."""
        stream = self.recognizer.create_stream()
        stream.accept_waveform(self.sample_rate, speech_samples)
        self.recognizer.decode_stream(stream)
        result = stream.result
        text = result.text.strip() if hasattr(result, "text") else str(result).strip()
        if self.model_family == "sense_voice":
            logging.debug(
                "🔍 SHERPA-OFFLINE SenseVoice tags - lang=%s emotion=%s event=%s",
                getattr(result, "lang", ""),
                getattr(result, "emotion", ""),
                getattr(result, "event", ""),
            )
            text = strip_sense_voice_tags(text)
        return text

    def _transcribe_timed(self, speech_samples: np.ndarray, call_id: Optional[str] = None) -> str:
        """Transcribe a segment and log call correlation and decode timing."""
        started = time.perf_counter()
        text = self._transcribe_segment(speech_samples)
        decode_ms = (time.perf_counter() - started) * 1000.0
        audio_ms = len(speech_samples) / self.sample_rate * 1000.0
        logging.info(
            "⏱️ SHERPA-OFFLINE decode - call_id=%s family=%s audio_ms=%d decode_ms=%.1f rtf=%.3f chars=%d",
            call_id,
            self.model_family,
            int(audio_ms),
            decode_ms,
            decode_ms / audio_ms if audio_ms > 0 else 0.0,
            len(text or ""),
        )
        return text

    def _copy_segment_samples(self, speech_segment: Any) -> np.ndarray:
        """Materialize VAD output into Python-owned float32 memory before pop/decode."""
        samples = list(speech_segment.samples)
        return np.asarray(samples, dtype=np.float32).copy()

    def _segment_stats(self, speech_samples: np.ndarray) -> Dict[str, Any]:
        if len(speech_samples) == 0:
            return {
                "samples": 0,
                "duration_ms": 0,
                "rms": 0.0,
                "min": 0.0,
                "max": 0.0,
                "max_abs": 0.0,
                "first5": [],
            }

        speech64 = speech_samples.astype(np.float64, copy=False)
        return {
            "samples": len(speech_samples),
            "duration_ms": int(len(speech_samples) / self.sample_rate * 1000),
            "rms": float(np.sqrt(np.mean(speech64 ** 2))),
            "min": float(np.min(speech_samples)),
            "max": float(np.max(speech_samples)),
            "max_abs": float(np.max(np.abs(speech_samples))),
            "first5": speech_samples[:5].tolist() if len(speech_samples) >= 5 else speech_samples.tolist(),
        }

    def _pcm16_to_float32(self, pcm16_audio: bytes) -> np.ndarray:
        if not pcm16_audio:
            return np.array([], dtype=np.float32)
        samples = np.frombuffer(pcm16_audio, dtype=np.int16)
        return samples.astype(np.float32) / 32768.0

    def _merge_preroll(
        self,
        speech_samples: np.ndarray,
        preroll_pcm16: Optional[bytes],
    ) -> np.ndarray:
        if self._preroll_samples <= 0 or not preroll_pcm16:
            return speech_samples

        preroll_samples = self._pcm16_to_float32(preroll_pcm16)
        if len(preroll_samples) == 0:
            return speech_samples

        # Keep only the requested preroll window and remove any exact overlap with
        # the segment prefix so we don't duplicate audio when the VAD already kept
        # part of the utterance.
        preroll_samples = preroll_samples[-self._preroll_samples:]
        max_overlap = min(len(preroll_samples), len(speech_samples))
        overlap = 0
        for candidate in range(max_overlap, 0, -1):
            if np.allclose(preroll_samples[-candidate:], speech_samples[:candidate], atol=1e-4):
                overlap = candidate
                break

        if overlap:
            preroll_samples = preroll_samples[:-overlap]

        if len(preroll_samples) == 0:
            return speech_samples

        return np.concatenate([preroll_samples, speech_samples]).astype(np.float32, copy=False)

    def _validate_segment_samples(self, speech_samples: np.ndarray) -> Optional[str]:
        if len(speech_samples) == 0:
            return "empty"
        if not np.isfinite(speech_samples).all():
            return "non-finite samples"
        max_abs = float(np.max(np.abs(speech_samples)))
        if max_abs > 1.5:
            return f"out-of-range samples (max_abs={max_abs:.6f})"
        return None

    def _log_segment(self, seg_idx: int, stats: Dict[str, Any], validation_error: Optional[str]) -> None:
        level = logging.warning if validation_error else logging.info
        suffix = f" validation={validation_error}" if validation_error else " validation=ok"
        if self._debug_segments:
            level(
                "🔍 SHERPA-OFFLINE VAD segment[%d] - samples=%d duration_ms=%d rms=%.6f "
                "min=%.6f max=%.6f max_abs=%.6f first5=%s min_required=%d%s",
                seg_idx,
                stats["samples"],
                stats["duration_ms"],
                stats["rms"],
                stats["min"],
                stats["max"],
                stats["max_abs"],
                stats["first5"],
                self._min_audio_length,
                suffix,
            )
            return

        level(
            "🔍 SHERPA-OFFLINE VAD segment[%d] - samples=%d duration_ms=%d rms=%.6f "
            "min=%.6f max=%.6f max_abs=%.6f min_required=%d%s",
            seg_idx,
            stats["samples"],
            stats["duration_ms"],
            stats["rms"],
            stats["min"],
            stats["max"],
            stats["max_abs"],
            self._min_audio_length,
            suffix,
        )

    def process_audio(
        self,
        vad: Any,
        pcm16_audio: bytes,
        preroll_pcm16: Optional[bytes] = None,
        call_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Feed audio through a per-session VAD; transcribe complete speech segments."""
        if not self._initialized or self.recognizer is None or vad is None:
            return None

        try:
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0

            rms = float(np.sqrt(np.mean(float_samples ** 2)))
            self._vad_chunk_count += 1
            if rms > 0.002 or self._vad_chunk_count % 100 == 1:
                logging.debug(
                    "🔍 SHERPA-OFFLINE VAD - chunk=%d samples=%d rms=%.6f speech=%s",
                    self._vad_chunk_count, len(float_samples), rms, rms > 0.002,
                )

            vad.accept_waveform(float_samples)

            has_segments = not vad.empty()
            if has_segments:
                logging.info(
                    "🔍 SHERPA-OFFLINE VAD - Speech segment(s) detected at chunk=%d",
                    self._vad_chunk_count,
                )

            # Process ALL queued speech segments (not just the first).
            texts = []
            seg_idx = 0
            while not vad.empty():
                speech_segment = vad.front
                speech_samples = self._copy_segment_samples(speech_segment)
                vad.pop()
                speech_samples = self._merge_preroll(speech_samples, preroll_pcm16)
                validation_error = self._validate_segment_samples(speech_samples)
                stats = self._segment_stats(speech_samples)
                self._log_segment(seg_idx, stats, validation_error)
                seg_idx += 1

                if validation_error:
                    logging.warning(
                        "⚠️ SHERPA-OFFLINE - Segment[%d] rejected before decode: %s",
                        seg_idx - 1,
                        validation_error,
                    )
                    continue

                if len(speech_samples) < self._min_audio_length:
                    logging.info(
                        "🔍 SHERPA-OFFLINE VAD segment skipped (too short): %d < %d samples",
                        len(speech_samples), self._min_audio_length,
                    )
                    continue

                text = self._transcribe_timed(speech_samples, call_id=call_id)
                logging.info(
                    "🔍 SHERPA-OFFLINE transcribe seg[%d] result: '%s' (empty=%s)",
                    seg_idx - 1, text or "", text is None or text == "",
                )
                if text:
                    texts.append(text)

            if texts:
                return {"type": "final", "text": " ".join(texts)}

            return None

        except Exception as exc:
            logging.error("❌ SHERPA-OFFLINE - Process error: %s", exc)
            return None

    def finalize(self, vad: Any, call_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Flush remaining speech from a per-session VAD and transcribe it."""
        if not self._initialized or self.recognizer is None or vad is None:
            return None

        try:
            vad.flush()

            texts = []
            seg_idx = 0
            while not vad.empty():
                speech_segment = vad.front
                speech_samples = self._copy_segment_samples(speech_segment)
                vad.pop()
                validation_error = self._validate_segment_samples(speech_samples)
                stats = self._segment_stats(speech_samples)
                self._log_segment(seg_idx, stats, validation_error)
                seg_idx += 1
                if validation_error:
                    logging.warning(
                        "⚠️ SHERPA-OFFLINE - Finalize segment[%d] rejected before decode: %s",
                        seg_idx - 1,
                        validation_error,
                    )
                    continue
                if len(speech_samples) < self._min_audio_length:
                    continue

                text = self._transcribe_timed(speech_samples, call_id=call_id)
                if text:
                    texts.append(text)

            if texts:
                return {"type": "final", "text": " ".join(texts)}
            return None

        except Exception as exc:
            logging.error("❌ SHERPA-OFFLINE - Finalize error: %s", exc)
            return None

    def transcribe_pcm16(self, pcm16_audio: bytes) -> Optional[Dict[str, Any]]:
        """Direct transcription without VAD (for pre-segmented audio)."""
        if not self._initialized or self.recognizer is None:
            return None

        try:
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0

            text = self._transcribe_segment(float_samples)
            if text:
                return {"type": "final", "text": text}
            return None

        except Exception as exc:
            logging.error("❌ SHERPA-OFFLINE - Transcribe error: %s", exc)
            return None

    def shutdown(self) -> None:
        self.recognizer = None
        self._vad_config = None
        self._initialized = False
        logging.info("🛑 SHERPA-OFFLINE - Recognizer shutdown")


class ToneSTTBackend:
    """
    Native T-one streaming CTC backend.

    T-one expects:
    - 8 kHz mono audio
    - 300 ms chunks (2400 samples)
    - int32 samples in the int16 range
    - per-session streaming state
    """

    CHUNK_SAMPLES = 2400
    SAMPLE_RATE = 8000

    def __init__(
        self,
        model_path: str,
        decoder_type: str = "beam_search",
        kenlm_path: str = "",
    ):
        self.model_path = model_path
        self.decoder_type = (decoder_type or "beam_search").strip().lower()
        self.kenlm_path = kenlm_path or ""
        self.pipeline = None
        self._initialized = False

    def initialize(self) -> bool:
        try:
            from tone.decoder import BeamSearchCTCDecoder, DecoderType
            from tone.logprob_splitter import StreamingLogprobSplitter
            from tone.onnx_wrapper import StreamingCTCModel
            from tone.pipeline import StreamingCTCPipeline

            model_file = os.path.join(self.model_path, "model.onnx")
            if not os.path.isfile(model_file):
                logging.error("❌ T-ONE - model.onnx not found at %s", model_file)
                return False

            if self.decoder_type not in {"beam_search", "greedy"}:
                logging.error("❌ T-ONE - Unsupported decoder type: %s", self.decoder_type)
                return False

            if self.decoder_type == "beam_search":
                kenlm_path = self.kenlm_path or os.path.join(self.model_path, "kenlm.bin")
                if not os.path.isfile(kenlm_path):
                    logging.error(
                        "❌ T-ONE - beam_search requires kenlm.bin at %s (set TONE_KENLM_PATH if stored elsewhere)",
                        kenlm_path,
                    )
                    return False
                decoder = BeamSearchCTCDecoder.from_local(kenlm_path)
                self.kenlm_path = kenlm_path
            else:
                decoder = None

            model = StreamingCTCModel.from_local(model_file)
            splitter = StreamingLogprobSplitter()
            if decoder is None:
                from tone.decoder import GreedyCTCDecoder

                decoder = GreedyCTCDecoder()

            self.pipeline = StreamingCTCPipeline(model, splitter, decoder)
            self._initialized = True
            logging.info(
                "✅ T-ONE - Initialized (model=%s decoder=%s kenlm=%s)",
                self.model_path,
                self.decoder_type,
                self.kenlm_path or "(not used)",
            )
            return True
        except ImportError:
            logging.error("❌ T-ONE - tone package not installed")
            return False
        except Exception as exc:
            logging.error("❌ T-ONE - Failed to initialize: %s", exc)
            return False

    def create_session_state(self) -> Optional[Dict[str, Any]]:
        if not self._initialized or self.pipeline is None:
            return None
        return {"pipeline_state": None, "last_partial": ""}

    def _decode_partial_text(self, state: Optional[Dict[str, Any]]) -> str:
        if not state or self.pipeline is None:
            return ""
        try:
            pipeline_state = state.get("pipeline_state")
            if not pipeline_state:
                return ""
            logprob_state = pipeline_state[1]
            past_logprobs = getattr(logprob_state, "past_logprobs", None)
            if past_logprobs is None or len(past_logprobs) == 0:
                return ""
            text = self.pipeline.decoder.forward(past_logprobs)
            return (text or "").strip()
        except Exception:
            return ""

    def process_audio(self, state: Dict[str, Any], chunk_samples: np.ndarray) -> List[Dict[str, Any]]:
        if not self._initialized or self.pipeline is None:
            return []
        if chunk_samples.shape != (self.CHUNK_SAMPLES,):
            raise ValueError(
                f"T-one expects {self.CHUNK_SAMPLES} samples per chunk, got {chunk_samples.shape}"
            )

        phrases, next_state = self.pipeline.forward(chunk_samples, state.get("pipeline_state"))
        state["pipeline_state"] = next_state

        updates: List[Dict[str, Any]] = []
        for phrase in phrases:
            text = (getattr(phrase, "text", "") or "").strip()
            if not text:
                continue
            updates.append(
                {
                    "text": text,
                    "is_final": True,
                    "is_partial": False,
                    "confidence": None,
                }
            )
            state["last_partial"] = ""

        partial_text = self._decode_partial_text(state)
        last_partial = (state.get("last_partial") or "").strip()
        if partial_text and partial_text != last_partial:
            state["last_partial"] = partial_text
            updates.append(
                {
                    "text": partial_text,
                    "is_final": False,
                    "is_partial": True,
                    "confidence": None,
                }
            )

        return updates

    def finalize(self, state: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not self._initialized or self.pipeline is None or not state:
            return []
        try:
            phrases, next_state = self.pipeline.finalize(state.get("pipeline_state"))
            state["pipeline_state"] = next_state
            state["last_partial"] = ""
            updates: List[Dict[str, Any]] = []
            for phrase in phrases:
                text = (getattr(phrase, "text", "") or "").strip()
                if not text:
                    continue
                updates.append(
                    {
                        "text": text,
                        "is_final": True,
                        "is_partial": False,
                        "confidence": None,
                    }
                )
            return updates
        except Exception as exc:
            logging.error("❌ T-ONE - Finalize failed: %s", exc)
            return []

    def shutdown(self) -> None:
        self.pipeline = None
        self._initialized = False
        logging.info("🛑 T-ONE - Pipeline shutdown")


# Faster-Whisper keeps at most max_length // 2 - 1 (448 // 2 - 1) tokens of initial_prompt or hotwords.
FASTER_WHISPER_PROMPT_TOKEN_LIMIT = 223
# Faster-Whisper retries unclear audio at up to five higher temperatures by default. A caller waits for all of them.
FASTER_WHISPER_LIVE_TEMPERATURES = (0.0, 0.4)


def _hub_proxy_errors() -> tuple[type[Exception], ...]:
    """Match only proxy failures, including older Hub environments during upgrades."""
    errors = []
    try:
        from httpx2 import ProxyError as Hub2ProxyError
    except ImportError:
        pass
    else:
        errors.append(Hub2ProxyError)
    try:
        from httpx import ProxyError as Hub1ProxyError
    except ImportError:
        pass
    else:
        errors.append(Hub1ProxyError)
    return tuple(errors)


class FasterWhisperSTTBackend:
    """
    Faster-Whisper STT backend using CTranslate2-optimized Whisper.
    
    Provides high-accuracy transcription with good performance on both CPU and GPU.
    Uses chunked processing for pseudo-streaming (Whisper is not natively streaming).
    
    Model sizes: tiny, base, small, medium, large-v2, large-v3, distil-large-v3
    Also accepts HuggingFace repo IDs (e.g. deepdml/faster-whisper-large-v3-turbo-ct2).
    """

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "en",
        sample_rate: int = 16000,
        cpu_fallback: Optional[str] = None,
    ):
        """
        Initialize Faster-Whisper backend.

        Args:
            model_size: Model size (tiny, base, small, medium, large-v2, large-v3) or HuggingFace repo ID
            device: Device to use (cpu, cuda, auto)
            compute_type: Computation type (int8, float16, float32)
            language: Language code for transcription
            sample_rate: Audio sample rate (default 16000 Hz)
            cpu_fallback: On CUDA, what to do when the GPU runs out of memory mid-call: "lazy" (default) loads a
                CPU copy on the first out-of-memory error, "preload" loads it at startup, "off" returns no text.
                Defaults to FASTER_WHISPER_CPU_FALLBACK.
        """
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self.sample_rate = sample_rate
        self.model = None
        self._initialized = False
        self._device: Optional[str] = None
        self._cpu_model = None
        self._cpu_fallback_lock = threading.Lock()
        self._live_cpu_slot = asyncio.Lock()
        self._cache_dir = os.path.join("/app", "models", "stt", "faster_whisper_cache")
        fallback = (cpu_fallback or os.getenv("FASTER_WHISPER_CPU_FALLBACK", "") or "lazy").strip().lower()
        if fallback not in ("lazy", "preload", "off"):
            logging.warning("FASTER_WHISPER_CPU_FALLBACK=%r is not lazy, preload or off; using lazy", fallback)
            fallback = "lazy"
        self._cpu_fallback = fallback
        # Audio buffer for chunked processing
        self._audio_buffer = np.array([], dtype=np.float32)
        # Minimum audio length for processing (1.5 seconds)
        self._min_audio_length = int(sample_rate * 1.5)
        # Last transcript to detect changes
        self._last_text = ""
        # Optional vocabulary hints (staff names, product terms) passed to every transcribe() call.
        self._hints = {
            key: value.strip()
            for key, value in (
                ("initial_prompt", os.getenv("FASTER_WHISPER_INITIAL_PROMPT", "")),
                ("hotwords", os.getenv("FASTER_WHISPER_HOTWORDS", "")),
            )
            if value.strip()
        }
        for key, value in self._hints.items():
            # shortcut: estimates 1.5 tokens per word (names split into several) instead of running Whisper's
            # tokenizer; faster-whisper keeps only the last 223 prompt tokens and the first 223 hotword tokens.
            estimated_tokens = len(value.split()) * 3 // 2
            if estimated_tokens > FASTER_WHISPER_PROMPT_TOKEN_LIMIT:
                logging.warning(
                    "FASTER_WHISPER_%s is about %d tokens; Faster-Whisper trims %s beyond %d tokens",
                    key.upper(), estimated_tokens, key, FASTER_WHISPER_PROMPT_TOKEN_LIMIT,
                )

    def initialize(self) -> bool:
        """Initialize the Faster-Whisper model."""
        try:
            from faster_whisper import WhisperModel
            
            logging.info(
                "🎤 FASTER-WHISPER - Loading model=%s device=%s compute=%s",
                self.model_size, self.device, self.compute_type
            )
            
            # Auto-detect device if set to auto
            device = self.device
            if device == "auto":
                try:
                    import torch
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                except ImportError:
                    device = "cpu"
            
            # Store downloaded models under the bind-mounted volume so they
            # persist across container rebuilds (default HuggingFace cache is
            # ephemeral inside the container).
            cache_dir = self._cache_dir
            os.makedirs(cache_dir, exist_ok=True)

            model_options = {
                "device": device,
                "compute_type": self.compute_type,
                "download_root": cache_dir,
            }
            try:
                self.model = WhisperModel(self.model_size, **model_options)
            except _hub_proxy_errors():
                logging.warning(
                    "Faster-Whisper model download proxy failed, retrying with the local cache"
                )
                self.model = WhisperModel(self.model_size, local_files_only=True, **model_options)
            
            self._initialized = True
            self._device = device
            if device == "cuda":
                # Whisper pads every input to 30 s, so one pass at load shows whether the encoder fits next to the
                # other GPU users, instead of on the first call.
                try:
                    list(self.model.transcribe(np.zeros(self.sample_rate, dtype=np.float32), beam_size=1, vad_filter=False, temperature=0)[0])
                    logging.info("🔥 FASTER-WHISPER - CUDA warm-up done")
                except Exception:
                    logging.warning("FASTER-WHISPER - CUDA warm-up failed", exc_info=True)
                if self._cpu_fallback == "preload":
                    try:
                        # Loaded now so a mid-call CUDA out-of-memory falls back without a load delay.
                        self._cpu_model = self._load_cpu_model()
                    except Exception:
                        logging.warning("FASTER-WHISPER - CPU fallback copy not loaded", exc_info=True)
            logging.info("✅ FASTER-WHISPER - Model loaded successfully")
            return True
            
        except ImportError:
            logging.error("❌ FASTER-WHISPER - faster-whisper not installed")
            return False
        except Exception as exc:
            logging.error("❌ FASTER-WHISPER - Failed to initialize: %s", exc)
            return False
    
    def process_audio(self, pcm16_audio: bytes) -> Optional[Dict[str, Any]]:
        """
        Process PCM16 audio and return transcript.
        
        Buffers audio and processes when enough has accumulated.
        Returns partial results during buffering, final on silence detection.
        
        Args:
            pcm16_audio: Audio in PCM16 format, 16kHz mono
            
        Returns:
            Dict with keys: type ("partial"|"final"), text
            None if no result yet
        """
        if not self._initialized or self.model is None:
            return None
        
        try:
            # Convert PCM16 to float32
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0
            
            # Add to buffer
            self._audio_buffer = np.concatenate([self._audio_buffer, float_samples])
            
            # Only process if we have enough audio
            if len(self._audio_buffer) < self._min_audio_length:
                return None
            
            # Transcribe the buffered audio
            # Disable VAD for telephony audio - it often filters out speech
            segments, info = self._transcribe(
                self._audio_buffer,
                language=self.language,
                beam_size=1,  # Faster decoding
                vad_filter=False,  # Disabled - telephony audio often misdetected as silence
                **self._hints,
            )
            
            # Collect all segment texts
            text = " ".join(segment.text.strip() for segment in segments)
            
            if not text:
                return None
            
            # Check if text changed (indicates ongoing speech)
            if text != self._last_text:
                self._last_text = text
                return {"type": "partial", "text": text}
            
            return None
            
        except Exception as exc:
            logging.error("❌ FASTER-WHISPER - Transcription error: %s", exc)
            return None
    
    def finalize(self) -> Optional[Dict[str, Any]]:
        """
        Finalize transcription and return final result.
        
        Called when speech ends (silence detected).
        Clears the buffer and returns final transcript.
        """
        if not self._initialized or self.model is None:
            return None
        
        if len(self._audio_buffer) == 0:
            return None
        
        try:
            # Transcribe remaining audio
            segments, info = self._transcribe(
                self._audio_buffer,
                language=self.language,
                beam_size=5,  # Better quality for final
                vad_filter=True,
                **self._hints,
            )
            
            text = " ".join(segment.text.strip() for segment in segments)
            
            # Clear buffer
            self._audio_buffer = np.array([], dtype=np.float32)
            self._last_text = ""
            
            if text:
                return {"type": "final", "text": text}
            return None
            
        except Exception as exc:
            logging.error("❌ FASTER-WHISPER - Finalize error: %s", exc)
            self._audio_buffer = np.array([], dtype=np.float32)
            return None
    
    def reset(self) -> None:
        """Reset the audio buffer."""
        self._audio_buffer = np.array([], dtype=np.float32)
        self._last_text = ""

    def _primary(self, audio, **kwargs):
        segments, info = self.model.transcribe(audio, **kwargs)
        return list(segments), info  # CTranslate2 can fail during iteration.

    def _can_retry(self, exc: RuntimeError) -> bool:
        message = str(exc).lower()
        return self._device == "cuda" and self._cpu_fallback != "off" and (
            "out of memory" in message or "alloc_failed" in message
        )

    def _transcribe(self, audio, **kwargs):
        try:
            return self._primary(audio, **kwargs)
        except RuntimeError as exc:
            if not self._can_retry(exc):
                raise
            return self._retry_cpu(exc, audio, **kwargs)

    def _retry_cpu(self, exc, audio, **kwargs):
        with self._cpu_fallback_lock:
            if not self._initialized:
                raise exc
            if self._cpu_model is None:
                logging.warning("FASTER-WHISPER - CUDA out of memory, loading CPU fallback")
                try:
                    self._cpu_model = self._load_cpu_model()
                except Exception:
                    logging.warning("FASTER-WHISPER - CPU copy failed to load", exc_info=True)
                    raise exc from None
            logging.warning("FASTER-WHISPER - CUDA out of memory, transcribing on CPU")
            segments, info = self._cpu_model.transcribe(audio, **kwargs)
            return list(segments), info

    @staticmethod
    async def _run_decode(slot, decode, *args, current=None):
        # Cancelling the waiting coroutine does not stop a native worker. Hold
        # this model's slot until the actual decode exits, including on hangup.
        await slot.acquire()
        try:
            if current is not None and not current():
                slot.release()
                return ""
            worker = asyncio.create_task(asyncio.to_thread(decode, *args))
        except BaseException:
            slot.release()
            raise

        def finished(task):
            slot.release()
            if not task.cancelled():
                task.exception()  # Observe errors even when the caller left.

        worker.add_done_callback(finished)
        return await asyncio.shield(worker)

    @property
    def live_retry_active(self) -> bool:
        return self._live_cpu_slot.locked()

    async def transcribe_live_pcm16(
        self, pcm16_audio: bytes, primary_slot: asyncio.Lock, *,
        current: Optional[Callable[[], bool]] = None,
    ) -> str:
        """Release the shared GPU before queuing this segment for a CPU retry."""
        if not self._initialized or not pcm16_audio:
            return ""
        primary = partial(self._primary, temperature=FASTER_WHISPER_LIVE_TEMPERATURES)
        try:
            return await self._run_decode(
                primary_slot, self._decode_pcm16, pcm16_audio, None, primary, current=current,
            )
        except RuntimeError as exc:
            if not self._can_retry(exc):
                raise
            retry = partial(self._retry_cpu, exc, temperature=FASTER_WHISPER_LIVE_TEMPERATURES)
        return await self._run_decode(
            self._live_cpu_slot, self._decode_pcm16, pcm16_audio, None, retry, current=current,
        )

    def _load_cpu_model(self):
        from faster_whisper import WhisperModel

        return WhisperModel(
            self.model_size, device="cpu", compute_type="int8", download_root=self._cache_dir, local_files_only=True,
        )

    def transcribe_pcm16(
        self, pcm16_audio: bytes, language: Optional[str] = None, *, raise_on_error: bool = False
    ) -> str:
        """
        Transcribe a complete utterance (PCM16 16kHz mono) in one shot.

        This is intended for telephony turn-taking where we segment utterances
        outside the model and avoid backend-internal VAD filters that can
        mis-detect phone audio as silence.
        """
        if not self._initialized or self.model is None:
            if raise_on_error:
                raise RuntimeError("stt_unavailable")
            return ""
        if not pcm16_audio:
            return ""

        try:
            return self._decode_pcm16(pcm16_audio, language, self._transcribe)
        except Exception:
            logging.error("❌ FASTER-WHISPER - transcribe_pcm16 failed", exc_info=True)
            if raise_on_error:
                raise
            return ""
    
    def _decode_pcm16(self, pcm16_audio, language, decode):
        samples = np.frombuffer(pcm16_audio, dtype=np.int16)
        float_samples = samples.astype(np.float32) / 32768.0
        requested_language = (language or "").strip().lower()
        configured_language = (self.language or "").strip().lower()
        effective_language = requested_language or configured_language
        model_language = None if not effective_language or effective_language == "auto" else effective_language
        segments, _info = decode(
            float_samples,
            language=model_language,
            beam_size=1,
            vad_filter=False,
            **self._hints,
        )
        text = " ".join(segment.text.strip() for segment in segments if getattr(segment, "text", None))
        return (text or "").strip()

    def shutdown(self) -> None:
        """Shutdown the model."""
        self.model = None
        self._cpu_model = None
        self._initialized = False
        self._audio_buffer = np.array([], dtype=np.float32)
        logging.info("🛑 FASTER-WHISPER - Model shutdown")


class WhisperCppSTTBackend:
    """
    Whisper.cpp STT backend using ggml-optimized Whisper.
    
    Uses the same ggml backend as llama-cpp-python, avoiding library conflicts
    that cause segfaults with CTranslate2 (faster-whisper).
    
    Model sizes: tiny, base, small, medium, large
    """
    
    def __init__(
        self,
        model_path: str = "/app/models/stt/ggml-base.en.bin",
        language: str = "en",
        sample_rate: int = 16000,
    ):
        """
        Initialize Whisper.cpp backend.
        
        Args:
            model_path: Path to ggml Whisper model file (.bin)
            language: Language code for transcription
            sample_rate: Audio sample rate (default 16000 Hz)
        """
        self.model_path = model_path
        self.language = language
        self.sample_rate = sample_rate
        self.model = None
        self._initialized = False
        # Audio buffer for chunked processing
        self._audio_buffer = np.array([], dtype=np.float32)
        # Minimum audio length for processing (1.5 seconds)
        self._min_audio_length = int(sample_rate * 1.5)
        # Last transcript to detect changes
        self._last_text = ""
    
    def initialize(self) -> bool:
        """Initialize the Whisper.cpp model."""
        try:
            from pywhispercpp.model import Model
            
            logging.info(
                "🎤 WHISPER.CPP - Loading model from %s",
                self.model_path
            )
            
            if not os.path.exists(self.model_path):
                logging.error("❌ WHISPER.CPP - Model file not found: %s", self.model_path)
                return False
            
            self.model = Model(self.model_path, n_threads=4)
            
            self._initialized = True
            logging.info("✅ WHISPER.CPP - Model loaded successfully")
            return True
            
        except ImportError:
            logging.error("❌ WHISPER.CPP - pywhispercpp not installed")
            return False
        except Exception as exc:
            logging.error("❌ WHISPER.CPP - Failed to initialize: %s", exc)
            return False
    
    # Known Whisper hallucinations to filter out
    HALLUCINATION_PATTERNS = {
        "[BLANK_AUDIO]", "[MUSIC]", "[APPLAUSE]", "[LAUGHTER]",
        "you", "You", "YOU", "Thank you.", "Thanks for watching.",
        "Bye.", "Goodbye.", "See you.", "Subscribe.",
    }
    
    def _compute_energy(self, samples: np.ndarray) -> float:
        """Compute RMS energy of audio samples."""
        return float(np.sqrt(np.mean(samples ** 2)))
    
    def _is_hallucination(self, text: str) -> bool:
        """Check if text is a known Whisper hallucination."""
        text_clean = text.strip()
        # Exact match hallucinations
        if text_clean in self.HALLUCINATION_PATTERNS:
            return True
        # Short repetitive patterns (e.g., "you you you")
        words = text_clean.lower().split()
        if len(words) >= 2 and len(set(words)) == 1:
            return True
        return False
    
    def process_audio(self, pcm16_audio: bytes) -> Optional[Dict[str, Any]]:
        """
        Process PCM16 audio and return transcript.
        
        Args:
            pcm16_audio: Audio in PCM16 format, 16kHz mono
            
        Returns:
            Dict with keys: type ("partial"|"final"), text
            None if no result yet
        """
        if not self._initialized or self.model is None:
            return None
        
        try:
            # Convert PCM16 to float32
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0
            
            # Energy-based VAD: skip silence
            energy = self._compute_energy(float_samples)
            if energy < 0.01:  # Silence threshold
                return None
            
            # Add to buffer
            self._audio_buffer = np.concatenate([self._audio_buffer, float_samples])
            
            # Only process if we have enough audio
            if len(self._audio_buffer) < self._min_audio_length:
                return None
            
            # Check buffer energy before processing
            buffer_energy = self._compute_energy(self._audio_buffer)
            if buffer_energy < 0.02:  # Buffer too quiet
                self._audio_buffer = np.array([], dtype=np.float32)
                return None
            
            # Transcribe the buffered audio
            segments = self.model.transcribe(self._audio_buffer, language=self.language)
            
            # Collect all segment texts
            text = " ".join(seg.text.strip() for seg in segments if seg.text)
            
            if not text:
                return None
            
            # Filter out hallucinations
            if self._is_hallucination(text):
                logging.debug("🔇 WHISPER.CPP - Filtered hallucination: '%s'", text)
                return None
            
            # Check if text changed (indicates ongoing speech)
            if text != self._last_text:
                self._last_text = text
                return {"type": "partial", "text": text}
            
            return None
            
        except Exception as exc:
            logging.error("❌ WHISPER.CPP - Transcription error: %s", exc)
            return None
    
    def finalize(self) -> Optional[Dict[str, Any]]:
        """
        Finalize transcription and return final result.
        
        Called when speech ends (silence detected).
        Clears the buffer and returns final transcript.
        """
        if not self._initialized or self.model is None:
            return None
        
        if len(self._audio_buffer) == 0:
            return None
        
        try:
            # Check buffer energy - skip if too quiet
            buffer_energy = self._compute_energy(self._audio_buffer)
            if buffer_energy < 0.02:
                self._audio_buffer = np.array([], dtype=np.float32)
                self._last_text = ""
                return None
            
            # Transcribe remaining audio
            segments = self.model.transcribe(self._audio_buffer, language=self.language)
            
            text = " ".join(seg.text.strip() for seg in segments if seg.text)
            
            # Clear buffer
            self._audio_buffer = np.array([], dtype=np.float32)
            self._last_text = ""
            
            if text:
                # Filter out hallucinations
                if self._is_hallucination(text):
                    logging.debug("🔇 WHISPER.CPP - Filtered hallucination in finalize: '%s'", text)
                    return None
                return {"type": "final", "text": text}
            return None
            
        except Exception as exc:
            logging.error("❌ WHISPER.CPP - Finalize error: %s", exc)
            self._audio_buffer = np.array([], dtype=np.float32)
            return None
    
    def reset(self) -> None:
        """Reset the audio buffer."""
        self._audio_buffer = np.array([], dtype=np.float32)
        self._last_text = ""

    def transcribe_pcm16(self, pcm16_audio: bytes, *, raise_on_error: bool = False) -> str:
        """Transcribe a complete utterance (PCM16 16kHz mono) in one shot."""
        if not self._initialized or self.model is None:
            if raise_on_error:
                raise RuntimeError("stt_unavailable")
            return ""
        if not pcm16_audio:
            return ""
        try:
            samples = np.frombuffer(pcm16_audio, dtype=np.int16)
            float_samples = samples.astype(np.float32) / 32768.0
            segments = self.model.transcribe(float_samples, language=self.language)
            text = " ".join(seg.text.strip() for seg in segments if getattr(seg, "text", None))
            text = (text or "").strip()
            if text and self._is_hallucination(text):
                logging.debug("🔇 WHISPER.CPP - Filtered hallucination (oneshot): '%s'", text)
                return ""
            return text
        except Exception:
            logging.error("❌ WHISPER.CPP - transcribe_pcm16 failed", exc_info=True)
            if raise_on_error:
                raise
            return ""
    
    def shutdown(self) -> None:
        """Shutdown the model."""
        self.model = None
        self._initialized = False
        self._audio_buffer = np.array([], dtype=np.float32)
        logging.info("🛑 WHISPER.CPP - Model shutdown")
