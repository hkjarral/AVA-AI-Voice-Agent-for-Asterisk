import asyncio
import docker
import logging
import copy
from fastapi import APIRouter, HTTPException
from services.ari_topology import is_local_ari
from services.private_inputs import PrivateInputRoute
from pydantic import BaseModel
import httpx
import os
import re
import yaml
import subprocess
import stat
from typing import Dict, Any, Optional, List, Tuple
from typing import Literal
import ipaddress
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import hashlib
import shutil
import tarfile
import tempfile
import threading
import time
from urllib.parse import quote, urlsplit
from services.admin_destinations import model_transfer, service_id
import uuid
import zipfile

logger = logging.getLogger(__name__)
from settings import ENV_PATH, CONFIG_PATH, LOCAL_CONFIG_PATH, ensure_env_file, PROJECT_ROOT
from services.env_writes import upsert_env_vars
from src.utils.provider_catalog import provider_default
from services.fs import atomic_write_text
from services.saved_ari import ARI_PASSWORD_ENV, saved_ari_password
from dotenv import dotenv_values
from api.models_catalog import (
    get_full_catalog, get_models_by_language, get_available_languages,
    LANGUAGE_NAMES, REGION_NAMES, VOSK_STT_MODELS, SHERPA_STT_MODELS,
    KROKO_STT_MODELS, PIPER_TTS_MODELS, KOKORO_TTS_MODELS, SILERO_TTS_MODELS, LLM_MODELS
)
from api.custom_models import merge_into_catalog as _merge_custom_models
from api.rebuild_jobs import (
    start_rebuild_job, get_rebuild_job, get_enabled_backends,
    is_rebuild_in_progress, BACKEND_BUILD_ARGS, BUILD_TIME_ESTIMATES
)
from services.google_live_validation import (
    GOOGLE_LIVE_DEFAULT_MODEL,
    GOOGLE_MODELS_URL,
    build_google_key_validation_result,
    GOOGLE_LIVE_OPT_IN_MODELS,
    extract_google_live_models as _extract_google_live_models,
    select_google_live_model as _select_google_live_model,
)

router = APIRouter(route_class=PrivateInputRoute)

DISK_WARNING_BYTES = 10 * 1024 * 1024 * 1024  # 10 GB
DISK_BLOCK_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB (hard stop for downloads)


async def _discover_google_live_model(api_key: str) -> Optional[str]:
    """Discover an available Google Live model for the provided API key."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                GOOGLE_MODELS_URL,
                headers={"x-goog-api-key": api_key},
                timeout=10.0,
            )
            if response.status_code != 200:
                return None
            data = response.json()
            models = data.get("models", [])
            live_models = _extract_google_live_models(models)
            # Setup has no explicit model picker. New conversational models
            # require operator selection in the Google Live provider form.
            return _select_google_live_model([m for m in live_models if m not in GOOGLE_LIVE_OPT_IN_MODELS])
    except Exception:
        return None


def _parse_optional_bool(raw: Optional[str]) -> Optional[bool]:
    """Parse common bool env values; return None when unset/unknown."""
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return None


def _detect_gpu_from_env_or_runtime() -> bool:
    """
    Detect GPU availability for admin recommendations and startup behavior.
    Prefers GPU_AVAILABLE from .env (injected as container env), falls back to nvidia-smi.
    """
    gpu_env = _parse_optional_bool(os.environ.get("GPU_AVAILABLE"))
    if gpu_env is not None:
        return gpu_env

    try:
        nvidia_smi = shutil.which("nvidia-smi")
        if not nvidia_smi:
            return False
        result = subprocess.run([nvidia_smi], capture_output=True, timeout=2)
        return result.returncode == 0
    except Exception:
        return False


def _gpu_override_enabled_from_preflight() -> bool:
    """
    Enable GPU compose override only when preflight has explicitly set GPU_AVAILABLE.
    This avoids breaking CPU fallback on hosts where nvidia-smi exists but Docker GPU
    passthrough is not configured yet.
    """
    gpu_env = _parse_optional_bool(os.environ.get("GPU_AVAILABLE"))
    return gpu_env is True


def _format_bytes(num_bytes: int) -> str:
    """Format bytes into a human-readable string."""
    if num_bytes < 0:
        return "unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(num_bytes)
    unit = 0
    while size >= 1024 and unit < len(units) - 1:
        size /= 1024.0
        unit += 1
    if unit <= 1:
        return f"{int(size)} {units[unit]}"
    return f"{size:.1f} {units[unit]}"


def _disk_preflight(path: str, *, required_bytes: int = 0) -> Tuple[bool, Optional[str]]:
    """
    Returns (ok, warning_or_error_message).
    - Warns when free space < DISK_WARNING_BYTES.
    - Blocks when free space < max(DISK_BLOCK_BYTES, required_bytes).
    """
    try:
        total, used, free = shutil.disk_usage(path)
    except Exception:
        return True, None

    block_at = max(DISK_BLOCK_BYTES, int(required_bytes or 0))
    if free < block_at:
        msg = (
            f"Insufficient disk space: free={_format_bytes(free)} required={_format_bytes(block_at)} "
            f"(path={path})."
        )
        return False, msg

    if free < DISK_WARNING_BYTES:
        return True, f"Low disk space: only {_format_bytes(free)} free (path={path})."
    return True, None


def _compute_local_override_fallback(base: Any, merged: Any) -> Any:
    """
    Compute a minimal override tree using simple deep-diff semantics.

    `None` in the merged tree acts as a tombstone and is preserved as-is.
    """
    if isinstance(base, dict) and isinstance(merged, dict):
        out: Dict[str, Any] = {}

        for key, merged_val in merged.items():
            if key not in base:
                out[key] = merged_val
                continue
            child = _compute_local_override_fallback(base[key], merged_val)
            if child is not _NO_OVERRIDE:
                out[key] = child

        for key in base.keys() - merged.keys():
            out[key] = None

        return out

    if base == merged:
        return _NO_OVERRIDE
    return merged


_NO_OVERRIDE = object()


def _detect_host_project_path_via_docker() -> Optional[str]:
    """
    When the Admin UI calls docker-compose from inside the container, the daemon (on the host)
    resolves bind mount paths using the host filesystem.

    This helper finds the host-side path backing /app/project.
    """
    try:
        client = docker.from_env()
        container = client.containers.get("admin_ui")
        mounts = container.attrs.get("Mounts", []) or []
        for m in mounts:
            if m.get("Destination") == "/app/project":
                src = m.get("Source")
                if src:
                    return str(src)
    except Exception:
        return None
    return None


def _attempt_fix_models_permissions() -> Dict[str, Any]:
    """
    Best-effort remediation for common fresh-install issue:
    - ./models (host) exists but is owned by root (or non-writable),
      so admin_ui (UID 1000) can't create models/{stt,tts,llm,kroko}.
    """
    results: Dict[str, Any] = {"success": False, "messages": [], "errors": []}

    host_project_path = _detect_host_project_path_via_docker()
    if not host_project_path:
        results["errors"].append("Could not detect host project path for /app/project mount")
        return results

    # Best-effort: align group ownership with the repo's install/preflight behavior.
    # If ASTERISK_GID is set in .env, prefer it; otherwise, fall back to appuser's default GID (1000).
    models_gid = "1000"
    try:
        from dotenv import dotenv_values

        if os.path.exists(ENV_PATH):
            env_values = dotenv_values(ENV_PATH)
            gid = (env_values.get("ASTERISK_GID") or "").strip()
            if gid.isdigit():
                models_gid = gid
    except Exception:
        pass

    try:
        client = docker.from_env()

        script = f"""
set -eu
mkdir -p /project/models/stt /project/models/tts /project/models/llm /project/models/kroko
chown -R 1000:{models_gid} /project/models || true
chmod -R ug+rwX /project/models || true
find /project/models -type d -exec chmod 2775 {{}} + 2>/dev/null || true
echo "models permissions fixed"
"""
        output = client.containers.run(
            "alpine:latest",
            command=["sh", "-c", script],
            volumes={host_project_path: {"bind": "/project", "mode": "rw"}},
            remove=True,
        )
        msg = (output.decode().strip() if output else "").strip()
        if msg:
            results["messages"].append(msg)
        results["success"] = True
        return results
    except Exception as e:
        results["errors"].append(f"models permission fix failed: {e}")
        return results


def _ensure_models_dir_ready(path: str) -> None:
    """Ensure a models directory exists and is writable (best-effort auto-remediation)."""
    def _is_writable_dir(dir_path: str) -> bool:
        if not os.path.isdir(dir_path):
            return False
        try:
            fd, tmp = tempfile.mkstemp(prefix=".model_write_test_", dir=dir_path)
            os.close(fd)
            os.remove(tmp)
            return True
        except Exception:
            return False

    if os.path.exists(path) and not os.path.isdir(path):
        raise HTTPException(
            status_code=409,
            detail=f"Models path exists but is not a directory: {path}. Remove or rename it and retry.",
        )

    if os.path.isdir(path) and _is_writable_dir(path):
        return

    try:
        os.makedirs(path, exist_ok=True)
    except PermissionError:
        pass

    if _is_writable_dir(path):
        return

    fix = _attempt_fix_models_permissions()
    if not fix.get("success"):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Permission denied writing models directory ({path}). "
                f"Run: sudo ./preflight.sh --apply-fixes"
            ),
        )
    if not _is_writable_dir(path):
        raise HTTPException(
            status_code=403,
            detail=(
                f"Permission denied writing models directory ({path}) after attempted auto-fix. "
                f"Run: sudo ./preflight.sh --apply-fixes"
            ),
        )


def _url_content_length(url: str) -> Optional[int]:
    """Return Content-Length for `url` (best-effort), or None when unavailable."""
    try:
        return model_transfer(url) or None
    except Exception:
        return None
    return None


def _sha256_file(path: str) -> str:
    """Compute SHA256 of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_sha256_sidecar(path: str, sha256_hex: str) -> None:
    """Write a `.sha256` sidecar for a downloaded artifact."""
    atomic_write_text(f"{path}.sha256", f"{sha256_hex}  {os.path.basename(path)}\n")


GGUF_MAGIC = b"GGUF"


def _validate_gguf_magic(path: str) -> bool:
    """Check that a .gguf file starts with the GGUF magic bytes."""
    try:
        with open(path, "rb") as f:
            header = f.read(4)
        return header == GGUF_MAGIC
    except Exception:
        return False


def _is_within_directory(base_dir: str, candidate_path: str) -> bool:
    """Return True when `candidate_path` resolves under `base_dir`."""
    base = os.path.abspath(base_dir)
    cand = os.path.abspath(candidate_path)
    return cand == base or cand.startswith(base + os.sep)


_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_filename(name: str, *, default: str = "download") -> str:
    """
    Sanitize a user/catlog-provided label into a filename-ish token.

    This is used only for temporary download filenames (not final paths).
    """
    raw = (name or "").strip()
    raw = _FILENAME_SAFE_RE.sub("_", raw)
    raw = raw.strip("._-")
    return raw or default


def _safe_join_under_dir(base_dir: str, rel_path: str) -> str:
    """Join `rel_path` under `base_dir`, blocking absolute/.. traversal."""
    rel = (rel_path or "").strip()
    if not rel:
        raise RuntimeError("Unsafe path: empty relative path")
    pp = PurePosixPath(rel)
    if pp.is_absolute() or ".." in pp.parts:
        raise RuntimeError(f"Unsafe path: {rel_path}")
    out_path = os.path.join(base_dir, *pp.parts)
    if not _is_within_directory(base_dir, out_path):
        raise RuntimeError(f"Unsafe path: {rel_path}")
    return out_path


def _safe_extract_zip(zip_path: str, dest_dir: str) -> List[str]:
    """
    Safely extract a zip into dest_dir using a staging dir and then move
    the extracted top-level entries into dest_dir.
    """
    staging = tempfile.mkdtemp(prefix=".extract_", dir=dest_dir)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            safe_members: List[str] = []
            for info in zf.infolist():
                name = info.filename
                if not name:
                    continue
                pp = PurePosixPath(name)
                if pp.is_absolute() or ".." in pp.parts:
                    raise RuntimeError(f"Unsafe zip member path: {name}")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise RuntimeError(f"Unsafe zip member (symlink): {name}")
                out_path = os.path.join(staging, *pp.parts)
                if not _is_within_directory(staging, out_path):
                    raise RuntimeError(f"Unsafe zip extraction path: {name}")
                safe_members.append(name)

            zf.extractall(staging, members=safe_members)

        moved: List[str] = []
        for entry in os.listdir(staging):
            src = os.path.join(staging, entry)
            dst = os.path.join(dest_dir, entry)
            if os.path.exists(dst):
                if os.path.isdir(dst) and not os.path.islink(dst):
                    shutil.rmtree(dst)
                else:
                    os.remove(dst)
            shutil.move(src, dst)
            moved.append(entry)
        return moved
    finally:
        try:
            shutil.rmtree(staging)
        except Exception:
            pass


def _safe_extract_tar(tar_path: str, dest_dir: str) -> List[str]:
    """
    Safely extract a tar into dest_dir using a staging dir and then move
    the extracted top-level entries into dest_dir.
    """
    staging = tempfile.mkdtemp(prefix=".extract_", dir=dest_dir)
    try:
        with tarfile.open(tar_path, "r:*") as tf:
            safe_members: list = []
            for member in tf.getmembers():
                name = member.name
                if not name:
                    continue
                pp = PurePosixPath(name)
                if pp.is_absolute() or ".." in pp.parts:
                    raise RuntimeError(f"Unsafe tar member path: {name}")
                if member.issym() or member.islnk():
                    raise RuntimeError(f"Unsafe tar member (link): {name}")
                if not (member.isfile() or member.isdir()):
                    raise RuntimeError(f"Unsafe tar member type: {name}")
                out_path = os.path.join(staging, *pp.parts)
                if not _is_within_directory(staging, out_path):
                    raise RuntimeError(f"Unsafe tar extraction path: {name}")
                safe_members.append(member)

            tf.extractall(staging, members=safe_members)

        moved: List[str] = []
        for entry in os.listdir(staging):
            src = os.path.join(staging, entry)
            dst = os.path.join(dest_dir, entry)
            if os.path.exists(dst):
                if os.path.isdir(dst) and not os.path.islink(dst):
                    shutil.rmtree(dst)
                else:
                    os.remove(dst)
            shutil.move(src, dst)
            moved.append(entry)
        return moved
    finally:
        try:
            shutil.rmtree(staging)
        except Exception:
            pass


@dataclass
class DownloadJob:
    id: str
    kind: str
    created_at: float = field(default_factory=time.time)
    running: bool = True
    completed: bool = False
    error: Optional[str] = None
    finished_at: Optional[float] = None
    output: List[str] = field(default_factory=list)
    progress: Dict[str, Any] = field(
        default_factory=lambda: {
            "bytes_downloaded": 0,
            "total_bytes": 0,
            "percent": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "start_time": None,
            "current_file": "",
        }
    )


_download_jobs: Dict[str, DownloadJob] = {}
_download_jobs_lock = threading.Lock()
_latest_download_job_id: Optional[str] = None


def _create_download_job(kind: str, *, current_file: str = "") -> DownloadJob:
    """Create and register a new in-memory download job."""
    global _latest_download_job_id
    job_id = str(uuid.uuid4())
    job = DownloadJob(id=job_id, kind=kind)
    job.progress["start_time"] = time.time()
    job.progress["current_file"] = current_file
    with _download_jobs_lock:
        _download_jobs[job_id] = job
        _latest_download_job_id = job_id
        if len(_download_jobs) > 25:
            oldest = sorted(_download_jobs.values(), key=lambda j: j.created_at)[:-25]
            for j in oldest:
                _download_jobs.pop(j.id, None)
    return job


def _get_download_job(job_id: Optional[str]) -> Optional[DownloadJob]:
    """Return the requested job, or the most recent job if `job_id` is None."""
    with _download_jobs_lock:
        if job_id:
            return _download_jobs.get(job_id)
        if _latest_download_job_id:
            return _download_jobs.get(_latest_download_job_id)
        return None


def _job_output(job_id: str, line: str) -> None:
    """Append a log line to a download job (trims to a fixed buffer)."""
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job:
            return
        job.output.append(str(line))
        if len(job.output) > 200:
            job.output = job.output[-200:]


def _job_set_progress(job_id: str, **updates: Any) -> None:
    """Update progress fields for an in-flight download job."""
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job:
            return
        job.progress.update(updates)


def _job_finish(job_id: str, *, completed: bool, error: Optional[str] = None) -> None:
    """Mark a download job as finished (success or error)."""
    with _download_jobs_lock:
        job = _download_jobs.get(job_id)
        if not job:
            return
        job.running = False
        job.completed = bool(completed)
        job.error = error
        job.finished_at = time.time()


def setup_host_symlink() -> dict:
    """Create /app/project symlink on host for Docker path resolution.
    
    The admin_ui container uses PROJECT_ROOT=/app/project internally.
    When docker-compose runs from inside the container, the docker daemon
    (on the host) resolves paths like /app/project/models on the HOST.
    This symlink ensures the host's /app/project points to the actual project.
    """
    results = {"success": True, "messages": [], "errors": []}
    
    try:
        client = docker.from_env()
        
        # Create symlink on host: /app/project -> actual project path
        # We detect the actual host path from the admin_ui container's mount
        admin_container = client.containers.get("admin_ui")
        mounts = admin_container.attrs.get("Mounts", [])
        
        # Find the mount for /app/project
        host_project_path = None
        for mount in mounts:
            if mount.get("Destination") == "/app/project":
                host_project_path = mount.get("Source")
                break
        
        if host_project_path:
            # Run alpine container to create symlink on host
            symlink_script = f'''
                mkdir -p /app 2>/dev/null || true
                if [ -L /app/project ]; then
                    # Symlink exists, check if pointing to correct path
                    CURRENT=$(readlink /app/project)
                    if [ "$CURRENT" = "{host_project_path}" ]; then
                        echo "Symlink already correct"
                        exit 0
                    fi
                fi
                rm -rf /app/project 2>/dev/null || true
                ln -sfn {host_project_path} /app/project
                echo "Created symlink /app/project -> {host_project_path}"
            '''
            output = client.containers.run(
                "alpine:latest",
                command=["sh", "-c", symlink_script],
                volumes={"/app": {"bind": "/app", "mode": "rw"}},
                remove=True,
            )
            results["messages"].append(output.decode().strip() if output else "Symlink setup complete")
        else:
            results["messages"].append("Could not detect host project path from mounts")
            
    except Exception:
        logger.exception("Host symlink setup failed")
        results["errors"].append("Host symlink setup failed. Check Admin UI container logs.")
    
    return results


def _prepare_shared_media(directory: str, gid: Optional[int]) -> None:
    """Preserve host access unless a shared group can be established."""
    os.makedirs(directory, mode=0o771, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        if gid is None:
            # The installer owns host identity. Never assume Admin's GID is Asterisk's.
            return
        if os.fstat(fd).st_gid != gid:
            os.fchown(fd, -1, gid)
        if os.fstat(fd).st_gid != gid:
            raise PermissionError("Asterisk media group mismatch")
        os.fchmod(fd, 0o2770)
    finally:
        os.close(fd)


def setup_media_paths() -> dict:
    """Setup media directories and symlink for Asterisk playback.
    
    Mirrors the setup_media_paths() function from install.sh to ensure
    the wizard provides the same out-of-box experience.
    """
    results = {
        "success": True,
        "messages": [],
        "errors": []
    }
    
    # First, ensure host symlink exists for Docker path resolution
    symlink_result = setup_host_symlink()
    results["messages"].extend(symlink_result.get("messages", []))
    results["errors"].extend(symlink_result.get("errors", []))
    
    # Path inside container (mounted from host)
    container_media_dir = "/mnt/asterisk_media/ai-generated"
    # Path on host (PROJECT_ROOT is mounted from host)
    host_media_dir = os.path.join(PROJECT_ROOT, "asterisk_media", "ai-generated")
    
    # Match the shared Asterisk group without widening existing permissions.
    try:
        configured = str(dotenv_values(ENV_PATH).get("ASTERISK_GID") or os.getenv("ASTERISK_GID") or "").strip()
        gid = int(configured) if configured.isdecimal() and 0 < int(configured) < 2**32 - 1 else None
        for directory in (os.path.dirname(host_media_dir), host_media_dir):
            _prepare_shared_media(directory, gid)
        if gid is None:
            results["messages"].append("Asterisk group unknown. Existing permissions preserved. Check host preflight.")
        results["messages"].append(f"Created media directory: {host_media_dir}")
    except Exception:
        logger.exception("Media directory creation failed")
        results["errors"].append("Failed to create media directory. Check permissions and Admin UI container logs.")
        results["success"] = False
    
    # 2. Try to create symlink on host via docker exec on host system
    # This runs a privileged command to create the symlink
    try:
        # Check if we can access docker socket
        client = docker.from_env()
        
        # Get the actual host path for PROJECT_ROOT
        # The symlink should be: /var/lib/asterisk/sounds/ai-generated -> {PROJECT_ROOT}/asterisk_media/ai-generated
        # We need to detect the actual host path
        
        # Run a command on host to create the symlink
        # Using alpine image with host volume mounts
        symlink_script = f'''
            mkdir -p /mnt/asterisk_media/ai-generated 2>/dev/null || true
            if [ -L /var/lib/asterisk/sounds/ai-generated ] || [ -e /var/lib/asterisk/sounds/ai-generated ]; then
                rm -rf /var/lib/asterisk/sounds/ai-generated 2>/dev/null || true
            fi
            ln -sfn /mnt/asterisk_media/ai-generated /var/lib/asterisk/sounds/ai-generated 2>/dev/null || true
            if [ -d /var/lib/asterisk/sounds/ai-generated ]; then
                echo "SUCCESS: Symlink created"
            else
                echo "FALLBACK: Creating alternative symlink"
                # Try alternative path if /mnt/asterisk_media doesn't exist
                PROJ_MEDIA="{PROJECT_ROOT}/asterisk_media/ai-generated"
                if [ -d "$PROJ_MEDIA" ]; then
                    ln -sfn "$PROJ_MEDIA" /var/lib/asterisk/sounds/ai-generated 2>/dev/null || true
                fi
            fi
        '''
        
        # Run on host via privileged container
        container = client.containers.run(
            "alpine:latest",
            command=["sh", "-c", symlink_script],
            volumes={
                "/var/lib/asterisk/sounds": {"bind": "/var/lib/asterisk/sounds", "mode": "rw"},
                "/mnt/asterisk_media": {"bind": "/mnt/asterisk_media", "mode": "rw"},
                PROJECT_ROOT: {"bind": PROJECT_ROOT, "mode": "rw"},
            },
            remove=True,
            detach=False,
        )
        output = container.decode() if isinstance(container, bytes) else str(container)
        results["messages"].append(f"Symlink setup: {output.strip()}")
        
    except docker.errors.ImageNotFound:
        results["messages"].append("Alpine image not found, will pull on next attempt")
        try:
            client.images.pull("alpine:latest")
            results["messages"].append("Pulled alpine image")
        except:
            results["errors"].append("Could not pull alpine image for symlink setup")
    except Exception:
        logger.exception("Media symlink setup failed")
        # Symlink creation failed, provide manual instructions without raw errors.
        results["messages"].append("Auto symlink setup skipped. Check Admin UI container logs.")
        results["messages"].append(
            "Manual setup required: Run on host:\n"
            f"  sudo ln -sfn {PROJECT_ROOT}/asterisk_media/ai-generated /var/lib/asterisk/sounds/ai-generated"
        )
    
    return results


@router.post("/init-env")
async def init_env():
    """Initialize .env from .env.example on first wizard step.
    
    Called when user clicks Next from step 1 (provider selection).
    This ensures .env exists with default values before proceeding.
    """
    created = ensure_env_file()
    return {"created": created, "env_path": ENV_PATH}


_WIZARD_CREDENTIALS = {
    "asterisk_password": ARI_PASSWORD_ENV,
    "openai_key": "OPENAI_API_KEY",
    "groq_key": "GROQ_API_KEY",
    "deepgram_key": "DEEPGRAM_API_KEY",
    "google_key": "GOOGLE_API_KEY",
    "elevenlabs_key": "ELEVENLABS_API_KEY",
    "xai_key": "XAI_API_KEY",
    "cartesia_key": "CARTESIA_API_KEY",
    "kroko_api_key": "KROKO_API_KEY",
    "kokoro_api_key": "KOKORO_API_KEY",
}


def _wizard_ari_port(bindings, raw):
    """Resolve the port with dotenv ordering, keeping private sources out of the response."""
    from dotenv.variables import Variable, parse_variables
    from api.config import _credential_env_references
    from services.secret_keys import is_secret_env_value

    if "${" in (raw or ""):
        private_names = _credential_env_references()
        values = dict(os.environ)
        for name, literal in bindings:
            if literal is None:
                values[name] = None
                continue
            parts = []
            for atom in parse_variables(literal):
                if isinstance(atom, Variable) and is_secret_env_value(atom.name, values.get(atom.name), private_names):
                    parts.append("<private>")
                else:
                    parts.append(atom.resolve(values))
            values[name] = "".join(parts)
        raw = values.get("ASTERISK_ARI_PORT")
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except (TypeError, ValueError):
        pass
    raise HTTPException(422, "ASTERISK_ARI_PORT must resolve to a port from 1 through 65535.")


@router.get("/load-config")
async def load_existing_config():
    """Load existing configuration from .env file.
    
    Used to pre-populate wizard fields if config already exists.
    """
    from dotenv.main import DotEnv

    config = {}
    env_values = {}
    if os.path.exists(ENV_PATH):
        bindings = list(DotEnv(ENV_PATH, interpolate=False).parse())
        env_values = dict(bindings)
        port = _wizard_ari_port(bindings, env_values.get("ASTERISK_ARI_PORT", "8088"))
        config = {
            "asterisk_host": env_values.get("ASTERISK_HOST", "127.0.0.1"),
            "asterisk_username": env_values.get("ASTERISK_ARI_USERNAME", ""),
            "asterisk_port": port,
            "asterisk_scheme": env_values.get("ASTERISK_ARI_SCHEME", "http"),
            # App name is YAML-owned (asterisk.app_name). Keep env fallbacks for legacy setups only.
            "asterisk_app": (
                env_values.get("ASTERISK_APP_NAME")
                or env_values.get("ASTERISK_ARI_APP")
                or "asterisk-ai-voice-agent"
            ),
            "elevenlabs_agent_id": env_values.get("ELEVENLABS_AGENT_ID", ""),
            "local_stt_backend": env_values.get("LOCAL_STT_BACKEND", "vosk"),
            "local_tts_backend": env_values.get("LOCAL_TTS_BACKEND", "piper"),
            "kroko_embedded": _parse_optional_bool(env_values.get("KROKO_EMBEDDED")) is True,
            "kokoro_mode": (env_values.get("KOKORO_MODE", "local") or "local").strip().lower(),
            "kokoro_voice": env_values.get("KOKORO_VOICE", "af_heart"),
            "kokoro_api_base_url": env_values.get("KOKORO_API_BASE_URL", ""),
            "local_llm_model": "",
        }
    
    from services.onboarding import effective_config, handoff, status
    try:
        yaml_config = await asyncio.to_thread(effective_config)
        config["asterisk_app"] = (yaml_config.get("asterisk") or {}).get("app_name") or config.get("asterisk_app", "asterisk-ai-voice-agent")
        config["ai_name"] = env_values.get("AI_NAME") or "Asterisk Agent"
        config["ai_role"] = env_values.get("AI_ROLE") or "Helpful Assistant"
        config["greeting"] = env_values.get("GREETING") or "Hello, how can I help you today?"
        target = str(yaml_config.get("active_pipeline") or yaml_config.get("default_provider") or "openai_realtime")
        if target == "local_hybrid" or target.startswith("local_hybrid_"):
            config["provider"] = "local_hybrid"
            config["hybrid_llm_provider"] = "groq" if target.endswith("_groq") else "ollama" if target.endswith("_ollama") else "openai"
        else:
            config["provider"] = target
        transport = yaml_config.get("audio_transport", "audiosocket")
        config["audio_transport"] = transport
        config["deployment_topology"] = "same_host" if await is_local_ari(config.get("asterisk_host") or "127.0.0.1") else "remote"
        media = yaml_config.get("audiosocket" if transport == "audiosocket" else "external_media") or {}
        advertise_key = "AUDIOSOCKET_ADVERTISE_HOST" if transport == "audiosocket" else "EXTERNAL_MEDIA_ADVERTISE_HOST"
        config["media_advertise_host"] = env_values.get(advertise_key) or media.get("advertise_host") or ""
        allowed = (yaml_config.get("external_media") or {}).get("allowed_remote_hosts") or []
        config["asterisk_server_ip"] = allowed[0] if len(allowed) == 1 and allowed[0] not in {"127.0.0.1", "::1"} else ""
        config["asterisk_ssl_verify"] = _parse_optional_bool(env_values.get("ASTERISK_ARI_SSL_VERIFY")) is not False
        from services.onboarding import active_agents
        rows = await asyncio.to_thread(active_agents)
        selected = next((row for row in rows if row.get("is_default")), None)
        if selected and selected.get("greeting"):
            config["greeting"] = selected["greeting"]
        config["onboarding"] = await asyncio.to_thread(status)
        config["handoff"] = await asyncio.to_thread(handoff, yaml_config)
    except Exception:
        logger.exception("Could not load effective setup configuration")
        raise HTTPException(503, "Could not load saved settings. Check config/data permissions and retry before saving.")
    config.update({field: {"set": bool(env_values.get(name))} for field, name in _WIZARD_CREDENTIALS.items()})
    return config


@router.get("/engine-status")
async def get_engine_status():
    """Check if ai-engine container is running.
    
    Used in wizard completion step to determine if user needs
    to start the engine (first time) or if it's already running.
    """
    try:
        client = docker.from_env()
        try:
            container = client.containers.get("ai_engine")
            return {
                "running": container.status == "running",
                "status": container.status,
                "exists": True
            }
        except docker.errors.NotFound:
            return {
                "running": False,
                "status": "not_found",
                "exists": False
            }
    except Exception as e:
        return {
            "running": False,
            "status": "error",
            "exists": False,
            "error": str(e)
        }


async def _probe_engine_readiness() -> dict:
    from api.system import _configured_ai_engine_health_port
    port = await asyncio.to_thread(_configured_ai_engine_health_port)
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"http://127.0.0.1:{port}/ready")
            data = response.json()
        return {
            "reachable": True,
            "ready": response.status_code == 200 and data.get("ready") is True,
            **{key: data.get(key) is True for key in ("ari_connected", "transport_ok", "provider_ok", "pipeline_ok")},
        }
    except Exception:
        return {"reachable": False, "ready": False, "ari_connected": False, "transport_ok": False, "provider_ok": False, "pipeline_ok": False}


@router.get("/readiness")
async def setup_readiness():
    from services.onboarding import effective_config, handoff
    try:
        config = await asyncio.to_thread(effective_config)
        result = await asyncio.to_thread(handoff, config or {})
    except ValueError:
        raise HTTPException(400, "Invalid setup configuration. Check the Stasis application name and default Agent identifier in configuration and Agents.") from None
    result["checks"] = await _probe_engine_readiness()
    result["checks"]["agent_resolved"] = bool(result["agent_slug"])
    result["ready_for_test"] = result["checks"]["ready"] and result["checks"]["agent_resolved"]
    return result


class TestCallConfirmation(BaseModel):
    greeting_heard: bool
    two_way_audio: bool
    clean_hangup: bool
    history_checked: bool


@router.post("/complete")
async def complete_setup(confirmation: TestCallConfirmation):
    """Record explicit operator acceptance; a health probe cannot hear a call."""
    from api.config import _CONFIG_UPDATE_LOCK
    from services.onboarding import read_state, write_state
    if not all(confirmation.model_dump().values()):
        raise HTTPException(400, "Confirm the greeting, two-way audio, hangup and Call History before completing setup")
    before = await asyncio.to_thread(read_state)
    if before.get("stage") not in {"configuration_saved", "verified"}:
        raise HTTPException(409, "Save setup successfully before recording a verified call")
    result = await setup_readiness()
    if not result["ready_for_test"]:
        raise HTTPException(409, "Readiness checks are incomplete. Resolve them and retry.")
    def complete():
        with _CONFIG_UPDATE_LOCK:
            if read_state() != before:
                raise HTTPException(409, "Setup changed during verification. Refresh and check again.")
            write_state("verified")
    await asyncio.to_thread(complete)
    return {"status": "success", "stage": "verified"}


@router.post("/setup-media-paths")
async def setup_media_paths_endpoint():
    """Setup media directories and symlinks for Asterisk audio playback.
    
    This endpoint ensures the AI Engine can write audio files that Asterisk
    can read for playback. Creates directories and symlinks as needed.
    """
    result = setup_media_paths()
    return result


@router.post("/start-engine")
async def start_engine(action: str = "start"):
    """Start, restart, or rebuild the ai-engine container.
    
    Args:
        action: "start" (default), "restart", or "rebuild"
    
    Uses docker compose (installed in container) to manage containers.
    Returns detailed progress and error information.
    """
    import subprocess
    import shutil
    from settings import PROJECT_ROOT
    
    print(f"DEBUG: AI Engine action={action} from PROJECT_ROOT={PROJECT_ROOT}")
    
    # Setup media paths first
    media_setup = setup_media_paths()
    
    steps = []
    
    def add_step(name: str, status: str, message: str = ""):
        steps.append({"name": name, "status": status, "message": message})
        print(f"DEBUG: Step '{name}': {status} - {message}")
    
    try:
        # Step 1: Check Docker availability
        docker_bin = shutil.which("docker")
        if not docker_bin:
            add_step("check_docker", "error", "docker binary not found in PATH")
            return {
                "success": False,
                "action": "error",
                "message": "docker binary not found in PATH",
                "steps": steps,
                "media_setup": media_setup,
            }

        add_step("check_docker", "running", "Checking Docker availability...")
        result = subprocess.run(
            [docker_bin, "compose", "version"],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode != 0:
            add_step("check_docker", "error", "Docker Compose not available")
            return {
                "success": False,
                "action": "error",
                "message": "Docker Compose not available in container",
                "steps": steps,
                "media_setup": media_setup
            }
        add_step("check_docker", "complete", f"Docker Compose available")
        
        # Step 2: Check current container status
        add_step("check_container", "running", "Checking container status...")
        client = docker.from_env()
        container_exists = False
        try:
            container = client.containers.get("ai_engine")
            container_exists = True
            add_step("check_container", "complete", f"Container exists, status: {container.status}")
        except docker.errors.NotFound:
            add_step("check_container", "complete", "Container does not exist")
        
        # Step 3: Build before recreation; the runner mounts the checkout at its
        # host path so Compose's relative bind mounts resolve on the Docker host.
        from api.system import (
            _compose_service_command,
            _compose_operation_binding,
            _run_updater_ephemeral,
        )
        binding = _compose_operation_binding("ai_engine")
        host_root = binding["host_root"]
        needs_build = action == "rebuild" or not container_exists
        if needs_build:
            add_step("build", "running", "Building AI Engine image (this may take 1-2 minutes)...")
            code, output = await asyncio.to_thread(
                _run_updater_ephemeral,
                host_root,
                env={"PROJECT_ROOT": host_root},
                command=_compose_service_command(
                    "ai_engine", build=True, build_only=True, no_cache=action == "rebuild", binding=binding,
                ),
                timeout_sec=300,
            )
            if code != 0:
                add_step("build", "error", output[:500] or "Build failed")
                return {
                    "success": False, "action": "error",
                    "message": f"Failed to build AI Engine: {output[:200]}",
                    "steps": steps, "stdout": output, "stderr": "",
                    "media_setup": media_setup,
                }
            add_step("build", "complete", "Image built successfully")

        step = "restart" if action == "restart" else "start"
        add_step(step, "running", "Starting AI Engine container...")
        code, output = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_compose_service_command(
                "ai_engine", build=False, recreate=container_exists, binding=binding,
            ),
            timeout_sec=60,
        )
        if code != 0:
            add_step(step, "error", output[:500] or "Unknown error")
            return {
                "success": False, "action": "error",
                "message": f"Failed to start AI Engine: {output[:200]}",
                "steps": steps, "stdout": output, "stderr": "",
                "media_setup": media_setup,
            }
        add_step(step, "complete", "Container started")

        # Step 5: Wait for health check
        add_step("health_check", "running", "Waiting for AI Engine to be ready...")
        import httpx
        
        for attempt in range(30):
            health_data = await _probe_engine_readiness()
            if health_data["ready"]:
                add_step("health_check", "complete", "Engine readiness checks passed; place a test call next")
                return {
                    "success": True, "started": True, "ready": True, "action": action,
                    "message": "AI Engine started and readiness checks passed",
                    "steps": steps, "health": health_data, "media_setup": media_setup,
                }
            await asyncio.sleep(1)
        add_step("health_check", "warning", "Engine start requested, but readiness checks have not passed. Check status and retry readiness.")
        return {
            "success": False, "started": True, "ready": False, "action": action,
            "message": "Engine start requested; readiness timed out. Check ARI, media and provider status below.",
            "steps": steps, "media_setup": media_setup,
        }

    except subprocess.TimeoutExpired:
        add_step("timeout", "error", "Operation timed out. Check container logs.")
        return {
            "success": False,
            "action": "timeout",
            "message": f"Operation timed out. Check container logs.",
            "steps": steps,
            "media_setup": media_setup
        }
    except HTTPException:
        # Verified binding refusals already contain the safe reason and host guidance.
        raise
    except Exception:
        logger.exception("Engine startup failed")
        message = "Engine startup failed. Check Admin UI container logs and retry."
        add_step("error", "error", message)
        return {
            "success": False,
            "action": "error",
            "message": message,
            "steps": steps,
            "media_setup": media_setup
        }

# ============== Local AI Server Setup ==============

# Model catalog - now imported from models_catalog.py for multi-language support
# Use get_full_catalog() to get the complete catalog with all language models


@router.get("/local/available-models")
async def get_available_models(language: Optional[str] = None):
    """Return catalog of available models with system recommendations.
    
    Args:
        language: Optional language code to filter models (e.g., 'en-US', 'fr-FR')
    """
    import psutil
    import subprocess
    
    # Get system info for recommendations
    ram_gb = psutil.virtual_memory().total // (1024**3)
    cpu_cores = psutil.cpu_count() or 1

    gpu_detected = _detect_gpu_from_env_or_runtime()
    
    # Get the full catalog or filtered by language
    if language:
        full_catalog = get_models_by_language(language)
        # Add LLM models (language-independent)
        full_catalog["llm"] = LLM_MODELS
    else:
        full_catalog = get_full_catalog()

    # Merge in user-added custom models when the toggle is on. They appear
    # in the same lists as catalog entries with source="user" so the UI
    # can badge them appropriately.
    full_catalog = _merge_custom_models(full_catalog)

    # Add recommendation flags based on system
    catalog = {}
    for category, models in full_catalog.items():
        catalog[category] = []
        for model in models:
            model_copy = model.copy()
            # Mark as system-recommended based on RAM + basic CPU/GPU heuristics.
            recommended_ram = int(model.get("recommended_ram_gb", 0) or 0)
            meets_ram = ram_gb >= recommended_ram

            system_recommended = False
            if category == "llm":
                model_id = model.get("id")
                if model_id == "qwen25_1_5b":
                    # Best CPU voice model: fast inference, reliable tool calling
                    system_recommended = meets_ram and cpu_cores >= 4
                elif model_id == "tinyllama":
                    system_recommended = meets_ram and cpu_cores >= 2
                elif model_id == "phi3_mini":
                    system_recommended = meets_ram and cpu_cores >= 4 and gpu_detected
                elif model_id == "llama32_3b":
                    system_recommended = meets_ram and (gpu_detected or cpu_cores >= 6)
                elif model_id == "mistral_7b_instruct":
                    system_recommended = meets_ram and (gpu_detected or cpu_cores >= 12)
                elif model_id == "llama3_8b_instruct":
                    system_recommended = meets_ram and (gpu_detected or cpu_cores >= 16)
                else:
                    system_recommended = bool(model.get("recommended")) and meets_ram
            else:
                system_recommended = bool(model.get("recommended")) and meets_ram

            if system_recommended:
                model_copy["system_recommended"] = True
            catalog[category].append(model_copy)
    
    return {
        "catalog": catalog,
        "system_ram_gb": ram_gb,
        "system_cpu_cores": cpu_cores,
        "system_gpu_detected": gpu_detected,
        "languages": get_available_languages(),
        "language_names": LANGUAGE_NAMES,
        "region_names": REGION_NAMES
    }


@router.get("/local/available-languages")
async def get_languages():
    """Return list of all available languages for STT and TTS models."""
    return {
        "languages": get_available_languages(),
        "language_names": LANGUAGE_NAMES,
        "region_names": REGION_NAMES
    }


@router.get("/local/detect-tier")
async def detect_local_tier():
    """Detect system tier for local AI models based on CPU/RAM/GPU."""
    import subprocess
    from settings import PROJECT_ROOT
    
    try:
        # Get system info
        import psutil
        cpu_count = psutil.cpu_count()
        ram_gb = psutil.virtual_memory().total // (1024**3)
        
        gpu_detected = _detect_gpu_from_env_or_runtime()
        
        # Determine tier
        if gpu_detected:
            if ram_gb >= 32 and cpu_count >= 8:
                tier = "HEAVY_GPU"
            elif ram_gb >= 16 and cpu_count >= 4:
                tier = "MEDIUM_GPU"
            else:
                tier = "LIGHT_CPU"
        else:
            if ram_gb >= 32 and cpu_count >= 16:
                tier = "HEAVY_CPU"
            elif ram_gb >= 16 and cpu_count >= 8:
                tier = "MEDIUM_CPU"
            elif ram_gb >= 8 and cpu_count >= 4:
                tier = "LIGHT_CPU"
            else:
                tier = "LIGHT_CPU"
        
        # Tier descriptions
        tier_info = {
            "LIGHT_CPU": {
                "models": "TinyLlama 1.1B + Vosk Small + Piper Medium",
                "performance": "25-40 seconds per turn",
                "download_size": "~1.5 GB"
            },
            "MEDIUM_CPU": {
                "models": "Phi-3-mini 3.8B + Vosk 0.22 + Kokoro",
                "performance": "15-25 seconds per turn",
                "download_size": "~3.5 GB"
            },
            "HEAVY_CPU": {
                "models": "Qwen 2.5-3B + Vosk 0.22 + Kokoro",
                "performance": "12-20 seconds per turn",
                "download_size": "~4.5 GB"
            },
            "MEDIUM_GPU": {
                "models": "Qwen 2.5-3B + Faster-Whisper Base + Kokoro (GPU)",
                "performance": "3-6 seconds per turn",
                "download_size": "~4.5 GB"
            },
            "HEAVY_GPU": {
                "models": "Qwen 2.5-7B + Faster-Whisper Base + Kokoro (GPU)",
                "performance": "4-8 seconds per turn",
                "download_size": "~7 GB"
            }
        }
        
        return {
            "cpu_cores": cpu_count,
            "ram_gb": ram_gb,
            "gpu_detected": gpu_detected,
            "tier": tier,
            "tier_info": tier_info.get(tier, {})
        }
    except Exception as e:
        return {"error": str(e)}


@router.post("/local/download-models")
async def download_local_models(tier: str = "auto"):
    """Start model download in background. Returns immediately."""
    import subprocess
    from settings import PROJECT_ROOT
    
    try:
        ok, warn_or_err = _disk_preflight(os.path.join(PROJECT_ROOT, "models"))
        if not ok:
            return {"status": "error", "message": warn_or_err}

        job = _create_download_job("script", current_file="scripts/model_setup.sh")

        # Run model_setup.sh with --assume-yes
        cmd = ["bash", "scripts/model_setup.sh", "--assume-yes"]
        if tier != "auto":
            cmd.extend(["--tier", tier])
        
        def run_download():
            try:
                process = subprocess.Popen(
                    cmd,
                    cwd=PROJECT_ROOT,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1
                )

                for line in iter(process.stdout.readline, ''):
                    if line:
                        _job_output(job.id, line.strip())
                
                process.wait()
                if process.returncode != 0:
                    _job_finish(job.id, completed=False, error=f"Download failed with code {process.returncode}")
                else:
                    _job_finish(job.id, completed=True)
            except Exception as e:
                _job_finish(job.id, completed=False, error=str(e))
        
        # Start download thread
        thread = threading.Thread(target=run_download, daemon=True)
        thread.start()
        
        return {
            "status": "started",
            "message": "Model download started. This may take several minutes.",
            "job_id": job.id,
            "disk_warning": warn_or_err if warn_or_err and warn_or_err.startswith("Low disk space") else None,
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


@router.get("/local/download-progress")
async def get_download_progress(job_id: Optional[str] = None):
    """Get current download progress and output."""
    job = _get_download_job(job_id)
    if not job:
        return {
            "job_id": None,
            "running": False,
            "completed": False,
            "error": None,
            "output": [],
            "bytes_downloaded": 0,
            "total_bytes": 0,
            "percent": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "current_file": "",
        }

    return {
        "job_id": job.id,
        "running": job.running,
        "completed": job.completed,
        "error": job.error,
        "output": job.output[-20:] if job.output else [],  # Last 20 lines
        # Detailed progress info
        "bytes_downloaded": job.progress.get("bytes_downloaded", 0),
        "total_bytes": job.progress.get("total_bytes", 0),
        "percent": job.progress.get("percent", 0),
        "speed_bps": job.progress.get("speed_bps", 0),
        "eta_seconds": job.progress.get("eta_seconds"),
        "current_file": job.progress.get("current_file", "")
    }


class SingleModelDownload(BaseModel):
    model_id: str
    type: str  # stt, tts, llm
    download_url: str
    model_path: Optional[str] = None
    config_url: Optional[str] = None  # For TTS models that need JSON config
    voice_files: Optional[Dict[str, str]] = None  # For Kokoro TTS voice files
    vocoder_url: Optional[str] = None  # For Matcha TTS vocoder
    expected_sha256: Optional[str] = None  # Optional integrity check


@router.post("/local/download-model")
async def download_single_model(request: SingleModelDownload):
    """Download a single model from the catalog."""
    from settings import PROJECT_ROOT

    # Determine target directory based on type
    # Special case: Kroko embedded models go to models/kroko/
    is_kroko_embedded = request.model_id and request.model_id.startswith("kroko_") and request.model_id != "kroko_cloud"
    
    if is_kroko_embedded:
        target_dir = os.path.join(PROJECT_ROOT, "models", "kroko")
    elif request.type == "stt":
        target_dir = os.path.join(PROJECT_ROOT, "models", "stt")
    elif request.type == "tts":
        target_dir = os.path.join(PROJECT_ROOT, "models", "tts")
    elif request.type == "llm":
        target_dir = os.path.join(PROJECT_ROOT, "models", "llm")
    else:
        return {"status": "error", "message": f"Invalid model type: {request.type}"}
    
    # Ensure target directory exists
    _ensure_models_dir_ready(target_dir)

    try:
        download_path = urlsplit(request.download_url).path
    except ValueError:
        return {"status": "error", "message": "Invalid download URL"}
    url_lower = download_path.lower()
    is_archive_guess = any(x in url_lower for x in (".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar"))
    content_len = await asyncio.to_thread(_url_content_length, request.download_url) or 0
    required = content_len * (3 if is_archive_guess else 2)
    ok, warn_or_err = _disk_preflight(target_dir, required_bytes=required)
    if not ok:
        return {"status": "error", "message": warn_or_err}

    job = _create_download_job("single", current_file=request.model_id)
    
    def download_worker():
        try:
            import json

            _job_output(job.id, f"📥 Starting download: {request.model_id}")

            
            # Determine file extension
            if '.zip' in url_lower:
                ext = '.zip'
                is_archive = True
            elif '.tar.gz' in url_lower or '.tgz' in url_lower:
                ext = '.tar.gz'
                is_archive = True
            elif '.tar.bz2' in url_lower:
                ext = '.tar.bz2'
                is_archive = True
            elif '.tar' in url_lower:
                ext = '.tar'
                is_archive = True
            else:
                # Single file (e.g., ONNX model)
                ext = os.path.splitext(download_path)[1] or ''
                is_archive = False
            
            # Download to temp file (sanitize label to avoid path traversal in filenames)
            temp_label = _safe_filename(request.model_id, default="model")
            temp_file = os.path.join(target_dir, f".{temp_label}.{uuid.uuid4().hex}.download{ext}.part")
            start_time = time.time()
            last_update_time = start_time
            
            def progress_hook(block_num, block_size, total_size):
                nonlocal last_update_time
                
                bytes_downloaded = block_num * block_size
                current_time = time.time()
                elapsed = current_time - start_time
                
                if total_size > 0:
                    percent = min(100, (bytes_downloaded * 100) // total_size)
                    speed_bps = bytes_downloaded / elapsed if elapsed > 0 else 0
                    remaining_bytes = total_size - bytes_downloaded
                    eta_seconds = remaining_bytes / speed_bps if speed_bps > 0 else None
                    
                    _job_set_progress(
                        job.id,
                        bytes_downloaded=bytes_downloaded,
                        total_bytes=total_size,
                        percent=percent,
                        speed_bps=int(speed_bps),
                        eta_seconds=int(eta_seconds) if eta_seconds else None,
                        current_file=request.model_id,
                    )
                    
                    # Update output every 2 seconds
                    if current_time - last_update_time >= 2:
                        last_update_time = current_time
                        mb_done = bytes_downloaded / (1024 * 1024)
                        mb_total = total_size / (1024 * 1024)
                        speed_mbps = speed_bps / (1024 * 1024)
                        eta_str = f"{int(eta_seconds // 60)}m {int(eta_seconds % 60)}s" if eta_seconds else "calculating..."
                        _job_output(job.id, f"   {mb_done:.1f}/{mb_total:.1f} MB ({percent}%) - {speed_mbps:.2f} MB/s - ETA: {eta_str}")
            
            with open(temp_file, "xb") as output:
                model_transfer(request.download_url, output, progress_hook)
            _job_set_progress(job.id, percent=100)
            _job_output(job.id, "✅ Download complete, verifying checksum...")

            sha = _sha256_file(temp_file)
            if request.expected_sha256 and sha.lower() != request.expected_sha256.lower():
                raise RuntimeError(f"SHA256 mismatch: expected={request.expected_sha256} got={sha}")
            
            if is_archive:
                # Extract archive
                _job_output(job.id, "📦 Extracting archive safely...")
                if ext == '.zip':
                    moved = _safe_extract_zip(temp_file, target_dir)
                elif ext in ['.tar.gz', '.tar', '.tgz', '.tar.bz2']:
                    moved = _safe_extract_tar(temp_file, target_dir)
                else:
                    moved = []

                root_folder = moved[0] if moved else None
                if root_folder:
                    meta_path = os.path.join(target_dir, root_folder, ".download.json")
                    atomic_write_text(
                        meta_path,
                        json.dumps(
                            {
                                "source_url": request.download_url.split("?", 1)[0],
                                "archive_sha256": sha,
                                "downloaded_at": int(time.time()),
                            },
                            indent=2,
                            sort_keys=False,
                        )
                        + "\n",
                    )
                    _job_output(job.id, f"✅ Extracted to {target_dir}/{root_folder}")
                else:
                    _job_output(job.id, f"✅ Extracted to {target_dir}")
                
                # Clean up archive file after extraction
                os.remove(temp_file)
                _job_output(job.id, "🧹 Cleaned up archive file")

                # Download vocoder for Matcha TTS models
                if request.vocoder_url and request.type == "tts":
                    # Security: only allow https:// URLs for vocoder downloads
                    if not request.vocoder_url.startswith("https://"):
                        _job_output(job.id, "⚠️ Vocoder URL rejected (invalid scheme)")
                    else:
                        vocoder_dir = os.path.join(target_dir, root_folder) if root_folder else target_dir
                        vocoder_filename = _safe_filename(os.path.basename(urlsplit(request.vocoder_url).path), default="vocoder")
                        vocoder_dest = os.path.join(vocoder_dir, vocoder_filename)
                        _job_output(job.id, f"📥 Downloading vocoder: {vocoder_filename}...")
                        try:
                            tmp_voc = vocoder_dest + f".{uuid.uuid4().hex}.part"
                            with open(tmp_voc, "xb") as output:
                                model_transfer(request.vocoder_url, output)
                            voc_sha = _sha256_file(tmp_voc)
                            shutil.move(tmp_voc, vocoder_dest)
                            _write_sha256_sidecar(vocoder_dest, voc_sha)
                            _job_output(job.id, f"✅ Vocoder saved to {vocoder_dest}")
                        except Exception as voc_err:
                            _job_output(job.id, f"❌ Vocoder download failed: {voc_err}")
                            _job_output(job.id, "⚠️ Matcha TTS may not work without vocoder")
            else:
                # Single file - rename to model_path or keep original name
                # Special handling for Kokoro which uses a directory structure
                if request.model_id == "kokoro_82m":
                    kokoro_dir = os.path.join(target_dir, "kokoro")
                    os.makedirs(kokoro_dir, exist_ok=True)
                    final_path = os.path.join(kokoro_dir, "kokoro-v1_0.pth")
                elif request.model_path:
                    final_path = _safe_join_under_dir(target_dir, request.model_path)
                else:
                    final_path = os.path.join(target_dir, _safe_filename(os.path.basename(download_path), default="model"))
                
                os.makedirs(os.path.dirname(final_path), exist_ok=True)
                shutil.move(temp_file, final_path)

                # Validate GGUF magic bytes for LLM models to catch truncated/corrupt downloads
                if final_path.endswith(".gguf") and not _validate_gguf_magic(final_path):
                    try:
                        os.remove(final_path)
                    except Exception:
                        pass
                    raise RuntimeError(
                        f"GGUF validation failed: {os.path.basename(final_path)} does not have valid GGUF magic header. "
                        "The file may be corrupt or truncated. Please retry the download."
                    )

                _write_sha256_sidecar(final_path, sha)
                _job_output(job.id, f"✅ Saved to {final_path} (sha256={sha[:12]}...)")
                
                # Download config file for TTS models (e.g., Piper .onnx.json)
                if request.config_url and request.type == "tts":
                    # For Kokoro, config goes in the model directory; for Piper, next to .onnx
                    if request.model_id == "kokoro_82m":
                        kokoro_dir = os.path.dirname(final_path)
                        config_dest = os.path.join(kokoro_dir, "config.json")
                    else:
                        config_dest = final_path + ".json"
                    _job_output(job.id, f"📥 Downloading config file...")
                    try:
                        tmp_cfg = config_dest + f".{uuid.uuid4().hex}.part"
                        with open(tmp_cfg, "xb") as output:
                            model_transfer(request.config_url, output)
                        cfg_sha = _sha256_file(tmp_cfg)
                        shutil.move(tmp_cfg, config_dest)
                        _write_sha256_sidecar(config_dest, cfg_sha)
                        _job_output(job.id, f"✅ Config saved to {config_dest}")
                    except Exception as config_err:
                        _job_output(job.id, f"⚠️ Config download failed: {config_err}")
                
                # Download voice files for Kokoro TTS
                if request.voice_files and request.type == "tts":
                    kokoro_dir = os.path.dirname(final_path)
                    voices_dir = os.path.join(kokoro_dir, "voices")
                    os.makedirs(voices_dir, exist_ok=True)
                    _job_output(job.id, f"📥 Downloading voice files...")
                    for voice_name, voice_url in request.voice_files.items():
                        try:
                            safe_voice = _safe_filename(voice_name, default="voice")
                            voice_dest = os.path.join(voices_dir, f"{safe_voice}.pt")
                            tmp_voice = voice_dest + f".{uuid.uuid4().hex}.part"
                            with open(tmp_voice, "xb") as output:
                                model_transfer(voice_url, output)
                            v_sha = _sha256_file(tmp_voice)
                            shutil.move(tmp_voice, voice_dest)
                            _write_sha256_sidecar(voice_dest, v_sha)
                            _job_output(job.id, f"✅ Voice '{voice_name}' saved")
                        except Exception as voice_err:
                            _job_output(job.id, f"⚠️ Voice '{voice_name}' download failed: {voice_err}")

            _job_finish(job.id, completed=True)
            _job_output(job.id, f"🎉 Model {request.model_id} installed successfully!")
            
        except Exception as e:
            _job_finish(job.id, completed=False, error=str(e))
            _job_output(job.id, f"❌ Error: {str(e)}")
            # Clean up partial download on error
            try:
                if "temp_file" in locals() and os.path.exists(temp_file):
                    os.remove(temp_file)
            except Exception:
                pass
    
    # Start download thread
    thread = threading.Thread(target=download_worker, daemon=True)
    thread.start()
    
    return {
        "status": "started",
        "message": f"Downloading {request.model_id}...",
        "job_id": job.id,
        "disk_warning": warn_or_err if warn_or_err and warn_or_err.startswith("Low disk space") else None,
    }


class ModelSelection(BaseModel):
    stt: str  # backend name (e.g., "vosk")
    llm: str  # model id (e.g., "phi-3-mini")
    tts: str  # backend name (e.g., "piper")
    language: Optional[str] = "en-US"
    kroko_embedded: Optional[bool] = False
    kroko_api_key: Optional[str] = None
    kokoro_mode: Optional[str] = "local"
    kokoro_voice: Optional[str] = "af_heart"
    kokoro_api_base_url: Optional[str] = None
    kokoro_api_key: Optional[str] = None
    # Silero TTS
    silero_speaker: Optional[str] = "xenia"
    silero_language: Optional[str] = "ru"
    # Local Hybrid support: download/apply only STT/TTS (skip LLM model download/config)
    skip_llm_download: Optional[bool] = False
    # New fields for exact model selection
    stt_model_id: Optional[str] = None  # exact model id (e.g., "vosk_en_us_small")
    tts_model_id: Optional[str] = None  # exact model id (e.g., "piper_en_us_lessac_medium")
    # Optional: custom LLM GGUF URL download (advanced)
    llm_download_url: Optional[str] = None
    llm_model_path: Optional[str] = None  # optional filename under models/llm/
    llm_name: Optional[str] = None  # optional display name for logs


@router.post("/local/download-selected-models")
async def download_selected_models(selection: ModelSelection):
    """Download user-selected models from the catalog."""
    from settings import PROJECT_ROOT

    # Ensure base models directory exists and is writable before starting downloads.
    _ensure_models_dir_ready(os.path.join(PROJECT_ROOT, "models"))
    _ensure_models_dir_ready(os.path.join(PROJECT_ROOT, "models", "stt"))
    _ensure_models_dir_ready(os.path.join(PROJECT_ROOT, "models", "tts"))
    _ensure_models_dir_ready(os.path.join(PROJECT_ROOT, "models", "llm"))
    _ensure_models_dir_ready(os.path.join(PROJECT_ROOT, "models", "kroko"))

    # Get full catalog
    catalog = get_full_catalog()
    
    # Find appropriate model - prefer exact model_id, fallback to backend+language
    def find_stt_model(backend: str, language: str, model_id: str = None):
        """Find the best STT model. Prefers exact model_id match."""
        # First try exact model ID match
        if model_id:
            for model in catalog["stt"]:
                if model.get("id") == model_id:
                    return model
        # Fallback to backend + language match
        for model in catalog["stt"]:
            if model.get("backend") == backend and model.get("language") == language:
                return model
        # Fallback to English if language not available
        for model in catalog["stt"]:
            if model.get("backend") == backend and model.get("language") == "en-US":
                return model
        # Final fallback to any model with that backend
        for model in catalog["stt"]:
            if model.get("backend") == backend:
                return model
        return None
    
    def find_tts_model(backend: str, language: str, model_id: str = None):
        """Find the best TTS model. Prefers exact model_id match."""
        # First try exact model ID match
        if model_id:
            for model in catalog["tts"]:
                if model.get("id") == model_id:
                    return model
        # Fallback to backend + language match
        for model in catalog["tts"]:
            if model.get("backend") == backend and model.get("language") == language:
                return model
        # Fallback to English if language not available
        for model in catalog["tts"]:
            if model.get("backend") == backend and model.get("language") == "en-US":
                return model
        # Final fallback to any model with that backend
        for model in catalog["tts"]:
            if model.get("backend") == backend:
                return model
        return None
    
    # Get model info from catalog - prefer exact model_id if provided
    stt_model = find_stt_model(selection.stt, selection.language, selection.stt_model_id)
    skip_llm_download = bool(selection.skip_llm_download)
    llm_model = None if skip_llm_download else next((m for m in catalog["llm"] if m.get("id") == selection.llm), None)
    tts_model = find_tts_model(selection.tts, selection.language, selection.tts_model_id)

    # Support custom GGUF LLM downloads (Wizard advanced path)
    if not skip_llm_download and selection.llm == "custom_gguf_url":
        url = (selection.llm_download_url or "").strip()
        if not url:
            return {"status": "error", "message": "Custom LLM selected but llm_download_url is empty"}
        filename = (selection.llm_model_path or "").strip()
        if not filename:
            filename = os.path.basename(url.split("?", 1)[0])
        # Require a simple filename to avoid path traversal under models/llm
        pp = PurePosixPath(filename)
        if pp.name != filename or pp.is_absolute() or ".." in pp.parts:
            return {
                "status": "error",
                "message": "Custom LLM filename must be a simple filename (no directories, no '..')",
            }
        if not filename.lower().endswith(".gguf"):
            return {"status": "error", "message": "Custom LLM filename must end with .gguf"}
        llm_model = {
            "id": "custom_gguf_url",
            "name": selection.llm_name or filename,
            "download_url": url,
            "model_path": filename,
            "size_mb": 0,
            "size_display": "Custom",
        }

    if not stt_model:
        return {"status": "error", "message": f"Unknown STT model: {selection.stt}"}
    if not skip_llm_download and not llm_model:
        return {"status": "error", "message": f"Unknown LLM model: {selection.llm}"}
    if not tts_model:
        return {"status": "error", "message": f"Unknown TTS model: {selection.tts}"}

    kokoro_mode = (selection.kokoro_mode or "local").lower()
    skip_kokoro_download = tts_model.get("backend") == "kokoro" and kokoro_mode in ("api", "hf")

    models_dir = os.path.join(PROJECT_ROOT, "models")
    _ensure_models_dir_ready(models_dir)

    # Disk preflight (best-effort: HEAD Content-Length). Archives need extra room for extraction.
    urls: List[Tuple[str, bool]] = []
    if stt_model.get("download_url"):
        stt_url = stt_model["download_url"]
        urls.append((stt_url, any(x in stt_url.lower() for x in (".zip", ".tar", ".tgz"))))
    if not skip_llm_download and llm_model and llm_model.get("download_url"):
        llm_url = llm_model["download_url"]
        urls.append((llm_url, False))
    if not skip_kokoro_download and tts_model.get("download_url"):
        tts_url = tts_model["download_url"]
        urls.append((tts_url, False))
    if not skip_kokoro_download and tts_model.get("config_url"):
        urls.append((tts_model["config_url"], False))
    if not skip_kokoro_download and tts_model.get("voice_files"):
        for _, voice_url in (tts_model.get("voice_files") or {}).items():
            urls.append((voice_url, False))

    required_bytes = 0
    for u, is_archive in urls:
        cl = await asyncio.to_thread(_url_content_length, u) or 0
        required_bytes += cl * (3 if is_archive else 2)

    ok, warn_or_err = _disk_preflight(models_dir, required_bytes=required_bytes)
    if not ok:
        return {"status": "error", "message": warn_or_err}

    job = _create_download_job("selected", current_file="models")
    _job_output(job.id, f"🌍 Selected language: {selection.language}")
    if skip_llm_download:
        _job_output(job.id, "ℹ️ Skipping LLM download (Local Hybrid mode)")

    def download_file(url: str, dest_path: str, label: str, expected_sha256: Optional[str] = None):
        """Download a file with progress reporting and write a sha256 sidecar."""
        tmp_path = dest_path + f".{uuid.uuid4().hex}.part"
        try:
            _job_output(job.id, f"⬇️ Downloading {label}...")
            _job_set_progress(job.id, current_file=label)

            os.makedirs(os.path.dirname(dest_path), exist_ok=True)

            start_time = time.time()
            last_update = start_time

            def report_progress(block_num, block_size, total_size):
                nonlocal last_update
                bytes_done = block_num * block_size
                if total_size > 0:
                    now = time.time()
                    percent = int(min(100, (bytes_done * 100) // total_size))
                    elapsed = max(0.001, now - start_time)
                    speed_bps = int(bytes_done / elapsed)
                    remaining = max(0, total_size - bytes_done)
                    eta = int(remaining / speed_bps) if speed_bps > 0 else None

                    _job_set_progress(
                        job.id,
                        bytes_downloaded=int(bytes_done),
                        total_bytes=int(total_size),
                        percent=percent,
                        speed_bps=speed_bps,
                        eta_seconds=eta,
                        current_file=label,
                    )

                    if now - last_update >= 2:
                        last_update = now
                        mb_done = bytes_done / (1024 * 1024)
                        mb_total = total_size / (1024 * 1024)
                        _job_output(job.id, f"   {label}: {mb_done:.1f}/{mb_total:.1f} MB ({percent}%)")

            with open(tmp_path, "xb") as output:
                model_transfer(url, output, report_progress)
            _job_output(job.id, "🔐 Verifying checksum...")
            sha = _sha256_file(tmp_path)
            if expected_sha256 and sha.lower() != expected_sha256.lower():
                raise RuntimeError(f"SHA256 mismatch: expected={expected_sha256} got={sha}")

            shutil.move(tmp_path, dest_path)
            _write_sha256_sidecar(dest_path, sha)
            _job_output(job.id, f"✅ {label} downloaded successfully")
            return True
        except Exception as e:
            _job_output(job.id, f"❌ Failed to download {label}: {e}")
            return False
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
    
    def run_downloads():
        success = True
        
        try:
            import json

            # Download STT model
            if stt_model.get("download_url"):
                stt_dir = os.path.join(models_dir, "stt")
                os.makedirs(stt_dir, exist_ok=True)
                
                if stt_model.get("backend") == "vosk":
                    # Vosk is a zip file
                    zip_path = os.path.join(stt_dir, "vosk-model.zip")
                    if download_file(stt_model["download_url"], zip_path, "Vosk STT Model", stt_model.get("sha256")):
                        _job_output(job.id, "📦 Extracting Vosk model safely...")
                        sha = _sha256_file(zip_path)
                        moved = _safe_extract_zip(zip_path, stt_dir)
                        root = moved[0] if moved else None
                        if root:
                            atomic_write_text(
                                os.path.join(stt_dir, root, ".download.json"),
                                json.dumps(
                                    {
                                        "source_url": stt_model["download_url"].split("?", 1)[0],
                                        "archive_sha256": sha,
                                        "downloaded_at": int(time.time()),
                                    },
                                    indent=2,
                                    sort_keys=False,
                                )
                                + "\n",
                            )
                        try:
                            os.remove(zip_path)
                        except Exception:
                            pass
                        try:
                            os.remove(zip_path + ".sha256")
                        except Exception:
                            pass
                        _job_output(job.id, "✅ Vosk model extracted")
                    else:
                        success = False
                elif stt_model.get("backend") == "sherpa":
                    # Sherpa is a tar.bz2 archive
                    archive_path = os.path.join(stt_dir, "sherpa-model.tar.bz2")
                    if download_file(stt_model["download_url"], archive_path, "Sherpa STT Model", stt_model.get("sha256")):
                        _job_output(job.id, "📦 Extracting Sherpa model safely...")
                        sha = _sha256_file(archive_path)
                        moved = _safe_extract_tar(archive_path, stt_dir)
                        root = moved[0] if moved else None
                        if root:
                            atomic_write_text(
                                os.path.join(stt_dir, root, ".download.json"),
                                json.dumps(
                                    {
                                        "source_url": stt_model["download_url"].split("?", 1)[0],
                                        "archive_sha256": sha,
                                        "downloaded_at": int(time.time()),
                                    },
                                    indent=2,
                                    sort_keys=False,
                                )
                                + "\n",
                            )
                        try:
                            os.remove(archive_path)
                        except Exception:
                            pass
                        try:
                            os.remove(archive_path + ".sha256")
                        except Exception:
                            pass
                        _job_output(job.id, "✅ Sherpa model extracted")
                    else:
                        success = False
                elif stt_model.get("backend") == "kroko" and stt_model.get("embedded"):
                    # Kroko embedded ONNX models go to models/kroko/
                    kroko_dir = os.path.join(models_dir, "kroko")
                    os.makedirs(kroko_dir, exist_ok=True)
                    dest = _safe_join_under_dir(kroko_dir, stt_model["model_path"])
                    if not download_file(stt_model["download_url"], dest, "Kroko Embedded STT Model", stt_model.get("sha256")):
                        success = False
                else:
                    # Single file model
                    dest = _safe_join_under_dir(stt_dir, stt_model["model_path"])
                    if not download_file(stt_model["download_url"], dest, "STT Model", stt_model.get("sha256")):
                        success = False
            else:
                _job_output(job.id, f"ℹ️ STT: {stt_model['name']} (no download needed)")
            
            # Download LLM model (optional for Local Hybrid mode)
            if not skip_llm_download and llm_model:
                if llm_model.get("download_url"):
                    llm_dir = os.path.join(models_dir, "llm")
                    os.makedirs(llm_dir, exist_ok=True)
                    dest = _safe_join_under_dir(llm_dir, llm_model["model_path"])
                    if not download_file(llm_model["download_url"], dest, "LLM Model", llm_model.get("sha256")):
                        success = False
                else:
                    _job_output(job.id, f"ℹ️ LLM: {llm_model['name']} (no download needed)")
            
            # Download TTS model
            if skip_kokoro_download:
                _job_output(
                    job.id,
                    f"ℹ️ TTS: {tts_model['name']} (no download needed for Kokoro mode={kokoro_mode})"
                )
            elif tts_model.get("download_url"):
                tts_dir = os.path.join(models_dir, "tts")
                os.makedirs(tts_dir, exist_ok=True)
                
                if tts_model.get("backend") == "kokoro":
                    # Kokoro has multiple files: model, config, and voice files
                    kokoro_dir = os.path.join(tts_dir, "kokoro")
                    os.makedirs(kokoro_dir, exist_ok=True)
                    voices_dir = os.path.join(kokoro_dir, "voices")
                    os.makedirs(voices_dir, exist_ok=True)
                    
                    # Download main model
                    model_dest = os.path.join(kokoro_dir, "kokoro-v1_0.pth")
                    if not download_file(tts_model["download_url"], model_dest, "Kokoro TTS Model", tts_model.get("sha256")):
                        success = False
                    
                    # Download config
                    if tts_model.get("config_url"):
                        config_dest = os.path.join(kokoro_dir, "config.json")
                        download_file(tts_model["config_url"], config_dest, "Kokoro Config", tts_model.get("config_sha256"))
                    
                    # Download voice files
                    if tts_model.get("voice_files"):
                        for voice_name, voice_url in tts_model["voice_files"].items():
                            safe_voice = _safe_filename(voice_name, default="voice")
                            voice_dest = os.path.join(voices_dir, f"{safe_voice}.pt")
                            download_file(voice_url, voice_dest, f"Kokoro Voice: {voice_name}")
                else:
                    # Standard single-file TTS model (Piper)
                    dest = _safe_join_under_dir(tts_dir, tts_model["model_path"])
                    if not download_file(tts_model["download_url"], dest, "TTS Model", tts_model.get("sha256")):
                        success = False
                    
                    # Also download config file if present
                    if tts_model.get("config_url"):
                        config_dest = dest + ".json"
                        download_file(tts_model["config_url"], config_dest, "TTS Config", tts_model.get("config_sha256"))
            else:
                _job_output(job.id, f"ℹ️ TTS: {tts_model['name']} (no download needed)")
            
            # Update .env with selected models
            _job_output(job.id, "📝 Updating configuration...")
            env_updates = []
            
            # Persist backend selections (even if no download needed)
            resolved_stt_backend = (stt_model.get("backend") or selection.stt or "").lower()
            resolved_tts_backend = (tts_model.get("backend") or selection.tts or "").lower()
            env_updates.append(f"LOCAL_STT_BACKEND={resolved_stt_backend}")
            env_updates.append(f"LOCAL_TTS_BACKEND={resolved_tts_backend}")
            if skip_llm_download:
                env_updates.append("LOCAL_AI_MODE=minimal")
            else:
                env_updates.append("LOCAL_AI_MODE=full")

            # ── INCLUDE_* build-arg flags ──────────────────────────────────
            # Set the corresponding Docker build-arg flag so that a
            # subsequent `docker compose up --build` will include the
            # selected backend's Python package in the image.
            _BACKEND_TO_INCLUDE = {
                "faster_whisper": "INCLUDE_FASTER_WHISPER",
                "whisper_cpp":    "INCLUDE_WHISPER_CPP",
                "tone":           "INCLUDE_TONE",
                "melotts":        "INCLUDE_MELOTTS",
                "sherpa":         "INCLUDE_SHERPA",
                "vosk":           "INCLUDE_VOSK",
                "llama":          "INCLUDE_LLAMA",
                "piper":          "INCLUDE_PIPER",
                "kokoro":         "INCLUDE_KOKORO",
                "silero":         "INCLUDE_SILERO",
            }
            for backend_key, include_flag in _BACKEND_TO_INCLUDE.items():
                if resolved_stt_backend == backend_key or resolved_tts_backend == backend_key:
                    env_updates.append(f"{include_flag}=true")
            # Kroko embedded requires its own build flag
            if resolved_stt_backend == "kroko" and selection.kroko_embedded:
                env_updates.append("INCLUDE_KROKO_EMBEDDED=true")

            # Kroko toggle (embedded vs cloud)
            if (stt_model.get("backend") or selection.stt) == "kroko":
                env_updates.append(f"KROKO_EMBEDDED={'1' if selection.kroko_embedded else '0'}")
                env_updates.append(f"KROKO_LANGUAGE={selection.language or 'en-US'}")
                if not selection.kroko_embedded and selection.kroko_api_key:
                    env_updates.append(f"KROKO_API_KEY={selection.kroko_api_key}")
            
            # Set model paths
            if stt_model.get("model_path"):
                stt_backend = (stt_model.get("backend") or selection.stt or "").lower()
                if stt_backend == "sherpa":
                    stt_path = _safe_join_under_dir("/app/models/stt", stt_model["model_path"])
                    env_updates.append(f"SHERPA_MODEL_PATH={stt_path}")
                    env_updates.append(f"SHERPA_MODEL_TYPE={stt_model.get('model_type', 'online')}")
                elif stt_backend == "kroko":
                    if selection.kroko_embedded:
                        stt_path = _safe_join_under_dir("/app/models/kroko", stt_model["model_path"])
                        env_updates.append(f"KROKO_MODEL_PATH={stt_path}")
                elif stt_backend == "faster_whisper":
                    env_updates.append(f"FASTER_WHISPER_MODEL={stt_model['model_path']}")
                else:
                    stt_path = _safe_join_under_dir("/app/models/stt", stt_model["model_path"])
                    env_updates.append(f"LOCAL_STT_MODEL_PATH={stt_path}")
            
            if not skip_llm_download and llm_model and llm_model.get("model_path") and llm_model.get("download_url"):
                llm_path = _safe_join_under_dir("/app/models/llm", llm_model["model_path"])
                env_updates.append(f"LOCAL_LLM_MODEL_PATH={llm_path}")
            
            if tts_model.get("model_path"):
                tts_backend = (tts_model.get("backend") or selection.tts or "").lower()
                if tts_backend == "kokoro":
                    tts_path = _safe_join_under_dir("/app/models/tts", tts_model["model_path"])
                    env_updates.append(f"KOKORO_MODEL_PATH={tts_path}")
                elif tts_backend == "melotts":
                    env_updates.append(f"MELOTTS_VOICE={tts_model['model_path']}")
                elif tts_backend == "silero":
                    # Silero models auto-download via torch.hub; set speaker/language config
                    pass
                elif tts_model.get("download_url"):
                    tts_path = _safe_join_under_dir("/app/models/tts", tts_model["model_path"])
                    env_updates.append(f"LOCAL_TTS_MODEL_PATH={tts_path}")

            # Silero config: speaker + language + model_id
            if (tts_model.get("backend") or selection.tts) == "silero":
                _SILERO_MODEL_IDS = {"ru": "v3_1_ru", "en": "v3_en", "de": "v3_de", "es": "v3_es", "fr": "v3_fr", "ua": "v3_ua"}
                silero_speaker = tts_model.get("speaker") or selection.silero_speaker or "xenia"
                silero_lang = selection.silero_language or "ru"
                # Prefer catalog entry's model_id (authoritative), fall back to language lookup
                silero_model_id = tts_model.get("silero_model_id") or _SILERO_MODEL_IDS.get(silero_lang, "v3_1_ru")
                env_updates.append(f"SILERO_SPEAKER={silero_speaker}")
                env_updates.append(f"SILERO_LANGUAGE={silero_lang}")
                env_updates.append(f"SILERO_MODEL_ID={silero_model_id}")

            # Kokoro mode: local vs api/hf (no local files required)
            if (tts_model.get("backend") or selection.tts) == "kokoro":
                mode = kokoro_mode
                if mode not in ("local", "api", "hf"):
                    mode = "local"
                env_updates.append(f"KOKORO_MODE={mode}")
                env_updates.append(f"KOKORO_VOICE={selection.kokoro_voice or 'af_heart'}")
                if mode == "api":
                    if selection.kokoro_api_base_url:
                        env_updates.append(f"KOKORO_API_BASE_URL={selection.kokoro_api_base_url}")
                    if selection.kokoro_api_key:
                        env_updates.append(f"KOKORO_API_KEY={selection.kokoro_api_key}")
            
            # Write to .env
            if env_updates:
                env_path = os.path.join(PROJECT_ROOT, ".env")
                updates_dict = {}
                for update in env_updates:
                    if "=" not in update:
                        continue
                    k, v = update.split("=", 1)
                    updates_dict[k.strip()] = v.strip()

                upsert_env_vars(
                    env_path,
                    updates_dict,
                    header="Model selections from wizard",
                )
                
                _job_output(job.id, "✅ Configuration updated")
            
            if success:
                _job_output(job.id, "🎉 All models downloaded successfully!")
                _job_finish(job.id, completed=True)
            else:
                _job_finish(job.id, completed=False, error="Some downloads failed")
                
        except Exception as e:
            _job_finish(job.id, completed=False, error=str(e))
            _job_output(job.id, f"❌ Error: {e}")
    
    # Start download thread
    from services.config_actor import current_actor, run_as_actor
    thread = threading.Thread(target=run_as_actor, args=(current_actor(), run_downloads), daemon=True)
    thread.start()
    
    total_mb = (
        stt_model.get("size_mb", 0)
        + (0 if skip_llm_download or not llm_model else llm_model.get("size_mb", 0))
        + (0 if skip_kokoro_download else tts_model.get("size_mb", 0))
    )
    
    return {
        "status": "started",
        "message": f"Downloading {total_mb} MB of models...",
        "models": {
            "stt": stt_model["name"],
            "llm": None if skip_llm_download or not llm_model else llm_model["name"],
            "tts": tts_model["name"]
        },
        "job_id": job.id,
        "disk_warning": warn_or_err if warn_or_err and warn_or_err.startswith("Low disk space") else None,
    }


@router.get("/local/models-status")
async def check_models_status():
    """Check if required models are downloaded.
    
    Detects all supported STT/TTS backends:
    - STT: Vosk (vosk-model*), Sherpa-ONNX (sherpa*), Kroko (kroko*)
    - TTS: Piper (*.onnx), Kokoro (kokoro/voices/*.pt)
    - LLM: GGUF models (*.gguf)
    """
    from settings import PROJECT_ROOT
    import os
    
    models_dir = os.path.join(PROJECT_ROOT, "models")
    
    # STT models grouped by backend
    stt_backends = {
        "vosk": [],
        "sherpa": [],
        "kroko": []
    }
    
    # TTS models grouped by backend
    tts_backends = {
        "piper": [],
        "kokoro": []
    }
    
    # LLM models
    llm_models = []
    
    stt_dir = os.path.join(models_dir, "stt")
    llm_dir = os.path.join(models_dir, "llm")
    tts_dir = os.path.join(models_dir, "tts")
    
    # Scan STT models
    if os.path.exists(stt_dir):
        for item in os.listdir(stt_dir):
            item_path = os.path.join(stt_dir, item)
            if item.startswith("vosk-model") and os.path.isdir(item_path):
                stt_backends["vosk"].append(item)
            elif "sherpa" in item.lower() and os.path.isdir(item_path):
                stt_backends["sherpa"].append(item)
    
    # Check for Kroko models (separate directory)
    kroko_dir = os.path.join(models_dir, "kroko")
    if os.path.exists(kroko_dir):
        for item in os.listdir(kroko_dir):
            if item.endswith(".onnx") or item.endswith(".data"):
                stt_backends["kroko"].append(item)
    
    # Scan LLM models
    if os.path.exists(llm_dir):
        for item in os.listdir(llm_dir):
            if item.endswith(".gguf"):
                llm_models.append(item)
    
    # Scan TTS models
    if os.path.exists(tts_dir):
        for item in os.listdir(tts_dir):
            item_path = os.path.join(tts_dir, item)
            if item.endswith(".onnx"):
                tts_backends["piper"].append(item)
            elif item == "kokoro" and os.path.isdir(item_path):
                # Check for Kokoro voice files
                voices_dir = os.path.join(item_path, "voices")
                if os.path.exists(voices_dir):
                    for voice in os.listdir(voices_dir):
                        if voice.endswith(".pt"):
                            tts_backends["kokoro"].append(voice.replace(".pt", ""))
                # Also check for model files directly in kokoro dir
                if not tts_backends["kokoro"]:
                    # Fall back to checking for .pt files in kokoro dir
                    for f in os.listdir(item_path):
                        if f.endswith(".pt"):
                            tts_backends["kokoro"].append(f.replace(".pt", ""))
    
    # Compute ready state: at least one STT backend, one TTS backend, and LLM
    stt_ready = any(stt_backends.values())
    tts_ready = any(tts_backends.values())
    llm_ready = len(llm_models) > 0
    ready = stt_ready and tts_ready and llm_ready
    
    # Flatten for backward compatibility
    stt_models = (
        stt_backends["vosk"] + 
        [f"sherpa:{m}" for m in stt_backends["sherpa"]] +
        [f"kroko:{m}" for m in stt_backends["kroko"]]
    )
    tts_models = (
        tts_backends["piper"] +
        [f"kokoro:{v}" for v in tts_backends["kokoro"]]
    )
    
    return {
        "ready": ready,
        "stt_models": stt_models,
        "llm_models": llm_models,
        "tts_models": tts_models,
        # New detailed breakdown by backend
        "stt_backends": stt_backends,
        "tts_backends": tts_backends,
        "status": {
            "stt_ready": stt_ready,
            "llm_ready": llm_ready,
            "tts_ready": tts_ready
        }
    }


@router.post("/local/start-server")
async def start_local_ai_server():
    """Start the local-ai-server container.
    
    Also sets up media paths for audio playback to work correctly.
    Uses the updater-runner pattern (like system.py) so that compose bind mounts
    resolve correctly on the host filesystem — fixes AAVA-193/AAVA-200.
    
    If any INCLUDE_* flag in .env differs from the Dockerfile default (e.g.
    INCLUDE_FASTER_WHISPER=true when the default is false), we force a rebuild
    so the selected backend library is actually baked into the image.
    """
    from api.system import (
        _compose_service_command,
        _compose_operation_binding,
        _run_updater_ephemeral,
    )
    
    # Setup media paths first (same as start_engine)
    print("DEBUG: Setting up media paths for local AI server...")
    media_setup = setup_media_paths()
    print(f"DEBUG: Media setup result: {media_setup}")

    def _needs_rebuild() -> bool:
        """Check if any INCLUDE_* flag in .env differs from the CPU defaults,
        meaning the user selected a non-default backend that requires a rebuild."""
        from settings import PROJECT_ROOT as _pr
        from api.rebuild_jobs import _read_env_file, _is_truthy, BACKEND_BUILD_ARGS, _DEFAULT_INCLUDE_BASE, _DEFAULT_INCLUDE_GPU
        env_path = os.path.join(_pr, ".env")
        env = _read_env_file(env_path)
        gpu_available = _is_truthy(env.get("GPU_AVAILABLE"))
        defaults = _DEFAULT_INCLUDE_GPU if gpu_available else _DEFAULT_INCLUDE_BASE

        for backend, arg_name in BACKEND_BUILD_ARGS.items():
            raw = env.get(arg_name)
            if raw is None:
                continue
            enabled_in_env = _is_truthy(raw)
            default_val = bool(defaults.get(backend, False))
            if enabled_in_env != default_val:
                print(
                    f"DEBUG: Rebuild needed — {arg_name}={str(enabled_in_env).lower()} "
                    f"but default is {str(default_val).lower()}"
                )
                return True
        return False

    try:
        binding = _compose_operation_binding("local_ai_server")
        host_root = binding["host_root"]
        print(f"DEBUG: Using host project root: {host_root}")

        rebuild_required = _needs_rebuild()

        if rebuild_required:
            # Backend was changed — must rebuild to include new libraries
            print("DEBUG: Non-default INCLUDE_* flags detected, forcing build+up...")
            code, out = await asyncio.to_thread(
                _run_updater_ephemeral,
                host_root,
                env={"PROJECT_ROOT": host_root},
                command=_compose_service_command("local_ai_server", build=True, binding=binding),
                timeout_sec=1800,  # 30 min for GPU builds
            )
            if code == 0:
                return {
                    "success": True,
                    "message": "Local AI Server built and started (new backends installed).",
                    "media_setup": media_setup,
                    "building": True,
                }
            return {
                "success": False,
                "message": f"Failed to build/start local_ai_server: {(out or '').strip()[:800]}",
                "media_setup": media_setup,
                "building": True,
            }

        # Fast path: start without build if the image already exists.
        code, out = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_compose_service_command("local_ai_server", build=False, binding=binding),
            timeout_sec=120,
        )
        if code == 0:
            return {
                "success": True,
                "message": "Local AI Server started.",
                "media_setup": media_setup,
            }

        err = (out or "").strip()
        needs_build_markers = [
            "No such image",
            "pull access denied",
            "failed to solve",
            "unable to find image",
            "requires build",
        ]
        if any(m.lower() in err.lower() for m in needs_build_markers):
            # Slow path: build required
            print("DEBUG: Image needs build, starting build+up (this may take several minutes)...")
            code2, out2 = await asyncio.to_thread(
                _run_updater_ephemeral,
                host_root,
                env={"PROJECT_ROOT": host_root},
                command=_compose_service_command("local_ai_server", build=True, binding=binding),
                timeout_sec=1800,  # 30 min for GPU builds
            )
            if code2 == 0:
                return {
                    "success": True,
                    "message": "Local AI Server built and started.",
                    "media_setup": media_setup,
                    "building": True,
                }
            return {
                "success": False,
                "message": f"Failed to build/start local_ai_server: {(out2 or '').strip()[:800]}",
                "media_setup": media_setup,
                "building": True,
            }

        return {
            "success": False,
            "message": f"Failed to start local_ai_server: {err[:800] or 'Unknown error'}",
            "media_setup": media_setup,
        }
    except Exception as e:
        print(f"DEBUG: Error starting local_ai_server: {e}")
        return {"success": False, "message": str(e), "media_setup": media_setup}


@router.get("/local/server-logs")
async def get_local_server_logs():
    """Get local-ai-server container logs.
    
    Implements hybrid approach:
    1. If local_ai_server container exists and has logs -> return those
    2. If not, check for active aava-update-ephemeral-* build containers -> return build logs
    3. Fallback to log file if neither available
    """
    import subprocess
    import re
    
    def _get_updater_build_logs() -> Optional[List[str]]:
        """Get logs from any active aava-update-ephemeral-* container (build phase)."""
        try:
            # Find active updater containers
            ps_result = subprocess.run(
                ["docker", "ps", "--filter", "name=aava-update-ephemeral", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                timeout=5
            )
            containers = [c.strip() for c in ps_result.stdout.strip().split('\n') if c.strip()]
            if not containers:
                return None
            
            # Get logs from the most recent updater container
            container_name = containers[0]
            log_result = subprocess.run(
                ["docker", "logs", "--tail", "50", container_name],
                capture_output=True,
                text=True,
                timeout=10
            )
            raw_logs = (log_result.stdout or "") + (log_result.stderr or "")
            if not raw_logs.strip():
                return None
            
            # Parse Docker build output - extract meaningful progress lines
            lines = raw_logs.strip().split('\n')
            progress_lines = []
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                # Remove ANSI escape codes
                clean_line = re.sub(r'\x1b\[[0-9;]*m', '', line)
                # Match Docker build step patterns: "Step X/Y", "#XX [stage", buildx output
                if re.search(r'Step \d+/\d+|#\d+\s*\[|CACHED|Pulling|Downloading|Extracting', clean_line, re.IGNORECASE):
                    if len(clean_line) > 120:
                        clean_line = clean_line[:117] + "..."
                    progress_lines.append(clean_line)
                elif any(kw in clean_line for kw in ["Building", "Starting", "Created", "Successfully", "DONE", "Image", "Sending build"]):
                    if len(clean_line) > 120:
                        clean_line = clean_line[:117] + "..."
                    progress_lines.append(clean_line)
            
            # If filtering produced nothing, return last 15 raw lines as fallback
            if not progress_lines:
                fallback = [l.strip() for l in lines if l.strip()][-15:]
                return fallback if fallback else None
            
            return progress_lines[-20:]
        except Exception:
            return None
    
    try:
        # Primary: Get logs from local_ai_server container
        result = subprocess.run(
            ["docker", "logs", "--tail", "30", "local_ai_server"],
            capture_output=True,
            text=True,
            timeout=10
        )
        
        logs = result.stdout or result.stderr
        lines = logs.strip().split('\n') if logs else []
        
        # If container exists but has no logs yet, check for build progress
        if not lines or (len(lines) == 1 and not lines[0].strip()):
            build_logs = _get_updater_build_logs()
            if build_logs:
                return {
                    "logs": build_logs,
                    "ready": False,
                    "phase": "building"
                }
        
        # Check if server is ready by looking at ALL logs (not just tail)
        ready_result = subprocess.run(
            ["docker", "logs", "local_ai_server"],
            capture_output=True,
            text=True,
            timeout=10
        )
        all_logs = (ready_result.stdout or "") + (ready_result.stderr or "")
        
        # Check for ready indicators in full log history
        ready = "Enhanced Local AI Server started" in all_logs or \
                "All models loaded successfully" in all_logs or \
                "models loaded" in all_logs.lower()

        # Detect first-run HuggingFace model downloads so the frontend can extend
        # its polling timeout beyond the normal 2-minute window.
        _DOWNLOAD_MARKERS = ("Downloading ", "huggingface_hub", "from_pretrained", "fetching model")
        downloading = (not ready) and any(m.lower() in all_logs.lower() for m in _DOWNLOAD_MARKERS)

        return {
            "logs": lines[-20:],
            "ready": ready,
            "phase": "running" if ready else ("downloading" if downloading else "starting"),
            "downloading": downloading,
        }
    except subprocess.TimeoutExpired:
        return {"logs": [], "ready": False, "error": "Timeout getting logs"}
    except Exception as e:
        # Container doesn't exist - check if we're in build phase
        build_logs = _get_updater_build_logs()
        if build_logs:
            return {
                "logs": build_logs,
                "ready": False,
                "phase": "building"
            }
        
        # Fallback: check log file
        try:
            log_path = os.path.join(os.getenv("PROJECT_ROOT", "/app/project"), "logs", "local_ai_server_start.log")
            if os.path.exists(log_path):
                with open(log_path, "r") as f:
                    tail = f.read().splitlines()[-50:]
                return {"logs": tail[-20:], "ready": False, "phase": "unknown"}
        except Exception:
            pass
        return {"logs": [], "ready": False, "error": str(e)}


@router.get("/local/server-status")
async def get_local_server_status():
    """Check if local-ai-server is running and healthy."""
    import docker
    import websockets
    import json
    import asyncio
    
    try:
        client = docker.from_env()
        try:
            container = client.containers.get("local_ai_server")
            running = container.status == "running"
        except:
            running = False
        
        # Try health check
        healthy = False
        if running:
            try:
                ws_url = os.getenv("HEALTH_CHECK_LOCAL_AI_URL", "ws://127.0.0.1:8765")
                async with websockets.connect(ws_url, open_timeout=5, proxy=None) as ws:
                    auth_token = (os.getenv("LOCAL_WS_AUTH_TOKEN", "") or "").strip()
                    if auth_token:
                        await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                        raw = await asyncio.wait_for(ws.recv(), timeout=5)
                        auth_data = json.loads(raw)
                        if auth_data.get("type") != "auth_response" or auth_data.get("status") != "ok":
                            raise RuntimeError(f"Local AI auth failed: {auth_data}")

                    await ws.send(json.dumps({"type": "status"}))
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                    data = json.loads(raw)
                    healthy = data.get("type") == "status_response" and data.get("status") == "ok"
            except:
                pass
        
        return {
            "running": running,
            "healthy": healthy
        }
    except Exception as e:
        return {"running": False, "healthy": False, "error": str(e)}


class ModelSwitchRequest(BaseModel):
    stt_backend: Optional[str] = None  # vosk, sherpa, kroko
    stt_model_path: Optional[str] = None
    llm_model_path: Optional[str] = None
    tts_backend: Optional[str] = None  # piper, kokoro
    tts_model_path: Optional[str] = None
    kokoro_voice: Optional[str] = None


@router.post("/local/switch-model")
async def switch_local_model(request: ModelSwitchRequest):
    """Switch models on the running local-ai-server without restart.
    
    Sends a WebSocket message to the local AI server to switch models dynamically.
    Also updates .env for persistence across restarts.
    """
    import websockets
    import json
    from settings import PROJECT_ROOT
    
    # Build the switch request
    switch_data = {"type": "switch_model"}
    env_updates = []
    
    if request.stt_backend:
        switch_data["stt_backend"] = request.stt_backend
        env_updates.append(f"LOCAL_STT_BACKEND={request.stt_backend}")
    
    if request.stt_model_path:
        switch_data["stt_model_path"] = request.stt_model_path
        env_updates.append(f"LOCAL_STT_MODEL_PATH={request.stt_model_path}")
    
    if request.llm_model_path:
        switch_data["llm_model_path"] = request.llm_model_path
        env_updates.append(f"LOCAL_LLM_MODEL_PATH={request.llm_model_path}")
    
    if request.tts_backend:
        switch_data["tts_backend"] = request.tts_backend
        env_updates.append(f"LOCAL_TTS_BACKEND={request.tts_backend}")
    
    if request.tts_model_path:
        switch_data["tts_model_path"] = request.tts_model_path
        env_updates.append(f"LOCAL_TTS_MODEL_PATH={request.tts_model_path}")
    
    if request.kokoro_voice:
        switch_data["kokoro_voice"] = request.kokoro_voice
        env_updates.append(f"KOKORO_VOICE={request.kokoro_voice}")
    
    # Update .env for persistence
    if env_updates:
        try:
            env_path = os.path.join(PROJECT_ROOT, ".env")
            updates_dict = {}
            for update in env_updates:
                if "=" not in update:
                    continue
                k, v = update.split("=", 1)
                updates_dict[k.strip()] = v.strip()

            from services.config_actor import run_actor_io
            await run_actor_io(
                upsert_env_vars, env_path, updates_dict,
                header="Model switch from Dashboard",
            )
        except Exception as e:
            return {"success": False, "message": f"Failed to update .env: {e}"}
    
    # Send switch command to local AI server via WebSocket
    try:
        async with websockets.connect("ws://127.0.0.1:8765", ping_interval=None, proxy=None) as ws:
            auth_token = (os.getenv("LOCAL_WS_AUTH_TOKEN", "") or "").strip()
            if auth_token:
                await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                raw = await asyncio.wait_for(ws.recv(), timeout=5)
                auth_data = json.loads(raw)
                if auth_data.get("type") != "auth_response" or auth_data.get("status") != "ok":
                    raise RuntimeError(f"Local AI auth failed: {auth_data}")

            await ws.send(json.dumps(switch_data))
            response = await ws.recv()
            result = json.loads(response)
            
            if result.get("status") == "success":
                return {
                    "success": True,
                    "message": result.get("message", "Models switched successfully"),
                    "changed": result.get("changed", []),
                    "env_updated": env_updates
                }
            else:
                return {
                    "success": False,
                    "message": result.get("message", "Switch failed"),
                }
    except Exception as e:
        return {
            "success": False, 
            "message": f"Could not connect to local AI server: {e}. Restart the server for changes to take effect.",
            "env_updated": env_updates
        }


class ApiKeyValidation(BaseModel):
    provider: str
    api_key: Optional[str] = None
    agent_id: Optional[str] = None  # Required for ElevenLabs Conversational AI

class AsteriskConnection(BaseModel):
    host: str
    username: str
    password: Optional[str] = None
    port: int = 8088
    scheme: str = "http"
    ssl_verify: bool = True  # Set to False for self-signed certs or IP/hostname mismatches
    app: str = "asterisk-ai-voice-agent"

@router.post("/validate-key")
async def validate_api_key(validation: ApiKeyValidation):
    provider = validation.provider.lower()
    if provider not in {"openai", "groq", "deepgram", "google", "elevenlabs", "grok"}:
        return {"valid": False, "error": "Unknown provider"}
    credential = validation.api_key
    if credential is None:
        field = "xai_key" if provider == "grok" else f"{provider}_key"
        try:
            credential = dotenv_values(ENV_PATH).get(_WIZARD_CREDENTIALS[field])
        except (OSError, UnicodeError):
            return {"valid": False, "error": "Could not read provider configuration"}
    credential = (credential or "").strip()
    return await _validate_api_key(validation, credential)


async def _validate_api_key(validation: ApiKeyValidation, api_key: str):
    from services.checklist import note_verification
    provider = validation.provider.lower()
    response = None
    try:
        import httpx
        if not api_key:
            return {"valid": False, "error": "API key is empty"}
        

        
        async with httpx.AsyncClient() as client:
            if provider == "openai":
                response = await client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=10.0
                )
                if response.status_code == 200:
                    return {"valid": True, "message": "OpenAI API key is valid"}
                elif response.status_code == 401:
                    return {"valid": False, "error": "Invalid API key"}
                else:
                    return {"valid": False, "error": f"API error: HTTP {response.status_code}"}

            elif provider == "groq":
                response = await client.get(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=10.0
                )
                if response.status_code == 200:
                    return {"valid": True, "message": "Groq API key is valid"}
                elif response.status_code == 401:
                    return {"valid": False, "error": "Invalid API key"}
                else:
                    return {"valid": False, "error": f"API error: HTTP {response.status_code}"}
                    
            elif provider == "deepgram":
                response = await client.get(
                    "https://api.deepgram.com/v1/projects",
                    headers={"Authorization": f"Token {api_key}"},
                    timeout=10.0
                )
                if response.status_code == 200:
                    return {"valid": True, "message": "Deepgram API key is valid"}
                elif response.status_code == 401:
                    return {"valid": False, "error": "Invalid API key"}
                else:
                    return {"valid": False, "error": f"API error: HTTP {response.status_code}"}
                    
            elif provider == "google":
                response = await client.get(
                    GOOGLE_MODELS_URL,
                    headers={"x-goog-api-key": api_key},
                    timeout=10.0
                )
                if response.status_code == 200:
                    data = response.json()
                    models = data.get("models", [])
                    return build_google_key_validation_result(models)
                elif response.status_code in [400, 401]:
                    return {"valid": False, "error": "Invalid API key"}
                elif response.status_code == 403:
                    return {
                        "valid": False,
                        "error": "API key not authorized for this project",
                    }
                elif response.status_code == 429:
                    return {
                        "valid": True,
                        "message": (
                            "Google API key appears valid, but model discovery is currently "
                            "rate-limited. Setup will continue using the default Gemini Live model."
                        ),
                        "warning": (
                            "Google model discovery is rate-limited. Setup will continue using "
                            f"{GOOGLE_LIVE_DEFAULT_MODEL}; verify quota in AI Studio if calls fail."
                        ),
                        "selected_model": GOOGLE_LIVE_DEFAULT_MODEL,
                        "available_models": [],
                    }
                else:
                    return {"valid": False, "error": f"API error: HTTP {response.status_code}"}
            
            elif provider == "elevenlabs":
                # For ElevenLabs Conversational AI, validate using agent endpoint
                # Agent-scoped API keys don't have user_read permission
                if validation.agent_id:
                    try:
                        agent_id = service_id(validation.agent_id)
                    except ValueError:
                        return {"valid": False, "error": "Invalid ElevenLabs agent ID"}

                    # Set only the final path segment on the fixed provider origin.
                    endpoint = httpx.URL("https://api.elevenlabs.io").copy_with(
                        path="/v1/convai/agents/" + quote(agent_id, safe="")
                    )
                    response = await client.get(
                        endpoint,
                        headers={"xi-api-key": api_key},
                        follow_redirects=False,
                        timeout=10.0,
                    )
                    logger.info(f"ElevenLabs agent API response: {response.status_code}")
                    if response.status_code == 200:
                        agent_data = response.json()
                        agent_name = agent_data.get("name", "Unknown")
                        return {"valid": True, "message": f"ElevenLabs API key valid. Agent: {agent_name}"}
                    elif response.status_code == 401:
                        return {"valid": False, "error": "Invalid API key or missing permission to read the agent."}
                    elif response.status_code == 404:
                        return {"valid": False, "error": "Agent not found. Check your Agent ID."}
                    else:
                        return {"valid": False, "error": f"API error: HTTP {response.status_code}"}
                else:
                    # Fallback: try user endpoint (for full-access keys)
                    response = await client.get(
                        "https://api.elevenlabs.io/v1/user",
                        headers={"xi-api-key": api_key},
                        follow_redirects=False,
                        timeout=10.0
                    )
                    if response.status_code == 200:
                        return {"valid": True, "message": "ElevenLabs API key is valid"}
                    elif response.status_code == 401:
                        return {"valid": False, "error": "Invalid API key or missing permission. For an agent-scoped key, provide the Agent ID."}
                    else:
                        return {"valid": False, "error": f"API error: HTTP {response.status_code}"}

            elif provider == "grok":
                # xAI exposes an OpenAI-compatible /v1/models endpoint.
                # 200 = key valid; 403 with team_blocked usually means "no credits/license yet".
                response = await client.get(
                    "https://api.x.ai/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=10.0,
                )
                if response.status_code == 200:
                    return {"valid": True, "message": "xAI API key is valid"}
                if response.status_code == 401:
                    return {"valid": False, "error": "Invalid xAI API key"}
                if response.status_code == 403:
                    return {"valid": False, "error": "xAI rejected the key (403). Check team credits and licenses."}
                return {"valid": False, "error": f"API error: HTTP {response.status_code}"}

            else:
                return {"valid": False, "error": f"Unknown provider: {provider}"}
                
    except httpx.TimeoutException:
        return {"valid": False, "error": "Connection timeout"}
    except Exception:
        response = None
        return {"valid": False, "error": "Provider validation failed."}
    finally:
        if api_key:
            status = response.status_code if response is not None else None
            denied = status in (401, 403) or (provider == "google" and status == 400)
            observed = True if status == 200 else (False if denied else None)
            await note_verification(provider, api_key, observed)


@router.post("/validate-connection")
async def validate_asterisk_connection(conn: AsteriskConnection):
    """Test Asterisk ARI connection"""
    password = conn.password
    if password is None:
        password = saved_ari_password(
            dotenv_values(ENV_PATH), host=conn.host, port=conn.port, scheme=conn.scheme,
            username=conn.username, ssl_verify=conn.ssl_verify,
        )
    try:
        import httpx
        
        from services.admin_destinations import ari_base, service_get, ProviderValidationError

        response = await service_get(
            ari_base(conn.host, conn.port, conn.scheme), "/ari/asterisk/info",
            auth=(conn.username, password), timeout=5.0,
            verify=conn.ssl_verify if conn.scheme == "https" else True,
        )
        if response.status_code == 200:
            data = response.json()
            return {
                "valid": True,
                "message": f"Connected to Asterisk {data.get('system', {}).get('version', 'Unknown')}"
            }
        elif response.status_code == 401:
            return {"valid": False, "error": "Invalid username or password"}
        else:
            return {"valid": False, "error": f"Connection failed: HTTP {response.status_code}"}
    except ProviderValidationError:
        return {"valid": False, "error": "Check the service hostname, port and scheme. Public endpoints require verified HTTPS."}
    except httpx.ConnectError as e:
        logger.debug("ARI validation connect error", exc_info=True)
        error_str = str(e).lower()
        
        # Categorize SSL errors more precisely
        if "ssl" in error_str or "certificate" in error_str:
            # Certificate verification errors (only suggest unchecking if verify is ON)
            if conn.ssl_verify and ("certificate verify" in error_str or "certificate_verify" in error_str or "self-signed" in error_str or "hostname" in error_str):
                return {"valid": False, "error": "SSL certificate verification failed. Try unchecking 'Verify SSL Certificate' for self-signed certs or hostname mismatches."}
            # SSL protocol/handshake errors (server may not support HTTPS)
            elif "record layer" in error_str or "handshake" in error_str or "wrong version" in error_str:
                return {"valid": False, "error": f"SSL handshake failed. The server may not support HTTPS on port {conn.port}. Try using 'http' scheme or a different port."}
            # Generic SSL error - show details
            else:
                return {"valid": False, "error": "SSL error - check scheme, port, and certificate settings."}
        
        return {"valid": False, "error": f"Cannot connect to {conn.host}:{conn.port} - is Asterisk running and reachable?"}
    except httpx.TimeoutException:
        return {"valid": False, "error": f"Connection timeout to {conn.host}:{conn.port} - Check if the server is reachable and the port is correct."}
    except Exception as e:
        logger.debug("ARI validation failed", exc_info=True)
        error_str = str(e).lower()
        
        # Categorize SSL errors more precisely
        if "ssl" in error_str or "certificate" in error_str:
            if conn.ssl_verify and ("certificate verify" in error_str or "self-signed" in error_str):
                return {"valid": False, "error": "SSL certificate verification failed. Try unchecking 'Verify SSL Certificate'."}
            elif "record layer" in error_str or "handshake" in error_str:
                return {"valid": False, "error": "SSL handshake failed. The server may not support HTTPS on this port."}
            else:
                return {"valid": False, "error": "SSL error - check scheme, port, and certificate settings."}
        
        return {"valid": False, "error": "Connection failed - check host/port/scheme and credentials."}

@router.get("/status")
async def get_setup_status():
    """Distinguish a prepared environment from saved or existing operator setup."""
    from services.onboarding import status
    try:
        return await asyncio.to_thread(status)
    except Exception:
        logger.exception("Could not read onboarding state")
        raise HTTPException(503, "Could not read setup state. Check configuration/data permissions and retry.")


class SetupConfig(BaseModel):
    provider: str = "openai_realtime"
    asterisk_host: str
    asterisk_username: str
    asterisk_password: Optional[str] = None
    asterisk_port: int = 8088
    asterisk_scheme: str = "http"
    asterisk_app: str = "asterisk-ai-voice-agent"
    asterisk_server_ip: Optional[str] = None  # Required when asterisk_host is a hostname (for RTP security)
    asterisk_ssl_verify: bool = True  # Set to False to skip SSL certificate verification
    deployment_topology: Optional[Literal["same_host", "remote"]] = None
    audio_transport: Optional[Literal["audiosocket", "externalmedia", "websocket"]] = None
    media_advertise_host: Optional[str] = None
    openai_key: Optional[str] = None
    groq_key: Optional[str] = None
    deepgram_key: Optional[str] = None
    google_key: Optional[str] = None
    elevenlabs_key: Optional[str] = None
    elevenlabs_agent_id: Optional[str] = None
    cartesia_key: Optional[str] = None
    xai_key: Optional[str] = None
    greeting: str
    ai_name: str
    ai_role: str
    hybrid_llm_provider: Optional[str] = None
    local_stt_backend: Optional[str] = None
    local_stt_model: Optional[str] = None
    kroko_embedded: Optional[bool] = False
    kroko_api_key: Optional[str] = None
    local_tts_backend: Optional[str] = None
    local_tts_model: Optional[str] = None
    kokoro_mode: Optional[str] = "local"
    kokoro_voice: Optional[str] = "af_heart"
    kokoro_api_key: Optional[str] = None
    kokoro_api_base_url: Optional[str] = None
    silero_speaker: Optional[str] = "xenia"
    silero_language: Optional[str] = "ru"
    local_llm_model: Optional[str] = None
    local_llm_custom_url: Optional[str] = None
    local_llm_custom_filename: Optional[str] = None

# ... (keep existing endpoints) ...

def _validate_setup_provider_credentials(config: SetupConfig) -> None:
    """Validate only credentials owned by the selected setup target."""
    if config.provider == "openai_realtime" and not config.openai_key:
        raise HTTPException(status_code=400, detail="OpenAI API Key is required for OpenAI Realtime provider")
    if config.provider == "deepgram":
        if not config.deepgram_key:
            raise HTTPException(status_code=400, detail="Deepgram API Key is required for Deepgram provider")
    if config.provider == "google_live" and not config.google_key:
        raise HTTPException(status_code=400, detail="Google API Key is required for Google Live provider")
    # Local hybrid uses a cloud LLM (Groq/OpenAI) or Ollama
    if config.provider == "local_hybrid":
        llm_provider = (config.hybrid_llm_provider or "groq").lower()
        if llm_provider == "openai" and not config.openai_key:
            raise HTTPException(status_code=400, detail="OpenAI API Key is required for Local Hybrid pipeline when using OpenAI")
        if llm_provider == "groq" and not config.groq_key:
            raise HTTPException(status_code=400, detail="Groq API Key is required for Local Hybrid pipeline when using Groq")
    if config.provider == "elevenlabs_agent":
        if not config.elevenlabs_key:
            raise HTTPException(status_code=400, detail="ElevenLabs API Key is required for ElevenLabs Conversational provider")
        if not config.elevenlabs_agent_id:
            raise HTTPException(status_code=400, detail="ElevenLabs Agent ID is required for ElevenLabs Conversational provider")
    if config.provider == "grok" and not config.xai_key:
        raise HTTPException(status_code=400, detail="xAI API Key is required for Grok Voice Agent provider")


def _check_wizard_credentials(config: SetupConfig) -> dict:
    saved = dotenv_values(ENV_PATH)
    if config.asterisk_password is None:
        saved_ari_password(saved, host=config.asterisk_host, port=config.asterisk_port,
                           scheme=config.asterisk_scheme, username=config.asterisk_username,
                           ssl_verify=config.asterisk_ssl_verify)
    effective = {field: saved.get(name) for field, name in _WIZARD_CREDENTIALS.items()
                 if getattr(config, field) is None}
    _validate_setup_provider_credentials(config.model_copy(update=effective))
    return saved


@router.post("/save")
async def save_setup_config(config: SetupConfig):
    """Persist wizard configuration into `.env` and baseline config files."""
    saved = _check_wizard_credentials(config)
    from services.dialplan import identifier
    try:
        config.asterisk_app = identifier(config.asterisk_app, "Stasis application")
        if config.deployment_topology == "remote" and config.audio_transport != "websocket":
            address = ipaddress.IPv4Address(config.media_advertise_host or "")
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                raise ValueError("Use an AVA IPv4 address reachable from the PBX")
            if config.asterisk_host in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("Enter the remote PBX address, not localhost")
            if config.audio_transport == "externalmedia":
                ipaddress.ip_address(config.asterisk_server_ip or config.asterisk_host)
    except ValueError as exc:
        raise HTTPException(400, f"Media/application configuration: {exc}")
    selected_google_live_model = GOOGLE_LIVE_DEFAULT_MODEL
    if config.provider == "google_live":
        discovered_model = await _discover_google_live_model(config.google_key or saved["GOOGLE_API_KEY"])
        if discovered_model and discovered_model.removeprefix("models/") not in GOOGLE_LIVE_OPT_IN_MODELS:
            selected_google_live_model = discovered_model
            logger.info("Resolved Google Live model for setup: %s", selected_google_live_model)
        else:
            logger.warning(
                "Could not resolve Google Live model during setup; falling back to default: %s",
                selected_google_live_model,
            )

    from api.config import _CONFIG_UPDATE_LOCK

    def save() -> dict:
        with _CONFIG_UPDATE_LOCK:
            _check_wizard_credentials(config)
            return _save_setup_config_locked(config, selected_google_live_model)

    return await asyncio.to_thread(save)


def _save_setup_config_locked(config: SetupConfig, selected_google_live_model: str) -> dict:
    """Persist the wizard setup in a worker holding the shared config lock."""
    try:
        import shutil
        import datetime
        
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        from services.onboarding import write_state, effective_config
        yaml_config = effective_config()
        google_model_pinned = False
        if config.provider == "google_live" and os.path.isfile(LOCAL_CONFIG_PATH):
            # The effective model alone cannot distinguish a shipped default
            # from an operator explicitly pinning that same model.
            from api.config import _safe_load_no_duplicates
            with open(LOCAL_CONFIG_PATH, "r", encoding="utf-8") as stream:
                local = _safe_load_no_duplicates(stream.read()) or {}
            local_google = (local.get("providers") or {}).get("google_live") or {}
            google_model_pinned = bool(local_google.get("llm_model"))
        # 1. Update .env
        env_updates = {
            "ASTERISK_HOST": config.asterisk_host,
            "ASTERISK_ARI_USERNAME": config.asterisk_username,
            "ASTERISK_ARI_PORT": str(config.asterisk_port),
            "ASTERISK_ARI_SCHEME": config.asterisk_scheme,
            "ASTERISK_ARI_SSL_VERIFY": "true" if config.asterisk_ssl_verify else "false",
            "AI_NAME": config.ai_name,
        }
        if config.asterisk_password is not None:
            env_updates[ARI_PASSWORD_ENV] = config.asterisk_password
        if config.deployment_topology and config.audio_transport in {"audiosocket", "externalmedia"}:
            key = "AUDIOSOCKET_ADVERTISE_HOST" if config.audio_transport == "audiosocket" else "EXTERNAL_MEDIA_ADVERTISE_HOST"
            # Runtime environment overrides YAML for these two fields.
            env_updates[key] = config.media_advertise_host if config.deployment_topology == "remote" else "127.0.0.1"
        
        if config.openai_key:
            env_updates["OPENAI_API_KEY"] = config.openai_key
        if config.groq_key:
            env_updates["GROQ_API_KEY"] = config.groq_key
        if config.deepgram_key:
            env_updates["DEEPGRAM_API_KEY"] = config.deepgram_key
        if config.google_key:
            env_updates["GOOGLE_API_KEY"] = config.google_key
        if config.elevenlabs_key:
            env_updates["ELEVENLABS_API_KEY"] = config.elevenlabs_key
        if config.elevenlabs_agent_id:
            env_updates["ELEVENLABS_AGENT_ID"] = config.elevenlabs_agent_id
        if config.cartesia_key:
            env_updates["CARTESIA_API_KEY"] = config.cartesia_key
        if config.xai_key:
            env_updates["XAI_API_KEY"] = config.xai_key

        if config.provider in ("local", "local_hybrid"):
            catalog = get_full_catalog()
            stt_by_id = {m.get("id"): m for m in catalog.get("stt", []) if m.get("id")}
            tts_by_id = {m.get("id"): m for m in catalog.get("tts", []) if m.get("id")}
            llm_by_id = {m.get("id"): m for m in catalog.get("llm", []) if m.get("id")}

            stt_model = stt_by_id.get(config.local_stt_model or "")
            tts_model = tts_by_id.get(config.local_tts_model or "")
            llm_model = llm_by_id.get(config.local_llm_model or "")

            # Prefer the model's own backend from catalog (authoritative) over
            # the frontend's local_stt_backend which can be stale due to React
            # useEffect auto-selection resetting it after the user chose a
            # different backend.  Fall back to frontend value only when there
            # is no resolved catalog model.
            stt_backend = ((stt_model or {}).get("backend") or config.local_stt_backend or "").strip().lower()
            tts_backend = ((tts_model or {}).get("backend") or config.local_tts_backend or "").strip().lower()

            if stt_backend:
                env_updates["LOCAL_STT_BACKEND"] = stt_backend
            if tts_backend:
                env_updates["LOCAL_TTS_BACKEND"] = tts_backend
            env_updates["LOCAL_AI_MODE"] = "minimal" if config.provider == "local_hybrid" else "full"

            # Set INCLUDE_* build-arg flags so Docker builds include the
            # selected backend's library (mirrors download-selected-models).
            _BACKEND_INCLUDE_MAP = {
                "faster_whisper": "INCLUDE_FASTER_WHISPER",
                "whisper_cpp": "INCLUDE_WHISPER_CPP",
                "tone": "INCLUDE_TONE",
                "melotts": "INCLUDE_MELOTTS",
                "sherpa": "INCLUDE_SHERPA",
                "vosk": "INCLUDE_VOSK",
                "llama": "INCLUDE_LLAMA",
                "piper": "INCLUDE_PIPER",
                "kokoro": "INCLUDE_KOKORO",
                "silero": "INCLUDE_SILERO",
            }
            for bk, inc_flag in _BACKEND_INCLUDE_MAP.items():
                if stt_backend == bk or tts_backend == bk:
                    env_updates[inc_flag] = "true"
            if stt_backend == "kroko" and config.kroko_embedded:
                env_updates["INCLUDE_KROKO_EMBEDDED"] = "true"

            stt_model_path = (stt_model or {}).get("model_path")
            if stt_backend == "sherpa" and stt_model_path:
                env_updates["SHERPA_MODEL_PATH"] = _safe_join_under_dir("/app/models/stt", stt_model_path)
                env_updates["SHERPA_MODEL_TYPE"] = (stt_model or {}).get("model_type", "online")
            elif stt_backend == "kroko":
                env_updates["KROKO_EMBEDDED"] = "1" if config.kroko_embedded else "0"
                if config.kroko_api_key:
                    env_updates["KROKO_API_KEY"] = config.kroko_api_key
                if config.kroko_embedded and stt_model_path:
                    env_updates["KROKO_MODEL_PATH"] = _safe_join_under_dir("/app/models/kroko", stt_model_path)
            elif stt_backend == "faster_whisper" and stt_model_path:
                env_updates["FASTER_WHISPER_MODEL"] = stt_model_path
            elif stt_model_path:
                env_updates["LOCAL_STT_MODEL_PATH"] = _safe_join_under_dir("/app/models/stt", stt_model_path)

            tts_model_path = (tts_model or {}).get("model_path")
            if tts_backend == "kokoro":
                mode = (config.kokoro_mode or "local").strip().lower()
                if mode not in ("local", "api", "hf"):
                    mode = "local"
                env_updates["KOKORO_MODE"] = mode
                env_updates["KOKORO_VOICE"] = (config.kokoro_voice or "af_heart").strip()
                if tts_model_path:
                    env_updates["KOKORO_MODEL_PATH"] = _safe_join_under_dir("/app/models/tts", tts_model_path)
                if mode == "api":
                    if config.kokoro_api_base_url:
                        env_updates["KOKORO_API_BASE_URL"] = config.kokoro_api_base_url
                    if config.kokoro_api_key:
                        env_updates["KOKORO_API_KEY"] = config.kokoro_api_key
            elif tts_backend == "melotts":
                if tts_model_path:
                    env_updates["MELOTTS_VOICE"] = tts_model_path
            elif tts_backend == "silero":
                _SILERO_MODEL_IDS = {"ru": "v3_1_ru", "en": "v3_en", "de": "v3_de", "es": "v3_es", "fr": "v3_fr", "ua": "v3_ua"}
                silero_speaker = (tts_model or {}).get("speaker") or config.silero_speaker or "xenia"
                silero_lang = config.silero_language or "ru"
                silero_model_id = (tts_model or {}).get("silero_model_id") or _SILERO_MODEL_IDS.get(silero_lang, "v3_1_ru")
                env_updates["SILERO_SPEAKER"] = silero_speaker
                env_updates["SILERO_LANGUAGE"] = silero_lang
                env_updates["SILERO_MODEL_ID"] = silero_model_id
            elif tts_model_path:
                env_updates["LOCAL_TTS_MODEL_PATH"] = _safe_join_under_dir("/app/models/tts", tts_model_path)

            # Auto-set chat_format from LLM catalog entry
            if llm_model and llm_model.get("chat_format"):
                env_updates["LOCAL_LLM_CHAT_FORMAT"] = llm_model["chat_format"]

            if config.provider == "local":
                if config.local_llm_model == "custom_gguf_url":
                    custom_name = (config.local_llm_custom_filename or "").strip()
                    if custom_name:
                        pp = PurePosixPath(custom_name)
                        if pp.name != custom_name or pp.is_absolute() or ".." in pp.parts:
                            raise HTTPException(
                                status_code=400,
                                detail="Invalid custom LLM filename (must be a simple filename with no directories or '..')",
                            )
                        if not custom_name.lower().endswith(".gguf"):
                            raise HTTPException(status_code=400, detail="Custom LLM filename must end with .gguf")
                        env_updates["LOCAL_LLM_MODEL_PATH"] = _safe_join_under_dir("/app/models/llm", custom_name)
                elif llm_model and llm_model.get("model_path"):
                    env_updates["LOCAL_LLM_MODEL_PATH"] = _safe_join_under_dir("/app/models/llm", llm_model["model_path"])

        # Validate the existing Agent selector with the newly requested app before
        # changing configuration or downgrading a previously verified setup.
        from services.onboarding import handoff
        candidate = copy.deepcopy(yaml_config or {})
        candidate["asterisk"] = {"app_name": config.asterisk_app}
        try:
            handoff(candidate)
        except ValueError:
            raise HTTPException(400, "Invalid default Agent configuration. Check its identifier and settings in Agents.") from None

        # Back up only after pure validation. A failed multi-file save must never
        # retain a previously verified marker once configuration writes begin.
        if os.path.exists(CONFIG_PATH):
            shutil.copy2(CONFIG_PATH, f"{CONFIG_PATH}.bak.{timestamp}")
        write_state("in_progress")
        upsert_env_vars(ENV_PATH, env_updates, header="Setup Wizard", backup=True)

        # 2. Update ai-agent.yaml - APPEND MODE
        # If provider already exists, just enable it and update greeting
        # If provider doesn't exist, create full config
        # Don't auto-disable other providers (user manages via Dashboard)
        # Read merged config (base + local override) so wizard sees operator changes.
        from api.config import _read_base_config_dict, _compute_local_override
        base_config = _read_base_config_dict()
        compute_local_override_fn = _compute_local_override
        pipeline_name = None
        if config.provider == "local_hybrid":
            llm_provider = (config.hybrid_llm_provider or "groq").lower()
            pipeline_name = "local_hybrid_groq" if llm_provider == "groq" else (
                "local_hybrid_ollama" if llm_provider == "ollama" else "local_hybrid"
            )

        if yaml_config is not None:
            pre_edit_config = copy.deepcopy(yaml_config) if isinstance(yaml_config, dict) else {}
            
            yaml_config.setdefault("providers", {})
            providers = yaml_config["providers"]
            
            # Helper to check if provider already exists with config
            def provider_exists(name: str) -> bool:
                return name in providers and len(providers[name]) > 1  # More than just 'enabled'

            # Full agent providers - clear active_pipeline when setting as default
            if config.provider in ["openai_realtime", "deepgram", "google_live", "elevenlabs_agent", "local", "grok"]:
                yaml_config["default_provider"] = config.provider
                yaml_config["active_pipeline"] = None  # Full agents don't use pipelines
            
            if config.provider == "openai_realtime":
                providers.setdefault("openai_realtime", {})["enabled"] = True
                # Only set full config if provider doesn't exist yet
                if not provider_exists("openai_realtime"):
                    providers["openai_realtime"].update({
                        # GA defaults — OpenAI sunset the Beta Realtime API on
                        # 2026-05-12 and removed gpt-4o-realtime-preview-* on
                        # 2026-05-07. See docs/MIGRATION.md.
                        "api_version": "ga",
                        "model": provider_default("openai_realtime", "model"),
                        "voice": "alloy",
                        "input_encoding": "ulaw",
                        "input_sample_rate_hz": 8000,
                        "target_encoding": "mulaw",
                        "target_sample_rate_hz": 8000,
                        "turn_detection": {
                            "type": "server_vad",
                            "threshold": 0.5,
                            "silence_duration_ms": 1000,
                            "prefix_padding_ms": 300,
                            "create_response": True
                        }
                    })
                
            elif config.provider == "deepgram":
                providers.setdefault("deepgram", {})["enabled"] = True
                if not provider_exists("deepgram"):
                    providers["deepgram"].update({
                        # Aligned with shipped config/ai-agent.yaml + DeepgramProviderConfig
                        # default. Pre-v6.5.0 runtime hardcoded nova-3 regardless of config.
                        "model": "nova-3",
                        "tts_model": "aura-asteria-en",
                        "input_encoding": "mulaw",
                        "input_sample_rate_hz": 8000,
                        "output_encoding": "mulaw",
                        "output_sample_rate_hz": 8000
                    })
                
            elif config.provider == "google_live":
                providers.setdefault("google_live", {})["enabled"] = True
                if not provider_exists("google_live"):
                    providers["google_live"].update({
                        "api_key": "${GOOGLE_API_KEY}",
                        "llm_model": selected_google_live_model,
                        "input_encoding": "ulaw",
                        "input_sample_rate_hz": 8000,
                        "provider_input_encoding": "linear16",
                        "provider_input_sample_rate_hz": 16000,
                        "target_encoding": "ulaw",
                        "target_sample_rate_hz": 8000,
                        "response_modalities": "audio",
                        "type": "full",
                        "capabilities": ["stt", "llm", "tts"]
                    })
                # Discovery uses the Developer key. Do not replace a saved model
                # (especially a Vertex selection) when setup is run again.
                google = providers["google_live"]
                if google.get("use_vertex_ai"):
                    if not google.get("llm_model"):
                        google["llm_model"] = GOOGLE_LIVE_DEFAULT_MODEL
                elif not google_model_pinned and google.get("llm_model") in (None, "", GOOGLE_LIVE_DEFAULT_MODEL):
                    google["llm_model"] = selected_google_live_model

            elif config.provider == "elevenlabs_agent":
                providers.setdefault("elevenlabs_agent", {})["enabled"] = True
                if not provider_exists("elevenlabs_agent"):
                    providers["elevenlabs_agent"].update({
                        "api_key": "${ELEVENLABS_API_KEY}",
                        "agent_id": "${ELEVENLABS_AGENT_ID}",
                        "type": "full",
                        "capabilities": ["stt", "llm", "tts"],
                        "input_encoding": "ulaw",
                        "input_sample_rate_hz": 8000,
                        "target_encoding": "ulaw",
                        "target_sample_rate_hz": 8000
                    })

            elif config.provider == "grok":
                providers.setdefault("grok", {})["enabled"] = True
                if not provider_exists("grok"):
                    providers["grok"].update({
                        "type": "grok",
                        "api_key": "${XAI_API_KEY}",
                        "base_url": "wss://api.x.ai/v1/realtime",
                        "model": "grok-voice-latest",
                        "voice": "eve",
                        "capabilities": ["stt", "llm", "tts"],
                        # AVA telephony baseline: μ-law input and PCM16 at 24 kHz output.
                        "input_encoding": "ulaw",
                        "input_sample_rate_hz": 8000,
                        "provider_input_encoding": "ulaw",
                        "provider_input_sample_rate_hz": 8000,
                        "output_encoding": "linear16",
                        "output_sample_rate_hz": 24000,
                        "target_encoding": "ulaw",
                        "target_sample_rate_hz": 8000,
                        "turn_detection": {
                            "type": "server_vad",
                            "threshold": 0.5,
                            "silence_duration_ms": 1000,
                            "prefix_padding_ms": 300,
                        },
                        "session_warn_after_seconds": 1680,  # 28-minute AVA warning threshold
                    })

            elif config.provider == "local":
                providers.setdefault("local", {})["enabled"] = True
                if not provider_exists("local"):
                    providers["local"].update({
                        "type": "full",
                        "capabilities": ["stt", "llm", "tts"],
                        "base_url": "${LOCAL_WS_URL:-ws://127.0.0.1:8765}",
                        "connect_timeout_sec": 2.0,
                        "response_timeout_sec": 10.0,
                        "chunk_ms": 320
                    })

            elif config.provider == "local_hybrid":
                # local_hybrid is a PIPELINE (Local STT + Cloud/Local LLM + Local TTS)
                # AAVA-185: Use variant-specific pipeline name so the dashboard
                # correctly highlights the active pipeline (e.g. local_hybrid_groq).
                llm_provider = (config.hybrid_llm_provider or "groq").lower()
                yaml_config["active_pipeline"] = pipeline_name
                yaml_config["default_provider"] = pipeline_name  # Fallback provider
                
                # Configure local provider
                providers.setdefault("local", {})["enabled"] = True
                if not provider_exists("local"):
                    providers["local"].update({
                        "type": "full",
                        "capabilities": ["stt", "llm", "tts"],
                        "base_url": "${LOCAL_WS_URL:-ws://127.0.0.1:8765}",
                        "connect_timeout_sec": 2.0,
                        "response_timeout_sec": 10.0,
                        "chunk_ms": 320
                    })
                
                # Configure pipeline components
                providers.setdefault("local_stt", {})["enabled"] = True
                if not provider_exists("local_stt"):
                    providers["local_stt"].update({
                        "ws_url": "${LOCAL_WS_URL:-ws://127.0.0.1:8765}",
                        "stt_backend": "vosk"
                    })
                
                providers.setdefault("local_tts", {})["enabled"] = True
                if not provider_exists("local_tts"):
                    providers["local_tts"]["ws_url"] = "${LOCAL_WS_URL:-ws://127.0.0.1:8765}"
                
                if llm_provider == "openai":
                    providers.setdefault("openai_llm", {})["enabled"] = True
                    if not provider_exists("openai_llm"):
                        providers["openai_llm"].update({
                            "api_key": "${OPENAI_API_KEY}",
                            "chat_base_url": "https://api.openai.com/v1",
                            "chat_model": provider_default("openai", "chat_model"),
                            "type": "openai",
                            "capabilities": ["llm"],
                        })
                elif llm_provider == "groq":
                    providers.setdefault("groq_llm", {})["enabled"] = True
                    if not provider_exists("groq_llm"):
                        providers["groq_llm"].update({
                            "api_key": "${GROQ_API_KEY}",
                            "chat_base_url": "https://api.groq.com/openai/v1",
                            "chat_model": "openai/gpt-oss-120b",
                            "tools_enabled": False,
                            "type": "openai",
                            "capabilities": ["llm"],
                        })
                elif llm_provider == "ollama":
                    providers.setdefault("ollama_llm", {})["enabled"] = True
                    if not provider_exists("ollama_llm"):
                        providers["ollama_llm"].update({
                            "base_url": "http://localhost:11434",
                            "model": "llama3.2",
                            "temperature": 0.7,
                            "max_tokens": 200,
                            "timeout_sec": 60,
                            "tools_enabled": True,
                            "type": "ollama",
                            "capabilities": ["llm"],
                        })
                
                # Define the pipeline with variant-specific name (AAVA-185)
                llm_component = "openai_llm"
                if llm_provider == "groq":
                    llm_component = "groq_llm"
                elif llm_provider == "ollama":
                    llm_component = "ollama_llm"

                yaml_config.setdefault("pipelines", {})[pipeline_name] = {
                    "stt": "local_stt",
                    "llm": llm_component,
                    "tts": "local_tts"
                }

            # v7.4: Agents are the only active persona/configuration model. Do not
            # create a new YAML Context; existing legacy Contexts are left untouched
            # so the one-time migration bridge can import them safely.

            # Canonical: ARI application name is YAML-owned (asterisk.app_name).
            asterisk_block = yaml_config.get("asterisk")
            if not isinstance(asterisk_block, dict):
                asterisk_block = {}
                yaml_config["asterisk"] = asterisk_block
            asterisk_block["app_name"] = config.asterisk_app
            if config.audio_transport:
                yaml_config["audio_transport"] = config.audio_transport
            if config.deployment_topology:
                transport = yaml_config.get("audio_transport", "audiosocket")
                if transport in {"audiosocket", "externalmedia"}:
                    # Configure both listener and callback address. ARI reachability
                    # alone does not establish a return audio path from the PBX.
                    block_name = "audiosocket" if transport == "audiosocket" else "external_media"
                    bind_key = "host" if transport == "audiosocket" else "rtp_host"
                    media = yaml_config.setdefault(block_name, {})
                    remote = config.deployment_topology == "remote"
                    media[bind_key] = "0.0.0.0" if remote else "127.0.0.1"
                    media["advertise_host"] = config.media_advertise_host if remote else "127.0.0.1"
                    if transport == "externalmedia":
                        media["allowed_remote_hosts"] = [config.asterisk_server_ip or config.asterisk_host] if remote else ["127.0.0.1"]
            # Set allowed_remote_hosts when using hostname (for RTP security)
            if config.asterisk_server_ip and not config.deployment_topology:
                yaml_config.setdefault("external_media", {})["allowed_remote_hosts"] = [config.asterisk_server_ip]

            local_override = None
            if compute_local_override_fn and isinstance(base_config, dict):
                try:
                    local_override = compute_local_override_fn(base_config, yaml_config)
                except Exception as exc:
                    logger.warning(
                        "Wizard override diff failed for %s (base_config_present=%s): %s",
                        LOCAL_CONFIG_PATH,
                        isinstance(base_config, dict),
                        exc,
                    )

            if not isinstance(local_override, dict):
                fallback_base = pre_edit_config if isinstance(pre_edit_config, dict) else {}
                try:
                    fallback_override = _compute_local_override_fallback(fallback_base, yaml_config)
                    local_override = fallback_override if isinstance(fallback_override, dict) else {}
                except Exception as exc:
                    logger.warning(
                        "Wizard fallback override diff failed for %s (base_config_present=%s): %s",
                        LOCAL_CONFIG_PATH,
                        isinstance(base_config, dict),
                        exc,
                    )
                    local_override = {}

            if google_model_pinned:
                # Minimal diffs otherwise erase explicit pins equal to the base.
                local_override.setdefault("providers", {}).setdefault("google_live", {})["llm_model"] = (
                    providers["google_live"]["llm_model"]
                )
            local_content = yaml.dump(local_override, default_flow_style=False, sort_keys=False)
            from services.config_actor import current_actor
            from services.config_writers import write_yaml
            write_yaml(local_content, path=LOCAL_CONFIG_PATH, actor=current_actor(), summary="Setup saved")
            from api.config import record_pipeline_edits
            record_pipeline_edits(pre_edit_config.get("pipelines"), yaml_config)

        # Seed only a genuinely empty, non-legacy install. This is independent of
        # YAML write success; pending Contexts remain reserved for the engine's
        # atomic one-time importer and must never be shadowed by starter rows.
        from agents_migration import merged_effective_contexts
        from agents_store import AgentsStore
        from starter_agents import seed_starter_agents
        starter_pipeline = pipeline_name if config.provider == "local_hybrid" else None
        starter_provider = "local" if starter_pipeline else config.provider
        with AgentsStore() as agent_store:
            starter_result = seed_starter_agents(
                agent_store,
                provider=starter_provider,
                pipeline=starter_pipeline,
                assistant_name=config.ai_name,
                assistant_role=config.ai_role,
                receptionist_greeting=config.greeting,
                legacy_contexts=merged_effective_contexts(
                    CONFIG_PATH, os.path.join(os.path.dirname(CONFIG_PATH), "contexts")
                ),
            )
        
        from services.onboarding import write_state, handoff
        try:
            saved_handoff = handoff(yaml_config or {})
        except ValueError:
            raise HTTPException(400, "Configuration was saved, but the default Agent handoff is invalid. Check its identifier and settings in Agents, then retry setup.") from None
        write_state("configuration_saved")
        saved_handoff["stage"] = "configuration_saved"
        # Saving is distinct from engine readiness and an operator-confirmed call.
        return {
            "status": "success",
            "provider": config.provider,
            "starter_agents": starter_result,
            "handoff": saved_handoff,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/skip")
async def skip_setup():
    """Explicitly acknowledge manual setup without changing credentials/config."""
    from api.config import _CONFIG_UPDATE_LOCK
    from services.onboarding import write_state
    def skip():
        with _CONFIG_UPDATE_LOCK:
            write_state("manual")
    await asyncio.to_thread(skip)
    return {"status": "success", "message": "Manual setup selected"}


# ============== Backend Rebuild Endpoints ==============

@router.get("/local/backends")
async def get_backend_status():
    """Get status of all backends - which are enabled and available."""
    enabled = get_enabled_backends()
    rebuild_active = is_rebuild_in_progress()
    
    backends = []
    for backend, arg_name in BACKEND_BUILD_ARGS.items():
        backends.append({
            "id": backend,
            "name": backend.replace("_", " ").title(),
            "build_arg": arg_name,
            "enabled": enabled.get(backend, False),
            "estimated_build_seconds": BUILD_TIME_ESTIMATES.get(backend, BUILD_TIME_ESTIMATES["default"]),
        })
    
    return {
        "backends": backends,
        "rebuild_in_progress": rebuild_active,
    }


class EnableBackendRequest(BaseModel):
    backend: str


@router.post("/local/backends/enable")
async def enable_backend(request: EnableBackendRequest):
    """Start a rebuild job to enable a backend."""
    result = start_rebuild_job(request.backend)
    
    if "error" in result:
        if result.get("already_enabled"):
            backend = request.backend.strip().lower()
            if backend in {"piper", "kokoro", "melotts"}:
                location_hint = "Local AI Server → TTS model selector"
            elif backend in {"vosk", "sherpa", "faster_whisper", "whisper_cpp", "kroko_embedded", "kroko"}:
                location_hint = "Local AI Server → STT model selector"
            elif backend in {"llama", "llm"}:
                location_hint = "Local AI Server → LLM model selector"
            else:
                location_hint = "Local AI Server model selector"
            return {
                "already_enabled": True,
                "backend": backend,
                "message": (
                    f"Backend '{backend}' is already enabled. "
                    f"It is available to load under {location_hint}."
                ),
            }
        raise HTTPException(status_code=409, detail=result["error"])
    
    return {
        "job_id": result.get("job_id"),
        "backend": result.get("backend"),
        "estimated_seconds": result.get("estimated_seconds"),
        "message": result.get("message"),
    }


@router.get("/local/backends/rebuild-status")
async def get_rebuild_status(job_id: Optional[str] = None):
    """Get status of a rebuild job."""
    job = get_rebuild_job(job_id)
    
    if not job:
        return {"job": None, "active": is_rebuild_in_progress()}
    
    return {
        "job": {
            "id": job.id,
            "backend": job.backend,
            "running": job.running,
            "completed": job.completed,
            "error": job.error,
            "rolled_back": job.rolled_back,
            "output": job.output[-50:],  # Last 50 lines
            "progress": job.progress,
        },
        "active": is_rebuild_in_progress(),
    }
