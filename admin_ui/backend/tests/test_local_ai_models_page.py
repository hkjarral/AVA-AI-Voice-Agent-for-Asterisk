"""Models page API: fit verdicts, recommended ordering, download state, TTS sample (B2)."""

import asyncio
import base64
import json
import sys
import urllib.error
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import settings
from api import local_ai, models_catalog, wizard

MB = 1024 * 1024
GB = 1024 * MB


# ---------- fit computation ----------

def _fit(model_type, model, *, free=100 * GB, memory=32 * GB, gpu=True, installed=False):
    return local_ai._model_fit(
        model_type, model, free_disk_bytes=free, memory_bytes=memory,
        gpu_available=gpu, installed=installed,
    )


def test_fit_fits_with_size_label():
    fit = _fit("tts", {"size_mb": 142, "size_display": "142 MB"})
    assert fit == {"status": "fits", "label": "Fits · 142 MB", "needed_ram_bytes": None}


def test_fit_llm_needs_ram_shows_needed_and_available():
    fit = _fit("llm", {"size_mb": 4700, "size_display": "4.7 GB"}, memory=4 * GB)
    # 4700 MB x 1.5 = 6.9 GB, rounded up to the next 0.5 GB.
    assert fit["status"] == "needs_ram"
    assert fit["needed_ram_bytes"] == 7 * GB
    assert fit["label"] == "Needs 7 GB RAM · 4 GB available"


def test_fit_llm_ram_rounds_up_to_half_gb():
    fit = _fit("llm", {"size_mb": 1000, "size_display": "1 GB"})
    assert fit["status"] == "fits"
    assert fit["needed_ram_bytes"] == int(1.5 * GB)


def test_fit_needs_gpu_for_large_model_on_cpu_only_host():
    fit = _fit("llm", {"size_mb": 4700, "size_display": "4.7 GB"}, gpu=False)
    assert fit["status"] == "needs_gpu"
    assert fit["label"] == "Needs GPU"


def test_fit_needs_gpu_when_catalog_marks_gpu_recommended():
    fit = _fit("stt", {"size_mb": 100, "size_display": "100 MB", "gpu_recommended": True}, gpu=False)
    assert fit["status"] == "needs_gpu"
    assert _fit("stt", {"size_mb": 100, "gpu_recommended": True}, gpu=True)["status"] == "fits"


def test_fit_needs_disk_when_free_space_too_small():
    fit = _fit("stt", {"size_mb": 1800, "size_display": "1.8 GB"}, free=1 * GB)
    assert fit["status"] == "needs_disk"
    assert fit["label"] == "Needs disk · 1 GB free"


def test_fit_installed_model_ignores_disk():
    assert _fit("stt", {"size_mb": 1800}, free=1 * GB, installed=True)["status"] == "fits"


def test_fit_unknown_without_size_or_memory():
    assert _fit("tts", {"size_mb": 0})["status"] == "unknown"
    assert _fit("llm", {"size_mb": 900}, memory=None)["status"] == "unknown"


# ---------- endpoint helpers ----------

async def _request(method, path, **kwargs):
    app = FastAPI()
    app.include_router(local_ai.router, prefix="/api/local-ai")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, "/api/local-ai" + path, **kwargs)


@pytest.fixture
def ws_server(monkeypatch):
    values = {"HEALTH_CHECK_LOCAL_AI_URL": "ws://configured-local-ai:8765", "GPU_AVAILABLE": "true"}
    monkeypatch.setattr(settings, "get_setting", lambda key, default="": values.get(key, default))
    ws = AsyncMock()
    connection = AsyncMock()
    connection.__aenter__.return_value = ws
    connect = Mock(return_value=connection)
    monkeypatch.setattr(local_ai.websockets, "connect", connect)
    return values, ws, connect


CATALOG = {
    "stt": [],
    "llm": [],
    "tts": [
        {"id": "zed", "name": "Zed", "language": "en-US", "backend": "piper", "size_mb": 60,
         "size_display": "60 MB", "model_path": "zed.onnx", "quality": "low",
         "download_url": "https://huggingface.co/org/voices/resolve/v1/en/zed.onnx"},
        {"id": "alpha", "name": "Alpha", "language": "en-US", "backend": "piper", "size_mb": 100,
         "size_display": "100 MB", "model_path": "alpha.onnx", "quality": "medium"},
        {"id": "beta", "name": "Beta", "language": "en-US", "backend": "piper", "size_mb": 200,
         "size_display": "200 MB", "model_path": "beta.onnx", "quality": "high", "recommended": True,
         "download_url": "https://github.com/org/repo/releases/download/tts-models/beta.tar.bz2"},
        {"id": "french", "name": "Aaa French", "language": "fr-FR", "backend": "piper", "size_mb": 100,
         "model_path": "fr.onnx", "recommended": True},
    ],
}


@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setattr(models_catalog, "get_full_catalog", lambda: CATALOG)
    monkeypatch.setattr(local_ai, "_installed_model_ids", lambda model_type, rows, models_dir: {"zed"})
    monkeypatch.setattr(local_ai, "_free_disk_bytes", lambda path: 50 * GB)
    monkeypatch.setattr(local_ai, "_local_ai_memory_bytes", lambda: 8 * GB)


def _status(tts_path="/app/models/tts/zed.onnx"):
    return json.dumps({"type": "status_response", "models": {"tts": {"path": tts_path}}})


@pytest.mark.asyncio
async def test_catalog_fit_orders_recommended_then_installed_then_name(ws_server, catalog):
    _, ws, _ = ws_server
    ws.recv.return_value = _status()
    response = await _request("GET", "/catalog/fit?type=tts&language=en")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [m["id"] for m in body["models"]] == ["beta", "zed", "alpha"]
    assert body["free_disk_bytes"] == 50 * GB
    assert body["container_memory_available_bytes"] == 8 * GB
    assert body["gpu_available"] is True
    zed = body["models"][1]
    assert zed["installed"] is True and zed["active"] is True
    assert zed["quality_label"] == "Faster"
    assert zed["size_bytes"] == 60 * MB
    assert zed["languages"] == ["en-US"]
    assert zed["source_page_url"] == "https://huggingface.co/org/voices"
    assert body["models"][0]["source_page_url"] == "https://github.com/org/repo/releases/tag/tts-models"
    assert body["models"][0]["quality_label"] == "Clearer"
    assert body["models"][0]["fit"]["status"] == "fits"


@pytest.mark.asyncio
async def test_catalog_fit_still_answers_when_local_ai_unreachable(ws_server, catalog):
    _, _, connect = ws_server
    connect.side_effect = OSError("down")
    response = await _request("GET", "/catalog/fit?type=tts")
    assert response.status_code == 200
    body = response.json()
    assert [m["id"] for m in body["models"]] == ["french", "beta", "zed", "alpha"]
    assert all(m["active"] is False for m in body["models"])


# ---------- download job state ----------

@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.setattr(wizard, "_download_jobs", {})
    monkeypatch.setattr(wizard, "_latest_download_job_id", None)


@pytest.mark.asyncio
async def test_downloads_reports_queued_downloading_failed_and_done(jobs):
    queued = wizard._create_download_job("single", current_file="queued_model")
    downloading = wizard._create_download_job("single", current_file="dl_model")
    wizard._job_set_progress(downloading.id, bytes_downloaded=62, total_bytes=100, percent=62)
    first = wizard._create_download_job("single", current_file="bad_model")
    wizard._job_finish(first.id, completed=False, error="<urlopen error timed out>")
    failed = wizard._create_download_job("single", current_file="bad_model")
    err = urllib.error.HTTPError("https://example.invalid/x", 404, "Not Found", {}, None)
    wizard._job_finish(failed.id, completed=False, error=str(err))
    done = wizard._create_download_job("single", current_file="ok_model")
    wizard._job_finish(done.id, completed=True)

    response = await _request("GET", "/downloads")
    assert response.status_code == 200
    rows = {row["model_id"]: row for row in response.json()["downloads"]}
    assert rows["queued_model"]["state"] == "queued" and rows["queued_model"]["error"] is None
    assert rows["dl_model"]["state"] == "downloading"
    assert (rows["dl_model"]["percent"], rows["dl_model"]["bytes_done"], rows["dl_model"]["bytes_total"]) == (62, 62, 100)
    bad = rows["bad_model"]
    assert bad["state"] == "failed" and bad["attempts"] == 2
    assert bad["error"]["reason"] == "http_status" and bad["error"]["http_status"] == 404
    assert bad["finished_at"] and bad["started_at"]
    assert rows["ok_model"]["state"] == "done" and rows["ok_model"]["finished_at"]
    assert rows["queued_model"]["finished_at"] is None


@pytest.mark.parametrize("message,reason", [
    ("[Errno 28] No space left on device", "disk_space"),
    ("Insufficient disk space: free=1 GB required=5 GB", "disk_space"),
    ("<urlopen error [Errno -2] Name or service not known>", "network"),
    ("SHA256 mismatch: expected=a got=b", "other"),
])
def test_download_error_reasons(message, reason):
    error = local_ai._download_error(message)
    assert error["reason"] == reason and error["http_status"] is None and error["message"] == message


# ---------- TTS sample ----------

def _tts_response(pcm=b"\x01\x00" * 160):
    return json.dumps({
        "type": "tts_response", "text": "x", "call_id": "c", "byte_length": len(pcm),
        "audio_data": base64.b64encode(pcm).decode(), "encoding": "linear16", "sample_rate_hz": 16000,
    })


@pytest.mark.asyncio
async def test_tts_sample_returns_wav_for_installed_active_voice(ws_server, catalog):
    _, ws, _ = ws_server
    ws.recv.side_effect = [_status(), _tts_response()]
    response = await _request("POST", "/tts-sample", json={"model_id": "zed"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "audio/wav"
    assert response.content[:4] == b"RIFF" and response.content[8:12] == b"WAVE"
    sent = [json.loads(call.args[0]) for call in ws.send.await_args_list]
    assert sent[-1]["type"] == "tts_request" and sent[-1]["text"]


@pytest.mark.asyncio
async def test_tts_sample_404_for_uninstalled_or_unknown(ws_server, catalog):
    assert (await _request("POST", "/tts-sample", json={"model_id": "alpha"})).status_code == 404
    assert (await _request("POST", "/tts-sample", json={"model_id": "nope"})).status_code == 404


@pytest.mark.asyncio
async def test_tts_sample_422_for_long_text(ws_server, catalog):
    response = await _request("POST", "/tts-sample", json={"model_id": "zed", "text": "x" * 201})
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_tts_sample_503_when_local_ai_unreachable(ws_server, catalog):
    _, _, connect = ws_server
    connect.side_effect = OSError("down")
    response = await _request("POST", "/tts-sample", json={"model_id": "zed"})
    assert response.status_code == 503
    assert response.json() == {"detail": "Local AI server is not reachable"}


@pytest.mark.asyncio
async def test_tts_sample_504_on_synthesis_timeout(ws_server, catalog, monkeypatch):
    _, ws, _ = ws_server
    monkeypatch.setattr(local_ai, "TTS_SAMPLE_TIMEOUT_SECONDS", 0.05)

    replies = iter([_status()])

    async def recv():
        for reply in replies:
            return reply
        await asyncio.sleep(1)

    ws.recv.side_effect = recv
    response = await _request("POST", "/tts-sample", json={"model_id": "zed"})
    assert response.status_code == 504


@pytest.mark.asyncio
async def test_tts_sample_409_when_voice_not_loaded(ws_server, catalog, monkeypatch):
    _, ws, _ = ws_server
    monkeypatch.setattr(local_ai, "_installed_model_ids", lambda model_type, rows, models_dir: {"zed", "beta"})
    ws.recv.side_effect = [_status()]
    response = await _request("POST", "/tts-sample", json={"model_id": "beta"})
    assert response.status_code == 409
