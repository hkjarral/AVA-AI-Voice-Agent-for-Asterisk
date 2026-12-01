#!/usr/bin/env python3
"""Create one private, verified SQLite snapshot on a local POSIX filesystem."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import time


def snapshot(source: Path, destination: Path) -> None:
    """Read an existing database and publish a new snapshot without overwriting."""
    created = []
    parent = destination.parent
    while not parent.exists():
        created.append(parent)
        parent = parent.parent
    destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    directory = destination.parent.stat()
    if directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700:
        raise PermissionError("Snapshot directory must be owned by the backup user with mode 0700")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new snapshot destination")

    deadline = time.monotonic() + 30

    def progress(*_):
        if time.monotonic() > deadline:
            raise TimeoutError("SQLite snapshot exceeded 30 seconds")

    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
        fd, name = tempfile.mkstemp(prefix=".sqlite-snapshot-", dir=destination.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            with closing(sqlite3.connect(str(temporary))) as dst:
                src.backup(dst, pages=128, progress=progress, sleep=0.01)
                if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("SQLite snapshot integrity check failed")
                # Publish a standalone file, without depending on temporary sidecars.
                dst.execute("PRAGMA journal_mode=DELETE")
            with temporary.open("rb") as completed:
                os.fsync(completed.fileno())
            # Linking in the same private directory publishes atomically and refuses
            # an existing destination, including a link created during the backup.
            os.link(temporary, destination)
        finally:
            for suffix in ("", "-journal", "-wal", "-shm"):
                path = Path(name + suffix)
                if path.exists():
                    path.unlink()
    for directory in [destination.parent] + [path.parent for path in created]:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        snapshot(args.source, args.destination)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"SQLite backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"SQLite snapshot verified: {args.destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
