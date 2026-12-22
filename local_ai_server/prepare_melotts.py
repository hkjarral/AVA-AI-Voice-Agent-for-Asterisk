"""Prepare the pinned MeloTTS source for AVA's Hugging Face inference builds."""
from pathlib import Path


def prepare(root: Path) -> None:
    requirements = root / "requirements.txt"
    downloader = root / "melo" / "download_utils.py"
    packages = requirements.read_text(encoding="utf-8").splitlines()
    source = downloader.read_text(encoding="utf-8")

    # cached-path requires Hub <2. Only the alternate use_hf=False downloader
    # and training helpers use it. AVA uses Melo's default Hub downloads.
    eager = "from cached_path import cached_path"
    if packages.count("cached_path") != 1 or source.splitlines().count(eager) != 1:
        raise ValueError("Review the changed MeloTTS downloader before building")
    lazy = """def cached_path(url):
    from cached_path import cached_path as download
    return download(url)
"""
    downloader.write_text(source.replace(eager, lazy, 1), encoding="utf-8")
    packages.remove("cached_path")
    # setup.py reads this file for install_requires. Keep installed metadata
    # consistent with the runtime instead of suppressing pip check failures.
    requirements.write_text("\n".join(packages) + "\n", encoding="utf-8")
    # Torch and TorchAudio were installed from the selected CPU/CUDA index.
    filtered = [line for line in packages if line.strip() and not line.lstrip().startswith("#")
                and line.strip().lower() not in {"torch", "torchaudio", "gradio"}]
    (root / "requirements.filtered.txt").write_text("\n".join(filtered) + "\n", encoding="utf-8")


if __name__ == "__main__":
    prepare(Path.cwd())
