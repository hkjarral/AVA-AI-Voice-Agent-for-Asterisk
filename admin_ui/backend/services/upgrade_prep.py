"""Bounded preparation reads only. No route, updater action, backup or record."""
import asyncio
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import signal
import sys
import threading

READ_BUDGET_SECONDS = 2.0
MAX_METADATA_BYTES = 256 * 1024
_READ_SLOT = threading.BoundedSemaphore(1)
_PARSER_BOOTSTRAP = """import sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import _parser_main
raise SystemExit(_parser_main(sys.argv[2:]))
"""


def _unavailable():
    return {'schema_version':1,'main':{'schema_version':1,'source_state':'unavailable'},
            'local':{'schema_version':1,'source_state':'unavailable'},'external_state':'not_checked'}


@lru_cache(maxsize=1)
def _canonical():
    backend = Path(__file__).resolve().parents[1]
    packaged = backend/'upgrade_prep_report.py'
    if packaged.is_file():
        path = packaged
    else:
        # Development uses the same source copied into the immutable image.
        path = backend.parent.parent/'cli/internal/prepare8/report.py'
        if not path.is_file():
            raise FileNotFoundError
    spec = importlib.util.spec_from_file_location('_canonical_upgrade_prep',path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _validate_inputs(value):
    if not isinstance(value,dict) or set(value) != {'schema_version','main','local','external_state'} or type(value['schema_version']) is not int or value['schema_version'] != 1 or value['external_state'] != 'not_checked':
        raise ValueError
    canonical = _canonical()
    for role in ('main','local'):
        source = value[role]
        if not isinstance(source,dict) or type(source.get('schema_version')) is not int or source['schema_version'] != 1:
            raise ValueError
        if source.get('source_state') == 'observed':
            canonical._config_metadata_model(source)
        elif set(source) != {'schema_version','source_state'} or source.get('source_state') not in ('unavailable','missing','invalid','changed','too_large'):
            raise ValueError
    return value


async def _finish(task):
    # Retain read admission through repeated cancellation and child cleanup.
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    try:
        return task.result()
    except (Exception,asyncio.CancelledError):
        return None


async def _read_parser(project_root):
    process = None
    complete = False
    try:
        backend = str(Path(__file__).resolve().parents[1])
        process = await asyncio.create_subprocess_exec(
            sys.executable,'-I','-B','-c',_PARSER_BOOTSTRAP,backend,os.fspath(project_root),
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,close_fds=True,start_new_session=True,
            env={'PATH':os.defpath,'LC_ALL':'C'},limit=MAX_METADATA_BYTES+1)
        output = bytearray()
        while True:
            chunk = await process.stdout.read(min(65536,MAX_METADATA_BYTES+1-len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_METADATA_BYTES:
                raise ValueError
        if await process.wait() != 0:
            raise ValueError
        result = _validate_inputs(json.loads(output))
        complete = True
        return result
    finally:
        if process is not None:
            if not complete:
                try:
                    os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await _finish(asyncio.create_task(process.wait()))


async def read_config_inputs(project_root):
    """One fixed parser child, with bounded output and cancellation draining.

    The budget starts before dispatch and includes spawn/read/wait. The slot is
    retained until cleanup ends, including a disconnect or repeated cancellation.
    Busy reads return unavailable; no unbounded thread/process queue is created.
    """
    if not _READ_SLOT.acquire(blocking=False):
        return _unavailable()
    work = None
    loop = asyncio.get_running_loop()
    deadline = loop.time()+READ_BUDGET_SECONDS
    try:
        work = asyncio.create_task(_read_parser(project_root))
        return await asyncio.wait_for(asyncio.shield(work),max(.001,deadline-loop.time()))
    except asyncio.CancelledError:
        if work is not None:
            work.cancel();await _finish(work)
        raise
    except Exception:
        if work is not None and not work.done():
            work.cancel();await _finish(work)
        return _unavailable()
    finally:
        if work is not None and not work.done():
            work.cancel();await _finish(work)
        _READ_SLOT.release()
