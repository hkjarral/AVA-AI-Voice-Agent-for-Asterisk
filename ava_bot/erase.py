# SPDX-License-Identifier: Elastic-2.0
"""Offline whole-state deletion. No harness is loaded, started or invoked."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

from .lifecycle import read, write, sync
from .migration import real_directory, reject_nested_mounts


def erase(roots, operation_id, *, boundary=lambda _:None):
    if not isinstance(operation_id,str) or not re.fullmatch('[a-f0-9]{32}',operation_id):
        raise ValueError('invalid erase operation')
    roots=[real_directory(root) for root in roots]
    if not roots or len(set(roots))!=len(roots):raise ValueError('invalid erase roots')
    for index,root in enumerate(roots):
        if root.stat().st_uid!=os.geteuid():raise ValueError('erase root ownership mismatch')
        mode=stat.S_IMODE(root.stat().st_mode)
        if mode&0o022 or (index==0 and mode!=0o700):raise ValueError('erase root permissions are unsafe')
        reject_nested_mounts(root)
    receipt=roots[0]/'erase.json';pending=roots[0]/'erase.pending.json'
    previous=read(receipt) or read(pending)
    if previous is not None and previous.get('operation_id')!=operation_id:
        raise ValueError('erase receipt belongs to another operation')
    if previous is None and any(p.exists() or p.is_symlink() for p in (receipt,pending)):
        raise ValueError('erase receipt unavailable')
    if previous is None:
        deleted=[]
        for index,root in enumerate(roots):
            for path in sorted(root.rglob('*')):
                info=path.lstat()
                if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                    deleted.append({'path':str(index)+'/'+str(path.relative_to(root)),'bytes':info.st_size})
                elif not stat.S_ISDIR(info.st_mode):
                    raise ValueError('unsupported file in optional store')
        previous={'operation_id':operation_id,'deleted':deleted}
        write(pending,previous)
        boundary('erase_manifest_fsynced')
    # Explicit ordered targets inside bot_private precede its remaining contents.
    ordered=[]
    for root in roots:
        harness=root/'harness'
        if harness.is_dir() and not harness.is_symlink():
            ordered += [harness/name for name in ('agent.db','agent.db-wal','agent.db-shm','blobs')]
        ordered += [root/name for name in ('agent.db','agent.db-wal','agent.db-shm','blobs')]
        ordered += [harness,root/'harness.ready.json']
    def remove(path):
        if path.is_dir() and not path.is_symlink():shutil.rmtree(path)
        else:path.unlink(missing_ok=True)
        if path.parent.exists():sync(path.parent)
    for path in ordered:
        remove(path)
        boundary('erase_ordered_entry')
    for root in roots:
        for path in list(root.iterdir()):
            if path in (receipt,pending):continue
            remove(path)
        sync(root)
    remaining=[str(path) for root in roots for path in root.iterdir() if path not in (receipt,pending)]
    if remaining:raise ValueError('optional state remains after erase')
    boundary('erase_absence_verified')
    if 'verified_at' not in previous:
        previous={**previous,'verified_at':time.time()}
    write(receipt,previous)
    pending.unlink(missing_ok=True);sync(roots[0])
    boundary('erase_receipt_fsynced')
    return previous


def finish(root, operation_id):
    root=real_directory(root);path=root/'erase.json'
    value=read(path)
    if value is None and not path.exists():return
    if value is None or value.get('operation_id')!=operation_id:
        raise ValueError('erase receipt mismatch')
    path.unlink();sync(root)


def main():
    import sys
    request=json.loads(sys.stdin.read(1024*1024))
    result=erase(request['roots'],request['operation_id'])
    print(json.dumps(result,allow_nan=False))


if __name__=='__main__':main()
