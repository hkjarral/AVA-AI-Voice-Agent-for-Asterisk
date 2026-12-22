from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_AI_ROOT = REPO_ROOT / "local_ai_server"
DOCKERFILES = (
    LOCAL_AI_ROOT / "Dockerfile",
    LOCAL_AI_ROOT / "Dockerfile.gpu",
)


def test_optional_native_dependency_pins_have_one_source_of_truth() -> None:
    requirements = (LOCAL_AI_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^sherpa-onnx==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(
        r"^llama-cpp-python==\d+\.\d+\.\d+$", requirements, re.MULTILINE
    )
    assert re.search(r"^faster-whisper==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^kokoro==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^torch==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^torchaudio==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^transformers==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^huggingface-hub==\d+\.\d+\.\d+$", requirements, re.MULTILINE)
    assert re.search(r"^soxr==\d+\.\d+\.\d+$", requirements, re.MULTILINE)

    for dockerfile in DOCKERFILES:
        content = dockerfile.read_text(encoding="utf-8")
        assert "COPY requirements.txt ." in content, dockerfile
        assert "grep -m 1 '^sherpa-onnx==' requirements.txt" in content, dockerfile
        assert 'pip install --no-cache-dir "$SHERPA_REQUIREMENT"' in content, dockerfile
        assert re.search(
            r'echo "❌ INCLUDE_SHERPA=true but requirements\.txt has no '
            r'sherpa-onnx entry" >&2; \\\s*exit 1;',
            content,
        ), dockerfile
        assert "grep -m 1 '^llama-cpp-python==' requirements.txt" in content, dockerfile
        assert 'pip install --no-cache-dir "$LLAMA_CPP_REQUIREMENT"' in content, dockerfile
        assert re.search(
            r'echo "❌ INCLUDE_LLAMA=true but requirements\.txt has no '
            r'llama-cpp-python entry" >&2; \\\s*exit 1;',
            content,
        ), dockerfile
        assert not re.search(r"pip install[^\n]*sherpa-onnx==", content), dockerfile
        assert not re.search(r"pip install[^\n]*llama-cpp-python==", content), dockerfile
        assert "grep -m 1 '^faster-whisper==' requirements.txt" in content, dockerfile
        assert "grep -m 1 '^requests==' requirements.txt" in content, dockerfile
        assert (
            'pip install --no-cache-dir "$FASTER_WHISPER_REQUIREMENT"'
            ' "$HF_HUB_REQUIREMENT" "$REQUESTS_REQUIREMENT"'
        ) in content, dockerfile
        assert "from faster_whisper import WhisperModel" in content, dockerfile
        assert "grep -m 1 '^kokoro==' requirements.txt" in content, dockerfile
        assert 'pip install --no-cache-dir "$KOKORO_REQUIREMENT"' in content, dockerfile
        assert "grep -m 1 '^torch==' requirements.txt" in content, dockerfile
        assert 'pip install --no-cache-dir "$TORCH_REQUIREMENT"' in content, dockerfile
        assert "grep -m 1 '^torchaudio==' /usr/src/app/requirements.txt" in content, dockerfile
        assert 'pip install --no-cache-dir "$TORCHAUDIO_REQUIREMENT"' in content, dockerfile
        assert "grep -m 1 '^transformers==' requirements.txt" in content, dockerfile
        assert "grep -m 1 '^huggingface-hub==' requirements.txt" in content, dockerfile
        assert '"$TRANSFORMERS_REQUIREMENT" "$HF_HUB_REQUIREMENT"' in content, dockerfile
        assert "pip check 2>&1" in content, dockerfile
        assert "requires gradio, which is not installed" in content, dockerfile
        assert "No unexpected broken requirements found." in content, dockerfile
        assert not re.search(r"pip install[^\n]*faster-whisper==", content), dockerfile
        assert not re.search(r"pip install[^\n]*kokoro(?:==|>=)", content), dockerfile
        assert not re.search(r"pip install[^\n]*torch(?:==|>=)", content), dockerfile
        assert not re.search(r"pip install[^\n]*torchaudio(?:==|>=)", content), dockerfile


def test_optional_model_installs_cannot_replace_shared_versions() -> None:
    for dockerfile in DOCKERFILES:
        content = dockerfile.read_text(encoding="utf-8")
        assert (
            "grep -E '^(torch|torchaudio|transformers|huggingface-hub|soxr)==' requirements.txt"
            " > /tmp/aava-model-constraints.txt"
        ) in content, dockerfile
        constraints = content.index("ENV PIP_CONSTRAINT=/tmp/aava-model-constraints.txt")
        assert constraints < content.index("RUN pip install"), dockerfile
        melo_pin = content.index('sed -i "s/^transformers==.*/$TRANSFORMERS_REQUIREMENT/" requirements.txt')
        melo_install = content.index("pip install --no-cache-dir -r requirements.filtered.txt")
        assert melo_pin < melo_install, dockerfile
        assert (
            "pip install --no-cache-dir -r requirements.filtered.txt soxr" in content
        ), dockerfile
        assert (
            "from transformers import BertForMaskedLM; from melo.api import TTS" in content
        ), dockerfile
        assert '(python -m unidic download || true) &&' in content, dockerfile


def test_cpu_image_uses_cpu_only_pytorch_wheels() -> None:
    content = (LOCAL_AI_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert content.count("https://download.pytorch.org/whl/cpu") >= 3


def test_gpu_torch_install_stays_on_cuda_12() -> None:
    content = (LOCAL_AI_ROOT / "Dockerfile.gpu").read_text(encoding="utf-8")
    torch_installs = [
        line for line in content.splitlines()
        if 'pip install --no-cache-dir "$TORCH_REQUIREMENT"' in line
    ]
    assert len(torch_installs) == 3
    assert all(
        "--index-url https://download.pytorch.org/whl/cu126" in line
        for line in torch_installs
    )

    assert (
        'pip install --no-cache-dir "$TORCHAUDIO_REQUIREMENT"'
        " --index-url https://download.pytorch.org/whl/cu126"
    ) in content


def test_gpu_image_includes_cudnn_for_faster_whisper() -> None:
    content = (LOCAL_AI_ROOT / "Dockerfile.gpu").read_text(encoding="utf-8")
    assert "12.4.1-cudnn-devel-ubuntu22.04" in content
    assert "12.4.1-cudnn-runtime-ubuntu22.04" in content


def test_llama_builds_exclude_non_runtime_targets() -> None:
    for dockerfile in DOCKERFILES:
        content = dockerfile.read_text(encoding="utf-8")
        assert "-DLLAMA_BUILD_TESTS=OFF" in content
        assert "-DLLAMA_BUILD_EXAMPLES=OFF" in content
        assert "-DLLAMA_BUILD_TOOLS=OFF" in content


def test_gpu_ci_limits_llama_build_to_representative_architecture() -> None:
    workflow = (
        REPO_ROOT / ".github" / "workflows" / "local-ai-gpu-build.yml"
    ).read_text(encoding="utf-8")
    assert "--build-arg LLAMA_CUDA_ARCHITECTURES=70" in workflow
    assert "import faster_whisper" in workflow
    assert "import kokoro" in workflow
    assert 'find_spec("llama_cpp")' in workflow
    assert 'find /opt/venv/lib -path' in workflow
    assert 'python3.10/site-packages' not in workflow
    assert "grep -q 'libcuda.so.1'" in workflow


def test_engine_and_local_ai_use_the_same_websockets_pin() -> None:
    manifests = (
        REPO_ROOT / "requirements.txt",
        LOCAL_AI_ROOT / "requirements.txt",
        LOCAL_AI_ROOT / "requirements-base.txt",
    )
    pins = []
    for path in manifests:
        match = re.search(r"^websockets==(.+)$", path.read_text(), re.MULTILINE)
        assert match is not None, path
        pins.append(match.group(1))
    assert len(set(pins)) == 1, pins


def test_speech_images_use_hub2_and_prepare_melo_before_install():
    pins = dict(re.findall(r"^([\w-]+)==([\d.]+)$", (LOCAL_AI_ROOT / "requirements.txt").read_text(), re.M))
    assert tuple(map(int, pins["transformers"].split("."))) >= (5, 25, 0)
    assert (2, 4, 0) <= tuple(map(int, pins["huggingface-hub"].split("."))) < (3, 0, 0)
    for dockerfile in DOCKERFILES:
        text = dockerfile.read_text()
        assert "huggingface-hub (>=2.4.0,<3.0.0)" in text
        assert text.index("COPY prepare_melotts.py") < text.index("python /tmp/prepare_melotts.py")
        assert text.index("python /tmp/prepare_melotts.py") < text.index("-r requirements.filtered.txt")


def test_melo_inference_does_not_require_the_alternate_downloader(tmp_path, monkeypatch):
    import runpy
    import sys
    from local_ai_server.prepare_melotts import prepare

    (tmp_path / "melo").mkdir()
    module = tmp_path / "melo/download_utils.py"
    module.write_text("from cached_path import cached_path\n"
                      "def load(use_hf=True):\n"
                      "    return 'hub' if use_hf else cached_path('other')\n")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("torch\ntorchaudio\ntransformers==5.27.1\ncached_path\ngradio\nsoxr\n")
    prepare(tmp_path)
    assert "cached_path" not in requirements.read_text()
    assert (tmp_path / "requirements.filtered.txt").read_text().splitlines() == ["transformers==5.27.1", "soxr"]
    monkeypatch.setitem(sys.modules, "cached_path", None)
    assert runpy.run_path(str(module))["load"]() == "hub"


def test_melo_unknown_source_layout_fails_before_editing(tmp_path):
    import pytest
    from local_ai_server.prepare_melotts import prepare

    (tmp_path / "melo").mkdir()
    (tmp_path / "melo/download_utils.py").write_text("import cached_path\n")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("cached_path\n")
    with pytest.raises(ValueError, match="MeloTTS"):
        prepare(tmp_path)
    assert requirements.read_text() == "cached_path\n"
