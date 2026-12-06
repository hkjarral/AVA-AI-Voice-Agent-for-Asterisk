"""Product notices for the reading account (What's new, upgrade and recovery notes)."""
from pydantic import BaseModel, ConfigDict

from catalog import adapter
from catalog.adapters import NoParams


class Notice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    kind: str | None = None
    title: str | None = None
    detail: str | None = None
    href: str | None = None
    severity: str | None = None
    created_at: str | None = None
    read: bool


class Notices(BaseModel):
    items: list[Notice]
    unread: int


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=Notices,
         fields={**{f"items[].{k}": "business" for k in Notice.model_fields}, "unread": "business"})
async def list_notices(actor, params: NoParams):
    from services import notices

    return Notices.model_validate(await notices.read(actor))
