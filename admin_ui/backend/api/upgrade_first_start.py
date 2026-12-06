"""Administrator-only advisory upgrade checklist."""
import asyncio
from fastapi import APIRouter, Depends, HTTPException, Response
from services import upgrade_first_start
from services.principal import Principal, get_principal
from services.route_policy import ADMIN, policy
router = APIRouter()

@router.get('/upgrade-first-start')
@policy(ADMIN)
async def status(response: Response, person: Principal = Depends(get_principal)):
    response.headers['Cache-Control'] = 'no-store'
    return await asyncio.to_thread(upgrade_first_start.read, person)

@router.post('/upgrade-first-start/acknowledge')
@policy(ADMIN)
async def acknowledge(response: Response, person: Principal = Depends(get_principal)):
    if person.kind != 'user' or not person.is_admin or person.on_behalf_of is not None:
        raise HTTPException(403, 'An authenticated administrator session is required')
    response.headers['Cache-Control'] = 'no-store'
    return await asyncio.to_thread(upgrade_first_start.acknowledge, person)
