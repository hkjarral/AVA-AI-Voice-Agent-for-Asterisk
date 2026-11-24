"""Preview a server-owned pending upload without importing any document parser into Admin."""
import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import stat
import sys

MAX_UPLOAD = 20 * 1024**2
TIMEOUT = 60
WORKER = Path(__file__).resolve().parents[1] / "knowledge_convert_worker.py"
_CAPACITY = asyncio.Semaphore(2)


@dataclass
class Conversion:
    status: str
    kind: str = "unknown"
    markdown: str = ""
    warnings: list[str] = field(default_factory=list)
    refusal: str | None = None


def refused(reason):
    return Conversion("refused", refusal=reason)


async def convert(upload_path: Path) -> Conversion:
    """The caller supplies its private staged copy; no client filename is opened."""
    try:
        upload = os.open(upload_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return refused("The pending upload could not be opened.")
    info = os.fstat(upload)
    if not stat.S_ISREG(info.st_mode):
        os.close(upload)
        return refused("Only regular uploaded files can be converted.")
    with os.fdopen(upload, "rb") as source:
        return await convert_open(source)


async def convert_open(source) -> Conversion:
    """Convert an already pinned, read-only pending file; ownership stays with its caller."""
    info = os.fstat(source.fileno())
    if not stat.S_ISREG(info.st_mode):
        return refused("Only regular uploaded files can be converted.")
    if info.st_size > MAX_UPLOAD:
        return refused("Upload a file of 20 MiB or less.")
    if sys.platform != "linux":
        return refused("Conversion requires the Linux Admin image for network isolation and a memory limit.")
    if _CAPACITY.locked():
        return refused("Two documents are being converted. Try again shortly.")
    async with _CAPACITY:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", str(WORKER), stdin=source,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                          "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
        )
        try:
            async with asyncio.timeout(TIMEOUT):
                chunks = bytearray()
                while part := await process.stdout.read(65536):
                    chunks.extend(part)
                    if len(chunks) > 8 * 1024**2:
                        return refused("The preview is too large. Split the document and retry.")
                if await process.wait() == 0:
                    return Conversion(**json.loads(chunks))
            return refused("The conversion worker stopped. Try a smaller document.")
        except TimeoutError:
            return refused("Document conversion timed out. Split the document and retry.")
        except (TypeError, ValueError):
            return refused("The conversion worker could not produce a preview.")
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.communicate()
