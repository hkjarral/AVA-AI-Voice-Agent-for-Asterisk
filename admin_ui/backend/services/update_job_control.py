"""Explicit recovery of an interrupted runner, never a way to stop a live update."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time


class Blocked(RuntimeError):
    """Public, fixed recovery guidance; never raw Docker exception text."""


class OutcomeUnknown(RuntimeError):
    """The durable replacement happened but its final sync could not be proved."""


def state_hash(job: dict) -> str:
    return hashlib.sha256(json.dumps(job, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


@contextmanager
def file_lock(path: Path, reason: str, *, create: bool = False):
    try:
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_EXCL, 0o660)
            except FileExistsError:
                fd = os.open(path, os.O_RDONLY)
        else:
            fd = os.open(path, os.O_RDONLY)
    except OSError:
        raise Blocked('Cannot verify the updater lock. Check installation permissions; no job was cancelled.') from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            raise Blocked(reason) from None
        yield
    finally:
        os.close(fd)


def serialized_submission(function=None, *, before_lease=None):
    """Hold a cross-process lease through preparation and runner creation.

    The API may supply its shared async preflight before even creating the lease
    file. Its exact service check still belongs before durable job reservation.
    """
    if function is None:
        return lambda endpoint: serialized_submission(endpoint, before_lease=before_lease)
    @wraps(function)
    async def wrapped(*args, **kwargs):
        from fastapi import HTTPException
        root = Path(os.getenv('PROJECT_ROOT', '/app/project'))
        if before_lease is not None:
            await before_lease()
        try:
            with file_lock(root / '.agent/updates/control.lock',
                           'An update request is preparing or its runner is active. Wait for it to finish or stop; cancellation cannot interrupt it.', create=True):
                return await function(*args, **kwargs)
        except Blocked as error:
            raise HTTPException(409, str(error)) from None
    return wrapped


def read_job(path: Path, job_id: str) -> dict:
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError
        value = json.loads(path.read_text())
        if not isinstance(value, dict) or value.get('job_id') != job_id:
            raise ValueError
        return value
    except (OSError, ValueError):
        raise Blocked('The exact job record is unavailable or invalid. Restore its record and refresh; no job was cancelled.') from None


def _within_budget(deadline: float):
    if time.monotonic() > deadline:
        raise Blocked('Runner verification exceeded its time limit. Restore responsive Docker access and refresh; no job was cancelled.')


def _prove_installation(client, root: Path, host_root: str, deadline: float, *, recorded_daemon=None) -> str:
    try:
        _within_budget(deadline)
        daemon = client.info().get('ID')
        admin = client.containers.get(os.getenv('AAVA_ADMIN_UI_CONTAINER_NAME') or 'admin_ui')
        _within_budget(deadline)
        mounts = admin.attrs.get('Mounts')
        bound = any(m.get('Type') == 'bind' and m.get('Destination') == str(root)
                    and m.get('Source') == host_root for m in (mounts or []))
        if recorded_daemon is None:
            # A foreign Docker context can contain the same project path/name.
            # Legacy records lack a daemon witness, so bind the currently serving
            # Admin process to the inspected container as an independent check.
            current = os.getenv('HOSTNAME', '')
            inspected = admin.attrs.get('Id', '')
            self_bound = bool(re.fullmatch(r'[0-9a-f]{12,64}', current) and
                              isinstance(inspected, str) and inspected.startswith(current))
        else:
            self_bound = recorded_daemon == daemon
        if not isinstance(daemon, str) or not daemon or not bound or not self_bound:
            raise Blocked('Docker cannot prove this installation and daemon. Restore the original connection and refresh; no job was cancelled.')
        return daemon
    except Blocked:
        raise
    except Exception:
        raise Blocked('Docker is unavailable. Restore its connection and refresh; absence cannot prove that a runner stopped.') from None


def _prove_no_runners(client, job_id: str, host_root: str, deadline: float):
    try:
        _within_budget(deadline)
        containers = client.containers.list(all=True, limit=1001, sparse=True)
        _within_budget(deadline)
        if len(containers) > 1000:
            raise Blocked('The runner inventory exceeds the verification limit. Verify the installation manually; no job was cancelled.')
        for container in containers:
            _within_budget(deadline)
            # Sparse enumeration avoids the SDK performing an unbounded hidden
            # series of inspect calls. Check the total budget between each one.
            if hasattr(container, 'reload'):
                container.reload()
            _within_budget(deadline)
            attrs = container.attrs
            if not isinstance(attrs, dict) or not attrs.get('Name'):
                raise Blocked('Docker runner inventory is incomplete. Refresh after Docker recovers; no job was cancelled.')
            name = str(attrs.get('Name') or '').lstrip('/')
            env = {}
            for item in (attrs.get('Config', {}).get('Env') or []):
                if isinstance(item, str) and '=' in item:
                    key, value = item.split('=', 1)
                    env[key] = value
            matching = (env.get('AAVA_UPDATE_JOB_ID') == job_id or
                        name in {'aava-update-' + job_id[:12], 'aava-rollback-' + job_id[:12]})
            if matching:
                raise Blocked('This job runner is still retained by Docker, even if stopped. Wait for normal runner removal or verify recovery on the host; it must not be restartable before cancellation.')
            runner = (name.startswith(('aava-update-', 'aava-rollback-')) or
                      env.get('AAVA_UPDATE_MODE') in {'run', 'rollback'})
            if runner:
                state = attrs.get('State', {}).get('Status')
                project = env.get('PROJECT_ROOT')
                if project is None or project == host_root:
                    if state not in {'exited', 'dead'}:
                        raise Blocked('Another runner is active or its identity is ambiguous. Wait until its actual process stops and refresh; no job was cancelled.')
    except Blocked:
        raise
    except Exception:
        raise Blocked('Docker runner inventory is unavailable or incomplete. Restore the connection and refresh; no job was cancelled.') from None


def _atomic_write(path: Path, value: dict):
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    replaced = False
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
        replaced = True
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        if replaced:
            raise OutcomeUnknown('Cancellation outcome is uncertain after the journal write. Refresh this exact job before any further operation.') from None
        raise
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def cancel_stopped_job(root: Path, host_root: str, job_id: str, expected_state: str,
                       *, actor: str, client) -> dict:
    if not re.fullmatch(r'[0-9a-f]{32}', job_id) or not re.fullmatch(r'[0-9a-f]{64}', expected_state):
        raise Blocked('Invalid job identity. Refresh the job before requesting cancellation.')
    directory = root / '.agent/updates'
    path = directory / 'jobs' / (job_id + '.json')
    with file_lock(directory / 'control.lock',
                   'An update request is preparing or its runner is active. Wait for preparation to finish or the runner to stop, then refresh.', create=True):
        job = read_job(path, job_id)
        if job.get('status') == 'cancelled' and job.get('cancellation', {}).get('from_state') == expected_state:
            return job
        if state_hash(job) != expected_state:
            raise Blocked('The job changed. Refresh its current status; no job was cancelled.')
        if (job.get('status') != 'running' or job.get('type') not in {'update', 'rollback'}
                or job.get('repo_root') != host_root or not job.get('started_at')
                or not job.get('pre_update_branch') or not job.get('backup_dir_rel')):
            raise Blocked('Only an interrupted, launched running job with recovery metadata can be cancelled. A starting reservation may still launch; wait for a final result or use verified host recovery.')
        with file_lock(directory / 'update.lock',
                       'The shared updater lock is held by an actual process. Wait until that process exits; cancellation never stops it.'):
            deadline = time.monotonic() + 8
            daemon = _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id'))
            _prove_no_runners(client, job_id, host_root, deadline)
            _prove_no_runners(client, job_id, host_root, deadline)
            if _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id')) != daemon:
                raise Blocked('The Docker daemon changed during inspection. Refresh; no job was cancelled.')
            if state_hash(read_job(path, job_id)) != expected_state:
                raise Blocked('The job changed during inspection. Refresh; no job was cancelled.')
            _within_budget(deadline)
            now = datetime.now(timezone.utc).isoformat()
            result = dict(job, status='cancelled', finished_at=now,
                          failure_reason='Operator cancelled the interrupted job after verifying its runner was absent and the updater lock was free.',
                          cancellation={'actor': actor, 'at': now, 'from_state': expected_state,
                                        'daemon_id': daemon, 'runner_absent': True})
            _atomic_write(path, result)
            return result
