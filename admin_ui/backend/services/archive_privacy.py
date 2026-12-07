"""Exclude private PBX rollback material from downloads, including linked config inputs."""
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from services.admin_state import configured_state_dir


def allowed_source(value):
    source = Path(value).resolve()
    state = configured_state_dir()
    if state is not None and source.is_relative_to((state / "pbx-setup").resolve()):
        raise HTTPException(409, "Private PBX rollback files cannot be included in a download.")
    return source


def check_members(archive):
    for name in archive.namelist():
        parts = PurePosixPath(name.replace("\\","/")).parts
        if not parts or parts[0] in {"/","pbx-setup"} or ".." in parts or tuple(parts[:2]) in {
            ("admin_state","pbx-setup"), ("ava-admin","pbx-setup")}:
            raise HTTPException(409, "Private PBX rollback files cannot be included in a download.")
