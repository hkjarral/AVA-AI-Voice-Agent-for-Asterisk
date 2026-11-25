"""Direct administrator-session controls for operator alert conditions."""
from contextlib import contextmanager
import sqlite3
from fastapi import APIRouter,Depends,HTTPException,Response
from pydantic import Field
from api.chat import approval_admin
from services import chat_alert_settings as settings
from services.principal import Principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL,policy

router=APIRouter(route_class=PrivateInputRoute)

class Update(settings.Strict):
    # Preserve omitted additive choices before the full Policy is validated in
    # configure; validating defaults here would reject legacy updates first.
    daily_time:str|None=Field(default=None,pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    registration_reads:bool=Field(default_factory=settings.Policy.model_fields['registration_reads'].default_factory)
    enabled:dict[settings.Kind,bool]=Field(default_factory=settings.Policy.model_fields['enabled'].default_factory)
    selected_extensions:list[str]=Field(default_factory=list,max_length=500)
    thresholds:settings.OperatorThresholds=Field(default_factory=settings.OperatorThresholds)
    expected:int=Field(ge=1,lt=2**63)

@contextmanager
def operation(response):
    response.headers['Cache-Control']='no-store'
    try:yield
    except settings.Stale:raise HTTPException(409,'Alert settings changed. Refresh alerts before editing again.') from None
    except (settings.Unavailable,sqlite3.Error,OSError):raise HTTPException(503,'AVA cannot read alert settings or eligible extensions. Check Agents and refresh alerts.') from None
    except ValueError:raise HTTPException(422,'Choose available alert kinds, current transfer extensions and limits within the displayed ranges.') from None

@router.get('/alert-settings')
@policy(SESSION_APPROVAL)
def read(response:Response,principal:Principal=Depends(approval_admin)):
    with operation(response):return settings.view()

@router.put('/alert-settings')
@policy(SESSION_APPROVAL)
def save(body:Update,response:Response,principal:Principal=Depends(approval_admin)):
    with operation(response):return settings.configure(body.model_dump(exclude={'expected'},exclude_unset=True),expected=body.expected,actor=principal)
