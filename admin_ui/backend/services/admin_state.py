"""Private storage paths shared by the Admin-only account and journal stores."""
import os
from pathlib import Path
import stat
import tempfile


class AdminStateError(RuntimeError):
    """Actionable startup error that never includes host-specific secret values."""


def configured_state_dir() -> Path | None:
    value = os.environ.get("AAVA_ADMIN_STATE_DIR")
    if value is None:
        return None
    directory = Path(value)
    if not directory.is_absolute():
        raise AdminStateError("AAVA_ADMIN_STATE_DIR must be an absolute path to a private Admin volume.")
    return directory


def state_path(name: str, *, legacy: Path) -> Path:
    """Resolve an internal filename without creating a directory or database."""
    if name in ("", ".", "..") or Path(name).name != name:
        raise ValueError("An Admin state filename is required")
    directory = configured_state_dir()
    return directory / name if directory is not None else Path(legacy)


def validate_admin_state() -> Path | None:
    """Verify the configured mount under the same identity that opens the stores."""
    directory = configured_state_dir()
    if directory is None:
        return None
    try:
        info = directory.lstat()
        if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o700):
            raise PermissionError
        # access(2) alone cannot establish that the mount is writable.
        with tempfile.TemporaryFile(dir=directory) as probe:
            probe.write(b"1")
            probe.flush()
    except OSError:
        raise AdminStateError("AAVA_ADMIN_STATE_DIR must exist on a writable private volume, "
                              "owned by the Admin user with mode 0700.") from None
    return directory


def connection_check() -> dict:
    try:
        directory = validate_admin_state()
    except AdminStateError as exc:
        return {"id": "admin_state", "status": "error", "blocking": True, "message": str(exc), "action": None}
    if directory is None:
        return {"id": "admin_state", "status": "warning", "blocking": False,
                "message": "Direct installation uses compatibility paths. Configure AAVA_ADMIN_STATE_DIR for private storage.",
                "action": None}
    return {"id": "admin_state", "status": "ok", "blocking": False,
            "message": "Private Admin state directory is writable by the Admin user with mode 0700.", "action": None}


if __name__ == "__main__":
    result = connection_check()
    print(result["message"])
    raise SystemExit({"ok": 0, "warning": 2, "error": 1}[result["status"]])
