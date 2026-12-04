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
import stat
import tempfile
import time


class Blocked(RuntimeError):
    """Public, fixed recovery guidance; never raw Docker exception text."""


class Busy(Blocked):
    """A kernel lease or observed runner still owns updater work."""


class MatchingRunningJob(Blocked):
    """Exact inspected job, installation and active container state agree."""


class OutcomeUnknown(RuntimeError):
    """The durable replacement happened but its final sync could not be proved."""


def state_hash(job: dict) -> str:
    return hashlib.sha256(json.dumps(job, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


@contextmanager
def file_lock(path: Path, reason: str, *, create: bool = False):
    """Open lock authority through nofollow dirfds; never follow or repair links."""
    path = Path(os.path.abspath(path))
    parent_fd = fd = None
    witnesses = []
    try:
        parent_fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
        for component in path.parent.parts[1:]:
            if create:
                try:
                    os.mkdir(component, mode=0o750, dir_fd=parent_fd)
                except FileExistsError:
                    pass
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
            witnesses.append((os.dup(parent_fd), component, os.fstat(next_fd)))
            os.close(parent_fd)
            parent_fd = next_fd
        if create:
            try:
                fd = os.open(path.name, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=parent_fd)
            except FileExistsError:
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        else:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
        identity = os.fstat(fd)
        if not stat.S_ISREG(identity.st_mode) or identity.st_nlink != 1:
            raise OSError()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            raise Busy(reason) from None
        current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
            raise OSError()
        for parent, component, observed in witnesses:
            current = os.stat(component, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (observed.st_dev, observed.st_ino):
                raise OSError()
        yield
    except OSError:
        raise Blocked('AVA could not check who is using the updater. 1. Check the installation folder permissions on the server. 2. Refresh Recent Runs.') from None
    finally:
        if fd is not None:
            os.close(fd)
        if parent_fd is not None:
            os.close(parent_fd)
        for parent, _, _ in witnesses:
            os.close(parent)


def serialized_submission(function=None, *, before_lease=None, root_from=None):
    """Hold a cross-process lease through preparation and runner creation.

    The API may supply its shared async preflight before even creating the lease
    file. Its exact service check still belongs before durable job reservation.
    """
    if function is None:
        return lambda endpoint: serialized_submission(endpoint, before_lease=before_lease, root_from=root_from)
    @wraps(function)
    async def wrapped(*args, **kwargs):
        from fastapi import HTTPException
        root = Path(root_from() if root_from is not None else os.getenv('PROJECT_ROOT', '/app/project'))
        if before_lease is not None:
            await before_lease()
        try:
            with file_lock(root / '.agent/updates/control.lock',
                           'The server is preparing or running another update request. 1. Follow that job in Recent Runs. 2. Try again when it finishes.', create=True):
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
        raise Blocked('AVA cannot read this job’s saved details. 1. Refresh Recent Runs. 2. If it still fails, follow the host steps in Interrupted updates.') from None


def _within_budget(deadline: float):
    if time.monotonic() > deadline:
        raise Blocked('Docker did not answer within the time limit. 1. Check the Docker connection on Home. 2. Refresh Recent Runs and try again.')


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
            raise Blocked('Docker could not confirm that it is serving this AVA installation. 1. Check the Docker connection on Home. 2. Refresh Recent Runs on the original server.')
        return daemon
    except Blocked:
        raise
    except Exception:
        raise Blocked('Docker is unavailable, so AVA cannot tell whether the update stopped. 1. Restore the Docker connection shown on Home. 2. Refresh Recent Runs.') from None


def _matching_running(attrs, job_id: str, host_root: str) -> bool:
    env = dict(item.split('=', 1) for item in attrs.get('Config', {}).get('Env', [])
               if isinstance(item, str) and '=' in item)
    name = str(attrs.get('Name', '')).lstrip('/')
    state = attrs.get('State', {})
    return bool(env.get('AAVA_UPDATE_JOB_ID') == job_id and env.get('PROJECT_ROOT') == host_root
                and name in {'aava-update-' + job_id[:12], 'aava-rollback-' + job_id[:12]}
                and re.fullmatch(r'[0-9a-f]{64}', str(attrs.get('Id', '')))
                and state.get('Status') == 'running' and state.get('Running') is True
                and all(state.get(flag) is False for flag in ('Paused', 'Restarting', 'Dead'))
                and type(state.get('Pid')) is int and state['Pid'] > 0)


def _observe_matching_runner(client, root: Path, host_root: str, job: dict, deadline: float) -> bool:
    daemon = _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id'))
    try:
        rows = client.containers.list(all=True, limit=1001, sparse=True,
            filters={'name': '^/?aava-(update|rollback)-' + job['job_id'][:12] + '$'})
        _within_budget(deadline)
        if len(rows) > 1000:
            raise Blocked('Docker returned too many containers to verify this job safely.')
        for container in rows:
            _within_budget(deadline)
            if hasattr(container, 'reload'):
                container.reload()
            _within_budget(deadline)
            if _matching_running(container.attrs, job['job_id'], host_root):
                if _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id')) != daemon:
                    raise Blocked('The Docker connection changed while AVA checked this job.')
                return True
        return False
    except Blocked:
        raise
    except Exception:
        raise Blocked('Docker could not verify this job’s current runner. Refresh this job.') from None


def _prove_no_runners(client, job_id: str, host_root: str, deadline: float):
    try:
        _within_budget(deadline)
        containers = client.containers.list(all=True, limit=1001, sparse=True)
        _within_budget(deadline)
        if len(containers) > 1000:
            raise Blocked('This server has too many containers for AVA to check them all safely. 1. Open the Interrupted updates guide. 2. Follow its host checks for this job.')
        for container in containers:
            _within_budget(deadline)
            # Sparse enumeration avoids the SDK performing an unbounded hidden
            # series of inspect calls. Check the total budget between each one.
            if hasattr(container, 'reload'):
                container.reload()
            _within_budget(deadline)
            attrs = container.attrs
            if not isinstance(attrs, dict) or not attrs.get('Name'):
                raise Blocked('Docker returned an incomplete list of containers. 1. Check the Docker connection on Home. 2. Refresh Recent Runs and try again.')
            name = str(attrs.get('Name') or '').lstrip('/')
            env = {}
            for item in (attrs.get('Config', {}).get('Env') or []):
                if isinstance(item, str) and '=' in item:
                    key, value = item.split('=', 1)
                    env[key] = value
            matching = (env.get('AAVA_UPDATE_JOB_ID') == job_id or
                        name in {'aava-update-' + job_id[:12], 'aava-rollback-' + job_id[:12]})
            if matching:
                error = MatchingRunningJob if _matching_running(attrs, job_id, host_root) else Blocked
                raise error('Docker still has a container for this job and it could run again. 1. Follow the job in Recent Runs until Docker removes the container. 2. If it stays there, follow the host checks in Interrupted updates.')
            runner = (name.startswith(('aava-update-', 'aava-rollback-')) or
                      env.get('AAVA_UPDATE_MODE') in {'run', 'rollback'})
            if runner:
                state = attrs.get('State', {}).get('Status')
                project = env.get('PROJECT_ROOT')
                if project is None or project == host_root:
                    if state not in {'exited', 'dead'}:
                        raise Busy('Another update may still be using this installation. 1. Follow its progress in Recent Runs. 2. If you cannot identify it, follow the host steps in Interrupted updates.')
    except Blocked:
        raise
    except Exception:
        raise Blocked('Docker could not check every container. 1. Check the Docker connection on Home. 2. Refresh Recent Runs and try again.') from None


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
            raise OutcomeUnknown('It is uncertain whether cancellation was saved. 1. Refresh this exact job in Recent Runs. 2. Read its latest status before taking another action.') from None
        raise
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _quiet_starting_files(path: Path, job: dict) -> dict:
    """Check the reservation, log and any partial writes for this exact job."""
    cutoff = time.time() - 600
    recent = "This job has had activity within 10 minutes. 1. Follow it in Recent Runs. 2. Refresh and try cancellation after 10 quiet minutes."
    invalid = "AVA could not check when this job last changed. 1. Open Recent Runs and refresh. 2. If it still looks stuck, follow the host steps in Interrupted updates."
    for field in ("started_at", "heartbeat_at"):
        value = job.get(field)
        if field == "heartbeat_at" and value is None:
            continue
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError
            if stamp.timestamp() > cutoff:
                raise Blocked(recent)
        except (TypeError, AttributeError, ValueError, OverflowError, OSError):
            raise Blocked(invalid) from None
    snapshot = {}
    try:
        with os.scandir(path.parent) as files:
            for index, entry in enumerate(files):
                if index >= 10000:
                    raise Blocked(invalid)
                if not entry.name.startswith((job["job_id"] + ".", ".preflight-" + job["job_id"] + ".")):
                    continue
                item = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(item.st_mode):
                    raise Blocked(invalid)
                if item.st_mtime > cutoff:
                    raise Blocked(recent)
                snapshot[entry.name] = (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
    except OSError:
        raise Blocked(invalid) from None
    if path.name not in snapshot:
        raise Blocked(invalid)
    return snapshot


def cancel_stopped_job(root: Path, host_root: str, job_id: str, expected_state: str,
                       *, actor: str, client, verify_only: bool = False, deadline=None) -> dict:
    if not re.fullmatch(r'[0-9a-f]{32}', job_id) or not re.fullmatch(r'[0-9a-f]{64}', expected_state):
        raise Blocked('AVA could not identify the job you selected. 1. Refresh Recent Runs. 2. Select the job again.')
    directory = root / '.agent/updates'
    path = directory / 'jobs' / (job_id + '.json')
    with file_lock(directory / 'control.lock',
                   'This installation is preparing or running an update. 1. Follow its progress in Recent Runs. 2. Refresh when it finishes.', create=True):
        job = read_job(path, job_id)
        if job.get('status') == 'cancelled' and job.get('cancellation', {}).get('from_state') == expected_state:
            return job
        if state_hash(job) != expected_state:
            raise Blocked('The job changed after you opened it. 1. Refresh Recent Runs. 2. Review its latest status before deciding whether to cancel.')
        starting = job.get("status") == "starting"
        running = (job.get("status") == "running" and job.get("pre_update_branch")
                   and job.get("backup_dir_rel") and job.get("started_at"))
        if (not (starting or running) or job.get("repo_root") != host_root
                or job.get("type", "update" if starting else None) not in {"update", "rollback"}):
            raise Blocked("AVA could not identify an interrupted update for this installation. 1. Refresh Recent Runs. 2. If the job still blocks updates, follow the host steps in Interrupted updates.")
        activity = _quiet_starting_files(path, job) if starting else None
        with file_lock(directory / 'update.lock',
                       'An update or rollback is using this installation. 1. Wait for it to finish. 2. Refresh Recent Runs and try again.', create=starting):
            deadline = time.monotonic() + 8 if deadline is None else deadline
            daemon = _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id'))
            _prove_no_runners(client, job_id, host_root, deadline)
            _prove_no_runners(client, job_id, host_root, deadline)
            if _prove_installation(client, root, host_root, deadline, recorded_daemon=job.get('runner_daemon_id')) != daemon:
                raise Blocked('The Docker connection changed during the check. 1. Reconnect to the original server. 2. Refresh Recent Runs.')
            if state_hash(read_job(path, job_id)) != expected_state:
                raise Blocked('The job changed while AVA was checking it. 1. Refresh Recent Runs. 2. Review the latest result.')
            if starting and _quiet_starting_files(path, job) != activity:
                raise Blocked("This job changed while AVA was checking Docker. 1. Follow the job in Recent Runs. 2. Try again after 10 quiet minutes.")
            _within_budget(deadline)
            if verify_only:
                return job
            now = datetime.now(timezone.utc).isoformat()
            result = dict(job, status='cancelled', finished_at=now,
                          failure_reason='An administrator cancelled this job after AVA checked that the updater had stopped.',
                          cancellation={'actor': actor, 'at': now, 'from_state': expected_state,
                                        'daemon_id': daemon, 'runner_absent': True})
            _atomic_write(path, result)
            return result


def reconcile_job(root: Path, host_root: str, job_id: str, expected_state: str, *, client) -> dict:
    """Observe under the same leases and proofs, without changing a job record."""
    checked = datetime.now(timezone.utc).isoformat()
    try:
        if not re.fullmatch(r'[0-9a-f]{32}', job_id):
            raise Blocked('AVA could not identify the job you selected. Refresh Recent Runs.')
        saved = read_job(root / '.agent/updates/jobs' / (job_id + '.json'), job_id)
        if saved.get('status') in {'success', 'failed', 'validation_failed', 'cancelled'}:
            return {'state': 'terminal', 'status': saved['status'], 'can_cancel': False,
                    'checked_at': checked, 'detail': 'This update has a saved terminal result.'}
        deadline = time.monotonic() + 8
        if _observe_matching_runner(client, root, host_root, saved, deadline):
            return {'state': 'running', 'can_cancel': False, 'checked_at': checked,
                    'detail': 'AVA observed the matching updater still running. Follow this job’s output.'}
        job = cancel_stopped_job(root, host_root, job_id, expected_state,
                                 actor='', client=client, verify_only=True, deadline=deadline)
        if job.get('status') in {'success', 'failed', 'validation_failed', 'cancelled'}:
            return {'state': 'terminal', 'status': job['status'], 'can_cancel': False,
                    'checked_at': checked, 'detail': 'This update has a saved terminal result.'}
        return {'state': 'stopped', 'can_cancel': job.get('status') in {'starting', 'running'},
                'checked_at': checked, 'detail': 'AVA checked that no updater is running for this job.'}
    except MatchingRunningJob as error:
        return {'state': 'running', 'can_cancel': False, 'checked_at': checked, 'detail': str(error)}
    except Blocked as error:
        return {'state': 'unknown', 'can_cancel': False, 'checked_at': checked, 'detail': str(error)}
