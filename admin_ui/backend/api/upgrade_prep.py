"""Read-only legacy preparation report; no backup, record or update authority."""
import asyncio
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
import settings
from agents_store import DB_DEFAULT
from services import upgrade_prep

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
    return (settings.PROJECT_ROOT, os.getenv('AGENTS_DB_PATH', DB_DEFAULT),
            auth.USERS_PATH, upgrade_prep.installed_engine_profile())


@router.get('/8')
async def preparation_report(request: Request, _user=Depends(_enabled_legacy_user)):
    await _empty_request(request)
    selected = _selection()
    work = asyncio.create_task(upgrade_prep.read_installed_preparation_observations(
        *selected[:3], engine_profile=selected[3]))
    disconnected = asyncio.create_task(_disconnect(request))
    try:
        done, _ = await asyncio.wait((work, disconnected), return_when=asyncio.FIRST_COMPLETED)
        if disconnected in done:
            raise HTTPException(status_code=499, detail='Check cancelled')
        value = await work
        canonical = upgrade_prep._canonical()
        observations = value['observations']
        if selected != _selection():
            observations = {name:canonical._unchecked('input_changed')
                            for name in ('accounts','config_agents','active_calls')}
        report = canonical.build_report(observations)
        return JSONResponse(report, headers={'Cache-Control':'no-store'})
    finally:
        for task in (work, disconnected):
            if not task.done():
                task.cancel()
        await upgrade_prep._finish(work)
        await upgrade_prep._finish(disconnected)
