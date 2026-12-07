"""Prepare private SQLite files without releasing another connection's POSIX locks."""
import errno
import os
from pathlib import Path
import stat


def ensure_private_database(path, *, tighten_existing=True):
    path = Path(path)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, 'Database path must be a regular file', str(path))
        if tighten_existing and stat.S_IMODE(info.st_mode) != 0o600:
            # Closing any raw descriptor for a live SQLite inode would release
            # this process's record locks, including another thread's writer.
            os.chmod(path, 0o600, follow_symlinks=False)
    else:
        try:
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
