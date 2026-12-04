"""A locally stored Kokoro model must use the GPU when one is available, like the HuggingFace path."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

import pytest

LOCAL_AI_DIR = str(Path(__file__).resolve().parents[1] / "local_ai_server")


class _FakeKModel:
    instances: list["_FakeKModel"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.device = "cpu"
        self.evaluated = False
        _FakeKModel.instances.append(self)

    def to(self, device):
        self.device = device
        return self

    def eval(self):
        self.evaluated = True
        return self


class _FakeKPipeline:
    def __init__(self, lang_code, model=None, repo_id=None):
        self.model = model


@pytest.fixture
def backend_module(monkeypatch, tmp_path):
    kokoro = types.ModuleType("kokoro")
    kokoro.KPipeline = _FakeKPipeline
    kokoro_model = types.ModuleType("kokoro.model")
    kokoro_model.KModel = _FakeKModel
    monkeypatch.setitem(sys.modules, "kokoro", kokoro)
    monkeypatch.setitem(sys.modules, "kokoro.model", kokoro_model)
    if LOCAL_AI_DIR not in sys.path:
        sys.path.insert(0, LOCAL_AI_DIR)
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "kokoro-v1_0.pth").write_bytes(b"")
    _FakeKModel.instances.clear()
    return importlib.import_module("tts_backends"), tmp_path


def _fake_torch(monkeypatch, cuda: bool):
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: cuda)
    monkeypatch.setitem(sys.modules, "torch", torch)


@pytest.mark.parametrize("cuda, expected", [(True, "cuda"), (False, "cpu")])
def test_local_model_follows_available_device(backend_module, monkeypatch, cuda, expected):
    mod, model_dir = backend_module
    _fake_torch(monkeypatch, cuda)
    backend = mod.KokoroTTSBackend(model_path=str(model_dir))
    assert backend.initialize() is True
    (model,) = _FakeKModel.instances
    assert model.device == expected
    assert model.evaluated is True
    assert backend.pipeline.model is model


def test_local_model_falls_back_to_cpu_when_cuda_placement_fails(backend_module, monkeypatch, caplog):
    mod, model_dir = backend_module
    _fake_torch(monkeypatch, True)
    attempted = []

    def move(model, device):
        attempted.append(device)
        if device == "cuda":
            raise RuntimeError("CUDA out of memory")
        model.device = device
        return model

    monkeypatch.setattr(_FakeKModel, "to", move)
    backend = mod.KokoroTTSBackend(model_path=str(model_dir))

    assert backend.initialize() is True
    (model,) = _FakeKModel.instances
    assert attempted == ["cuda", "cpu"]
    assert model.device == "cpu"
    assert model.evaluated is True
    assert backend.pipeline.model is model
    assert "falling back to CPU" in caplog.text


@pytest.mark.parametrize("cuda", [True, False])
def test_local_model_reports_failure_if_cpu_placement_fails(backend_module, monkeypatch, cuda):
    mod, model_dir = backend_module
    _fake_torch(monkeypatch, cuda)
    attempted = []

    def fail_move(_model, device):
        attempted.append(device)
        raise RuntimeError("device placement failed")

    monkeypatch.setattr(_FakeKModel, "to", fail_move)
    backend = mod.KokoroTTSBackend(model_path=str(model_dir))

    assert backend.initialize() is False
    assert attempted == (["cuda", "cpu"] if cuda else ["cpu"])
    assert backend.pipeline is None
    assert backend._initialized is False
