"""Bounded read-only checkout ownership inventory; no receipt or engine authority."""
import os
from pathlib import Path
import stat
import selectors
import shutil
import subprocess
import time


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def observe(root, *, limit=10000, seconds=1.0):
    """Qualified ordinary checkout only. Unknown layouts never become Pass.

    Match the updater's checkout-owner scope: Git metadata, updater state and
    tracked paths/parents. Untracked operator data is deliberately excluded.
    Every witnessed name and directory is rechecked before returning a result.
    This observation does not authorize an update or verify a backup receipt.
    """
    result = {'state':'not_observed', 'reason':'ownership_unavailable'}
    descriptors, witnessed, absent = {}, {}, set()
    deadline = time.monotonic() + seconds
    mismatch = False
    root = Path(root)
    try:
        if not root.is_absolute() or os.path.normpath(str(root)) != str(root):
            return result
        root_info = root.lstat()
        if not stat.S_ISDIR(root_info.st_mode) or root_info.st_mode & 2:
            return result
        owner = root_info.st_uid

        def visit(parts, *, missing=False):
            nonlocal mismatch
            if time.monotonic() >= deadline or len(witnessed) >= limit:
                raise ValueError
            if parts in witnessed:
                return witnessed[parts]
            if not parts:
                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                info = os.fstat(fd)
                if _identity(info) != _identity(root_info):
                    os.close(fd);raise ValueError
                descriptors[()] = fd
            else:
                parent = visit(parts[:-1])
                if not stat.S_ISDIR(parent.st_mode):
                    raise ValueError
                try:
                    info = os.stat(parts[-1],dir_fd=descriptors[parts[:-1]],follow_symlinks=False)
                except FileNotFoundError:
                    if not missing:raise
                    absent.add(parts);return None
                if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                    raise ValueError
                if stat.S_ISREG(info.st_mode):
                    opened = os.open(parts[-1],os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=descriptors[parts[:-1]])
                    try:
                        if _identity(info) != _identity(os.fstat(opened)):raise ValueError
                    finally:os.close(opened)
                if stat.S_ISDIR(info.st_mode):
                    fd = os.open(parts[-1],os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=descriptors[parts[:-1]])
                    if _identity(info) != _identity(os.fstat(fd)):
                        os.close(fd);raise ValueError
                    descriptors[parts] = fd
            witnessed[parts] = info
            # The existing updater runs root-owned checkouts as root; mixed
            # appuser-owned mutable files are normal in that layout. Its
            # non-root owner path alone requires a single writer UID.
            if owner != 0 and info.st_uid != owner:
                mismatch = True
            return info

        visit(())
        for name in ('.git', '.agent'):
            info = visit((name,), missing=name=='.agent')
            if info is None:continue
            if not stat.S_ISDIR(info.st_mode):raise ValueError
            stack = [(name,)]
            while stack:
                parts = stack.pop()
                with os.scandir(descriptors[parts]) as entries:
                    for entry in entries:
                        child = parts + (entry.name,)
                        metadata = visit(child)
                        if stat.S_ISDIR(metadata.st_mode):stack.append(child)
        # This command reads only the index; disable optional locks and avoid
        # config-controlled aliases, hooks, filters, credential or network work.
        executable = shutil.which('git',path=os.defpath)
        if executable is None:raise ValueError
        command = [executable,'-c','safe.directory='+str(root),'-c','core.fsmonitor=false',
                   '-C',str(root),'--git-dir='+str(root/'.git'),'--work-tree='+str(root),'ls-files','-z','--']
        process = subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            env={**{key:value for key,value in os.environ.items() if not key.startswith('GIT_')},
                 'GIT_OPTIONAL_LOCKS':'0','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':os.devnull},start_new_session=True)
        try:
            output = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline-time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):raise ValueError
                    chunk = os.read(process.stdout.fileno(),min(65536,1024*1024+1-len(output)))
                    if not chunk:break
                    output.extend(chunk)
                    if len(output)>1024*1024:raise ValueError
            if process.wait(timeout=max(.001,deadline-time.monotonic())):raise ValueError
            raw = bytes(output)
        finally:
            if process.poll() is None:
                process.kill();process.wait()
            process.stdout.close()
        for value in raw.split(b'\0'):
            if not value:continue
            path = Path(os.fsdecode(value))
            if path.is_absolute() or any(part in ('.','..') for part in path.parts):raise ValueError
            # Deleted tracked files are legitimate; existing parents still count.
            for depth in range(1,len(path.parts)+1):
                if visit(tuple(path.parts[:depth]), missing=True) is None:break
        for parts, info in witnessed.items():
            now = root.lstat() if not parts else os.stat(parts[-1],dir_fd=descriptors[parts[:-1]],follow_symlinks=False)
            if _identity(info) != _identity(now):raise ValueError
            if parts in descriptors and _identity(info) != _identity(os.fstat(descriptors[parts])):raise ValueError
        for parts in absent:
            try:os.stat(parts[-1],dir_fd=descriptors[parts[:-1]],follow_symlinks=False)
            except FileNotFoundError:continue
            raise ValueError
        if time.monotonic() >= deadline:raise ValueError
        return {'state':'attention' if mismatch else 'pass',
                'reason':'ownership_mismatch' if mismatch else 'ownership_matches'}
    except (OSError,ValueError,subprocess.SubprocessError):
        return result
    finally:
        for fd in descriptors.values():os.close(fd)
