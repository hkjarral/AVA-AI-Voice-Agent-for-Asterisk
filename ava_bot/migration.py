# SPDX-License-Identifier: Elastic-2.0
"""Filesystem half of the optional-package install transaction.

The host installer owns the project flock and Core journal. This worker runs in
an isolated one-off container with the state volumes mounted, never in the live
supervisor. It cannot declare journal completion or alter Core's execution truth.
"""
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import sqlite3
import stat
import time

IDENTITY = ('operation_id', 'kind', 'direction', 'epoch', 'source', 'destination',
            'install_id', 'manifest_sha256')
METADATA = frozenset({'.manifest.json', '.intent.json', '.migrated.json', '.initialized.json'})


def removal_capabilities():
    """Pure image preflight entry point: no state path or transaction is opened."""
    return {'protocol':'optional-removal','version':1,
            'features':['receipt_invalidation','notification_ack','verified_erase',
                        'authorized_inbound_return','retained_reinstall']}


class UnsafeState(ValueError):
    pass


def marker(operation):
    return {key: operation['id'] if key == 'operation_id' else operation[key] for key in IDENTITY}


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


def content_manifest(entries):
    # Copy metadata is preserved separately; the committed content hash names
    # relative paths and contents only, so mtimes/modes cannot reidentify a copy.
    return [{'path':entry['path']+'/'} if entry['type']=='directory' else
            {'path':entry['path'],'sha256':entry['sha256']} for entry in entries]


def traversal_failed(error):
    raise error


def directory_sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def real_directory(path):
    """Reject symlinks in every component, including the selected volume root."""
    path = Path(os.path.abspath(path))
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
    except OSError as exc:
        raise UnsafeState('state path is not a real directory') from exc
    finally:
        os.close(fd)
    return path


def mount_points():
    try:
        lines=Path('/proc/self/mountinfo').read_text().splitlines()
    except FileNotFoundError:
        import sys
        if sys.platform=='linux':raise UnsafeState('state mount inventory unavailable')
        return []  # Native unit fixtures; the deployed worker always runs Linux.
    return [Path(re.sub(r'\\([0-7]{3})',lambda match:chr(int(match[1],8)),line.split()[4])) for line in lines]


def reject_nested_mounts(path):
    if any(mount!=path and path in mount.parents for mount in mount_points()):
        raise UnsafeState('nested mounts are not state')


def _read_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'r') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise UnsafeState('metadata must be a regular file')
        return json.load(stream)


class VolumeTransaction:
    def __init__(self, root, *, owner=(1000, 1000), boundary=None, live_name='harness'):
        self.root = real_directory(root)
        if live_name not in ('harness', 'state'):
            raise UnsafeState('unsupported live directory')
        self.live = self.root / live_name
        self.staging = self.root / (live_name + '.staging')
        self.receipt = self.root / 'harness.ready.json'
        self.owner = owner
        self.boundary = boundary or (lambda event: None)

    def displaced(self, operation):
        epoch = operation['epoch']
        if type(epoch) is not int or epoch < 1:
            raise UnsafeState('invalid epoch')
        return self.root / (self.live.name + '.displaced.' + str(epoch))

    def _write(self, path, value, mode=0o600):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, 'wb') as stream:
            os.fchown(stream.fileno(), *self.owner)
            os.fchmod(stream.fileno(), mode)
            stream.write(encoded(value))
            stream.flush()
            os.fsync(stream.fileno())

    def invalidate_receipt(self):
        # The orchestrator must call this immediately after committing started,
        # before it drains, stops, copies or displaces anything.
        self.receipt.unlink(missing_ok=True)
        directory_sync(self.root)
        self.boundary('receipt_invalidated')

    def _remove_staging(self):
        if self.staging.is_symlink():
            raise UnsafeState('staging is a symlink')
        if self.staging.exists():
            real_directory(self.staging)
            reject_nested_mounts(self.staging)
            shutil.rmtree(self.staging)
            directory_sync(self.root)

    def _copy_tree(self, source, target, device, entries, prefix=''):
        with os.scandir(source) as scan:
            for item in sorted(scan, key=lambda entry: entry.name):
                if not prefix and item.name in METADATA:
                    continue
                relative = prefix + item.name
                info = item.stat(follow_symlinks=False)
                if info.st_dev != device:
                    raise UnsafeState('nested mounts are not state')
                mode = stat.S_IMODE(info.st_mode)
                destination = target / item.name
                if stat.S_ISDIR(info.st_mode):
                    # Do not follow a directory replaced between scandir and open.
                    fd = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source)
                    try:
                        if os.fstat(fd).st_ino != info.st_ino:
                            raise UnsafeState('source changed during copy')
                        destination.mkdir(mode=0o700)
                        os.chown(destination, *self.owner)
                        entries.append({'path': relative, 'type': 'directory', 'mode': mode})
                        self._copy_tree(fd, destination, device, entries, relative + '/')
                        os.chmod(destination, mode)
                    finally:
                        os.close(fd)
                elif stat.S_ISREG(info.st_mode):
                    src = os.open(item.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source)
                    try:
                        opened = os.fstat(src)
                        if opened.st_ino != info.st_ino or opened.st_dev != device:
                            raise UnsafeState('source changed during copy')
                        dst = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
                        digest = hashlib.sha256()
                        size = 0
                        with os.fdopen(dst, 'wb') as stream:
                            while chunk := os.read(src, 1024 * 1024):
                                digest.update(chunk)
                                size += len(chunk)
                                stream.write(chunk)
                            os.fchown(stream.fileno(), *self.owner)
                            os.fchmod(stream.fileno(), mode)
                            stream.flush()
                            os.fsync(stream.fileno())
                        entries.append({'path': relative, 'type': 'file', 'mode': mode,
                                        'size': size, 'sha256': digest.hexdigest()})
                        self.boundary('copied_file_fsynced')
                    finally:
                        os.close(src)
                else:
                    raise UnsafeState('symlinks and special files are not state')

    def stage(self, source=None, *, retained=False):
        """Checkpoint a stopped source and copy; return the content manifest hash.

        Initialization creates the same empty schema as the harness. The caller
        binds the returned hash in Core before seal/publication for migrations.
        """
        self._remove_staging()
        self.staging.mkdir(mode=0o700)
        os.chown(self.staging, *self.owner)
        entries = []
        if source is not None:
            source = real_directory(source)
            reject_nested_mounts(source)
            if ((source == self.root or self.root in source.parents or source in self.root.parents)
                    and not (retained and source == self.live)):
                raise UnsafeState('source and destination overlap')
            # Validate WAL/journal paths before SQLite may touch them.
            self._inventory(source)
            database = source / 'agent.db'
            info = database.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise UnsafeState('agent database is not a regular file')
            with sqlite3.connect(database) as db:
                checkpoint = db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if checkpoint[0] != 0:
                    raise UnsafeState('agent database checkpoint is busy')
            self.boundary('checkpointed')
            src_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                self._copy_tree(src_fd, self.staging, os.fstat(src_fd).st_dev, entries)
            finally:
                os.close(src_fd)
        else:
            from ava_bot.harness.store import SCHEMA
            (self.staging / 'keys').mkdir(mode=0o700)
            os.chown(self.staging / 'keys', *self.owner)
            with sqlite3.connect(self.staging / 'agent.db') as db:
                db.executescript(SCHEMA)
            os.chown(self.staging / 'agent.db', *self.owner)
            os.chmod(self.staging / 'agent.db', 0o600)
            entries = self._inventory(self.staging)
            for entry in entries:
                if entry['type'] == 'file':
                    fd = os.open(self.staging / entry['path'], os.O_RDONLY | os.O_NOFOLLOW)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
        manifest=content_manifest(entries)
        self._write(self.staging / '.manifest.json', manifest)
        self.boundary('manifest_fsynced')
        return hashlib.sha256(encoded(manifest)).hexdigest()

    def _inventory(self, root):
        reject_nested_mounts(root)
        entries = []
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        device = os.fstat(root_fd).st_dev
        def walk(directory_fd, prefix=''):
            with os.scandir(directory_fd) as scan:
                children = sorted(scan, key=lambda entry: entry.name)
            for item in children:
                if not prefix and item.name in METADATA:
                    continue
                info = item.stat(follow_symlinks=False)
                if info.st_dev != device:
                    raise UnsafeState('nested mounts are not state')
                entry = {'path': prefix + item.name, 'mode': stat.S_IMODE(info.st_mode)}
                if stat.S_ISDIR(info.st_mode):
                    fd = os.open(item.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                    try:
                        if os.fstat(fd).st_ino != info.st_ino:
                            raise UnsafeState('state changed during verification')
                        entry['type'] = 'directory'
                        entries.append(entry)
                        walk(fd, entry['path'] + '/')
                    finally:
                        os.close(fd)
                elif stat.S_ISREG(info.st_mode):
                    fd = os.open(item.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
                    with os.fdopen(fd, 'rb') as stream:
                        opened = os.fstat(stream.fileno())
                        if opened.st_ino != info.st_ino or opened.st_dev != device:
                            raise UnsafeState('state changed during verification')
                        entry.update(type='file', size=opened.st_size,
                                     sha256=hashlib.file_digest(stream, 'sha256').hexdigest())
                    entries.append(entry)
                else:
                    raise UnsafeState('symlinks and special files are not state')
        try:
            walk(root_fd)
        finally:
            os.close(root_fd)
        return entries

    def seal(self, operation, intent):
        content = _read_json(self.staging / '.manifest.json')
        digest = hashlib.sha256(encoded(content)).hexdigest()
        if operation['kind'] != 'initialize' and operation['manifest_sha256'] != digest:
            raise UnsafeState('content manifest does not match journal')
        if operation['kind'] == 'initialize' and operation['manifest_sha256'] is not None:
            raise UnsafeState('initialization has no migration manifest hash')
        self._write(self.staging / '.intent.json', intent)
        self.boundary('intent_fsynced')
        self._write(self.staging / self.marker_name(operation), marker(operation), mode=0o644)
        self.boundary('marker_fsynced')
        for directory, _, _ in os.walk(self.staging, topdown=False, followlinks=False, onerror=traversal_failed):
            directory_sync(directory)
        self.boundary('directories_fsynced')
        if not self.verify(self.staging, operation):
            raise UnsafeState('staged copy failed verification')
        self.boundary('verified')

    @staticmethod
    def marker_name(operation):
        if operation['kind'] not in ('initialize', 'migrate'):
            raise UnsafeState('unsupported marker kind')
        return '.initialized.json' if operation['kind'] == 'initialize' else '.migrated.json'

    def read_marker(self, path, operation):
        real_directory(path)
        return _read_json(path / self.marker_name(operation))

    def _matches(self, path, operation):
        try:
            value = self.read_marker(path, operation)
            return isinstance(value, dict) and all(key in value and value[key] == expected
                and type(value[key]) is type(expected) for key, expected in marker(operation).items())
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def verify(self, path, operation):
        try:
            path = real_directory(path)
            content = _read_json(path / '.manifest.json')
            digest = hashlib.sha256(encoded(content)).hexdigest()
            return (self._matches(path, operation) and content_manifest(self._inventory(path)) == content
                    and (operation['kind'] == 'initialize' or digest == operation['manifest_sha256']))
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def publish(self, operation, *, publishing):
        if not self.verify(self.staging, operation):
            raise UnsafeState('publication requires a verified staged copy')
        displaced = self.displaced(operation)
        if displaced.exists() or displaced.is_symlink():
            raise UnsafeState('displaced copy already exists; reconcile first')
        publishing(str(displaced))  # Must durably commit publishing before any rename.
        if self.live.exists() or self.live.is_symlink():
            real_directory(self.live)
            self.live.rename(displaced)
            self.boundary('displaced')
            directory_sync(self.root)
            self.boundary('displace_parent_fsynced')
        self.staging.rename(self.live)
        self.boundary('published')
        directory_sync(self.root)
        self.boundary('publish_parent_fsynced')
        if not self._matches(self.live, operation):
            raise UnsafeState('published marker does not match journal')

    def publish_back(self, operation, *, publishing):
        """Populate only a fresh rollback volume's root, never the old volume.

        The volume is not attached to the old image until Core commits completion.
        A partial root after a crash is disposable; the source remains authoritative.
        """
        if operation['direction'] != 'back' or not operation['destination'].startswith('legacy:'):
            raise UnsafeState('back publication requires a legacy-volume destination')
        if any(path.name != self.staging.name for path in self.root.iterdir()):
            raise UnsafeState('rollback destination is not a fresh empty volume')
        if not self.verify(self.staging, operation):
            raise UnsafeState('back publication requires verified staging')
        publishing(None)
        os.chown(self.root, *self.owner)
        os.chmod(self.root, 0o700)
        marker_name = self.marker_name(operation)
        # Publish the marker last, after every copied entry and the root barrier.
        # No old-image consumer can observe this volume before journal completion.
        for path in sorted(self.staging.iterdir(), key=lambda item: item.name):
            if path.name != marker_name:
                path.rename(self.root / path.name)
                self.boundary('back_entry_published')
        directory_sync(self.root)
        self.boundary('back_entries_parent_fsynced')
        (self.staging / marker_name).rename(self.root / marker_name)
        self.staging.rmdir()
        directory_sync(self.root)
        self.boundary('back_root_fsynced')
        if not self.verify(self.root, operation):
            raise UnsafeState('published rollback root failed verification')

    def flush_recovered_tree(self, path):
        # A process can die after marker fsync but before directory fsync. A
        # verified, still-visible staging tree must cross those barriers again
        # before the host may journal publishing/complete after recovery.
        for directory,_,files in os.walk(path,topdown=False,followlinks=False,onerror=traversal_failed):
            for name in files:
                fd=os.open(Path(directory)/name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):raise UnsafeState('recovery file is not regular')
                    os.fsync(fd)
                finally:os.close(fd)
        self.boundary('recovery_files_fsynced')
        for directory,_,_ in os.walk(path,topdown=False,followlinks=False,onerror=traversal_failed):
            directory_sync(directory)
        self.boundary('recovery_directories_fsynced')

    def recover_back(self, operation):
        # Never copy an uncertain partial root into a formerly authoritative volume.
        if not self.verify(self.root,operation):return 'aborted'
        self.flush_recovered_tree(self.root)
        return 'complete'

    def recover(self, operation):
        """Return journal action; never rewrite the operation's identity.

        A live marker is not a content checksum: the package may have legitimately
        written after completion. Only staging is content-verified for resumption.
        """
        displaced = self.displaced(operation)
        if not self.live.exists() and displaced.exists():
            real_directory(displaced)
            displaced.rename(self.live)
            directory_sync(self.root)
            self._remove_staging()
            return 'restored'
        if self._matches(self.live, operation):
            directory_sync(self.root)
            self.boundary('recovered_publish_parent_fsynced')
            return 'complete'
        if self.staging.exists() and self.verify(self.staging, operation):
            self.flush_recovered_tree(self.staging)
            return 'resume'
        self._remove_staging()
        return 'aborted'

    def issue_receipt(self, operation):
        if (operation['state'] != 'completed' or operation['direction'] != 'forward'
                or operation['authoritative'] != 'harness'
                or type(operation['completed_at']) not in (int, float)
                or not math.isfinite(operation['completed_at']) or operation['completed_at'] <= 0
                or not self._matches(self.live, operation)):
            raise UnsafeState('receipt requires completed journal and matching live marker')
        receipt = {key: value for key, value in marker(operation).items() if key != 'source'} | {
                    'receipt_version': 1, 'authoritative': 'harness',
                    'journal_completed_at': operation['completed_at'], 'written_at': time.time()}
        staged = self.root / 'harness.ready.json.tmp'
        staged.unlink(missing_ok=True)
        self._write(staged, receipt, mode=0o644)
        self.boundary('receipt_fsynced')
        staged.replace(self.receipt)
        directory_sync(self.root)
        self.boundary('receipt_parent_fsynced')

    def reconcile_receipt(self, latest, completed):
        """Reissue only from the latest committed Core state after reconciliation.

        The caller reads these rows under the project lock after reconciling or
        failing any open operation. A previous marker never completes a new row.
        A supported valid receipt is reused byte-for-byte on ordinary repair.
        """
        if latest is not None and latest['state'] in ('started', 'publishing'):
            self.invalidate_receipt()
            raise UnsafeState('reconcile the open journal operation before issuing a receipt')
        if completed is None:
            self.invalidate_receipt()
            return 'disabled'
        if latest is None or completed['state'] != 'completed':
            self.invalidate_receipt()
            raise UnsafeState('receipt requires the latest completed journal row')
        if ((latest['state'] == 'completed' and latest['id'] != completed['id'])
                or latest['epoch'] < completed['epoch']
                or latest['state'] not in ('completed', 'failed')):
            self.invalidate_receipt()
            raise UnsafeState('unsupported completed journal row')
        if (latest['authoritative'] != 'harness' or completed['direction'] == 'back'
                or completed['authoritative'] != 'harness'):
            self.invalidate_receipt()
            return 'disabled'
        if not self._matches(self.live, completed):
            self.invalidate_receipt()
            raise UnsafeState('live marker is not supported by the latest completed journal row')
        try:
            receipt = _read_json(self.receipt)
            expected = {key: value for key, value in marker(completed).items() if key != 'source'} | {
                'receipt_version': 1, 'authoritative': 'harness',
                'journal_completed_at': completed['completed_at']}
            info = self.receipt.stat()
            if (isinstance(receipt, dict) and all(key in receipt and receipt[key] == value
                    and type(receipt[key]) is type(value) for key, value in expected.items())
                    and type(receipt.get('written_at')) in (int, float)
                    and math.isfinite(receipt['written_at']) and receipt['written_at'] > 0
                    and (info.st_uid, info.st_gid) == self.owner and stat.S_IMODE(info.st_mode) == 0o644):
                return 'reused'
        except (OSError, ValueError, TypeError):
            pass
        self.issue_receipt(completed)
        return 'issued'


def main():
    import sys
    request = json.loads(sys.stdin.read(1024 * 1024))
    worker = VolumeTransaction(request.get('root', '/var/lib/ava-bot'), live_name=request.get('live_name','harness'))
    action = request['action']
    operation = request.get('operation')
    if action == 'invalidate':
        worker.invalidate_receipt()
        result = None
    elif action=='erase-finish':
        from ava_bot.erase import finish
        finish(worker.root,request['operation_id'])
        result=None
    elif action in ('removal','removal-ack','reinstall'):
        from ava_bot.lifecycle import read, write, sync
        if action=='removal':
            write(worker.root/'removal.json',request['value'])
            result=None
        elif action=='removal-ack':
            result=read(worker.root/'removal.ack.json')
        else:
            for name in ('removal.json','removal.ack.json'):
                (worker.root/name).unlink(missing_ok=True)
            sync(worker.root)
            from ava_bot.lifecycle import Lifecycle
            Lifecycle(worker.root).mark_returned(request['returned_from'])
            result=None
    elif action == 'stage':
        digest = worker.stage(request.get('source'), retained=request.get('retained') is True)
        if content_manifest(worker._inventory(worker.staging)) != _read_json(worker.staging / '.manifest.json'):
            raise UnsafeState('copied content failed verification before hash binding')
        result = {'digest': digest}
    elif action == 'seal':
        worker.seal(operation, request['intent'])
        result = None
    elif action == 'publish':
        if operation['state'] != 'publishing':
            raise UnsafeState('journal publishing must commit before publication')
        if operation['direction'] == 'back':
            worker.publish_back(operation, publishing=lambda path: None)
            result = worker.read_marker(worker.root, operation)
        else:
            worker.publish(operation, publishing=lambda path: None)
            result = worker.read_marker(worker.live, operation)
    elif action == 'recover':
        outcome = worker.recover_back(operation) if operation['direction'] == 'back' else worker.recover(operation)
        result = {'outcome': outcome}
        if outcome == 'complete':
            result['marker'] = worker.read_marker(worker.root if operation['direction']=='back' else worker.live, operation)
    elif action == 'receipt':
        result = worker.reconcile_receipt(request.get('latest'), request.get('completed'))
    elif action == 'intent':
        real_directory(worker.live)
        staged = worker.live / '.intent.json.tmp'
        staged.unlink(missing_ok=True)
        worker._write(staged, request['intent'])
        staged.replace(worker.live / '.intent.json')
        directory_sync(worker.live)
        result = None
    elif action == 'cleanup':
        # A successful later bootstrap retires every earlier displaced copy;
        # before that proof, none of them may be removed.
        for displaced in worker.root.iterdir():
            prefix=worker.live.name+'.displaced.'
            suffix=displaced.name.removeprefix(prefix)
            if not displaced.name.startswith(prefix) or not suffix.isdigit() or int(suffix)>operation['epoch']:
                continue
            if displaced.is_symlink():raise UnsafeState('displaced directory is a symlink')
            real_directory(displaced)
            shutil.rmtree(displaced)
        directory_sync(worker.root)
        result = None
    else:
        raise UnsafeState('unknown volume worker command')
    print(json.dumps(result, allow_nan=False))


if __name__ == '__main__':
    main()
