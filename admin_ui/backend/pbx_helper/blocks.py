"""Byte-preserving AVA blocks and checked, atomic custom-file replacement."""
from contextlib import ExitStack
from dataclasses import dataclass, field
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat

BEGIN = b"; BEGIN AVA (managed by AVA; edit in AVA, not here)"
END = b"; END AVA"
_PROVENANCE = b"; AVA: this file had no final newline"
_MARKER = re.compile(rb"(?m)^[ \t]*;[ \t]*(?:BEGIN|END)[ \t]+AVA\b[^\n]*")


class BlockError(ValueError):
    """A stable error code and, if replacement finished, its expected digest."""

    def __init__(self, code, *, written_sha256=None):
        super().__init__(code)
        self.written_sha256 = written_sha256


@dataclass(frozen=True)
class BlockState:
    kind: str
    body: bytes = field(default=b"", repr=False)
    body_sha256: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class _Span:
    start: int
    body_start: int
    body_end: int
    end: int
    newline: bytes
    supplied_newline: bool


def _span(text):
    markers = _MARKER.finditer(text)
    first = next(markers, None)
    if first is None:
        return None
    second = next(markers, None)
    if (second is None or next(markers, None) or first.group().removesuffix(b"\r") != BEGIN
            or second.group().removesuffix(b"\r") != END):
        raise BlockError("damaged_markers")
    newline = b"\r\n" if first.group().endswith(b"\r") else b"\n"
    body_start = first.end() + 1
    supplied = text.startswith(_PROVENANCE + newline, body_start)
    if supplied:
        body_start += len(_PROVENANCE) + len(newline)
    end = second.end() + int(text[second.end():second.end() + 1] == b"\n")
    return _Span(first.start(), body_start, second.start(), end, newline, supplied)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def find_block(text: bytes) -> BlockState:
    try:
        block = _span(text)
    except BlockError as exc:
        return BlockState("damaged", detail=str(exc))
    if block is None:
        return BlockState("absent")
    body = text[block.body_start:block.body_end].replace(b"\r\n", b"\n")
    return BlockState("present", body, _digest(body))


def _encode_body(body, newline):
    canonical = body.replace(b"\r\n", b"\n")
    if (_MARKER.search(canonical) or _PROVENANCE in canonical.split(b"\n")
            or b"\r" in canonical or b"\x00" in canonical):
        raise BlockError("invalid_body")
    if canonical and not canonical.endswith(b"\n"):
        canonical += b"\n"
    return canonical.replace(b"\n", newline)


def apply_block(text: bytes, body: bytes) -> bytes:
    block = _span(text)
    if block:
        return text[:block.body_start] + _encode_body(body, block.newline) + text[block.body_end:]
    last_lf = text.rfind(b"\n")
    newline = b"\r\n" if last_lf > 0 and text[last_lf - 1:last_lf] == b"\r" else b"\n"
    supplied = bool(text) and not text.endswith(b"\n")
    prefix = newline if supplied else b""
    note = _PROVENANCE + newline if supplied else b""
    return text + prefix + BEGIN + newline + note + _encode_body(body, newline) + END + newline


def remove_block(text: bytes) -> bytes:
    block = _span(text)
    if block is None:
        return text
    prefix, suffix = text[:block.start], text[block.end:]
    # A later operator directive must still start on a separate line. Restore
    # the initial missing terminator only when the original line is again EOF.
    if block.supplied_newline and not suffix:
        prefix = prefix.removesuffix(block.newline)
    return prefix + suffix


def _confined_target(path, root):
    if path.is_symlink():
        raise BlockError("unsafe_target")
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise BlockError("unsafe_target")
    return resolved


def _open_parent(root_fd, parent_parts, stack):
    directory = root_fd
    for name in parent_parts:
        directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        stack.callback(os.close, directory)
    return directory


def valid_stage(name, kind):
    return (kind in ("ari", "dialplan") and isinstance(name, str)
            and re.fullmatch(r"\.ava-[0-9a-f]{32}-" + kind + r"\.tmp", name) is not None)


def _remove_stage(parent_fd, name, target_info, kind):
    if not valid_stage(name, kind):
        raise BlockError("unsafe_stage")
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid not in {os.geteuid(), target_info.st_uid}):
        raise BlockError("unsafe_stage")
    os.unlink(name, dir_fd=parent_fd)
    os.fsync(parent_fd)


def cleanup_stage(path, name, kind):
    """Remove only this journal's private stage, under the publication lock."""
    if not valid_stage(name, kind):
        raise BlockError("unsafe_stage")
    path = Path(path)
    with ExitStack() as stack:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        fcntl.flock(directory, fcntl.LOCK_EX)
        target = _confined_target(path, path.parent.resolve(strict=True))
        info = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise BlockError("unsafe_target")
        _remove_stage(directory, name, info, kind)


def write_target(path, expected_sha256: str, new_bytes: bytes, *, stage_name, kind) -> None:
    path = Path(path)
    renamed = False
    try:
        with ExitStack() as stack:
            root = path.parent.resolve(strict=True)
            root_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, root_fd)
            fcntl.flock(root_fd, fcntl.LOCK_EX)
            target = _confined_target(path, root)
            parent_fd = _open_parent(root_fd, target.relative_to(root).parent.parts, stack)
            fd = os.open(target.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent_fd)
            original = stack.enter_context(os.fdopen(fd, "rb"))
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise BlockError("unsafe_target")
            if _digest(original.read()) != expected_sha256:
                raise BlockError("stale")

            _remove_stage(parent_fd, stage_name, info, kind)
            stage_fd = os.open(stage_name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                               0o600, dir_fd=parent_fd)
            try:
                with os.fdopen(stage_fd, "wb") as staged:
                    staged.write(new_bytes)
                    staged.flush()
                    stage_info = os.fstat(stage_fd)
                    if (stage_info.st_uid, stage_info.st_gid) != (info.st_uid, info.st_gid):
                        os.fchown(stage_fd, info.st_uid, info.st_gid)
                    os.fchmod(stage_fd, stat.S_IMODE(info.st_mode))
                    os.fsync(stage_fd)
                current = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
                if (_confined_target(path, root) != target or not os.path.samestat(current, info)
                        or not os.path.samestat(path.stat(), info) or current.st_ctime_ns != info.st_ctime_ns):
                    raise BlockError("stale")
                original.seek(0)
                if _digest(original.read()) != expected_sha256:
                    raise BlockError("stale")
                os.replace(stage_name, target.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
                renamed = True
                os.fsync(parent_fd)
            finally:
                if not renamed:
                    os.unlink(stage_name, dir_fd=parent_fd)
    except (OSError, RuntimeError) as exc:
        if renamed:
            # The name already references the replacement. The directory sync
            # or cleanup failed, so the journal must reconcile this target too.
            raise BlockError("target_durability_unconfirmed", written_sha256=_digest(new_bytes)) from None
        if isinstance(exc, FileNotFoundError):
            raise BlockError("target_missing") from None
        raise BlockError("target_io_error") from None
