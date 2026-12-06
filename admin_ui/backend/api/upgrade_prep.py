"""Read-only legacy preparation report; no backup, record or update authority."""
import asyncio
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
import settings
from agents_store import DB_DEFAULT
from services import upgrade_prep, upgrade_prep_gate as gate
from services import update_job_control

router = APIRouter()


async def _enabled_legacy_user(request: Request, user=Depends(auth.get_current_user)):
    # Every 7.x Web user is an administrator; no 8.x role model is imported.
    # The pre-existing global legacy dependency does not check disabled rows.
    if user.disabled:
        raise HTTPException(status_code=403, detail='Account access is unavailable')
    return user


async def _empty_request(request):
    if request.query_params:
        raise HTTPException(status_code=422, detail='This check does not accept request inputs')
    async def empty():
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(status_code=422, detail='This check does not accept request inputs')
    try:
        await asyncio.wait_for(empty(), timeout=.25)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=422, detail='This check does not accept request inputs') from None


async def _disconnect(request):
    while not await request.is_disconnected():
        await asyncio.sleep(.05)


def _selection():
    from agents_store import DB_DEFAULT
    return (settings.PROJECT_ROOT, os.getenv('AGENTS_DB_PATH', DB_DEFAULT),
            auth.USERS_PATH, upgrade_prep.installed_engine_profile())


@router.get('/8')
async def preparation_report(request: Request, _user=Depends(_enabled_legacy_user)):
    await _empty_request(request)
    selected = _selection()
    work = asyncio.create_task(gate.collect(*selected))
    disconnected = asyncio.create_task(_disconnect(request))
    try:
        done, _ = await asyncio.wait((work, disconnected), return_when=asyncio.FIRST_COMPLETED)
        if disconnected in done:
            raise HTTPException(status_code=499, detail='Check cancelled')
        value = await work
        if selected != _selection():
            raise HTTPException(409, gate.CHANGED)
        report = value['report']
        return JSONResponse(report, headers={'Cache-Control':'no-store'})
    finally:
        for task in (work, disconnected):
            if not task.done():
                task.cancel()
        await upgrade_prep._finish(work)
        await upgrade_prep._finish(disconnected)


async def _body(request, maximum=16384):
    if request.query_params:
        raise HTTPException(422, 'This check does not accept query inputs')
    raw = bytearray()
    try:
        async with asyncio.timeout(.5):
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw) > maximum:
                    raise HTTPException(422, 'Check request is too large')
    except TimeoutError:
        raise HTTPException(422, 'Check request is unavailable') from None
    return bytes(raw)


@router.put('/8/selection')
@update_job_control.serialized_submission(root_from=lambda: settings.PROJECT_ROOT)
async def preparation_selection(request: Request, _user=Depends(_enabled_legacy_user)):
    try:
        value = gate.canonical('record')._decode(await _body(request))
    except ValueError:
        raise HTTPException(422, 'Choose an update source again.') from None
    selected = gate.validate_selection(value)
    from api import system
    await system._update_docker_io(gate.save_selection, settings.PROJECT_ROOT, selected)
    return JSONResponse(selected, headers={'Cache-Control':'no-store'})


@router.post('/8/record')
@update_job_control.serialized_submission(root_from=lambda: settings.PROJECT_ROOT)
async def preparation_record(request: Request, _user=Depends(_enabled_legacy_user)):
    try:
        value = gate.canonical('record').validate_request(await _body(request))
    except ValueError:
        raise HTTPException(422, 'Check again before saving this preparation.') from None
    selected = _selection()
    result = await gate.create_record(*selected, value)
    if selected != _selection():
        raise HTTPException(409, gate.CHANGED)
    return JSONResponse(result, headers={'Cache-Control':'no-store'})
