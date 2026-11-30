"""Which Asterisk display groups the operator has switched on for curated reads."""
import asyncio

from pydantic import BaseModel

from catalog import Refused, adapter
from catalog.adapters import NoParams
from services import pbx_catalog_settings as settings


class CatalogSettings(BaseModel):
    version: int
    enabled: dict[str, bool]


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=CatalogSettings,
         fields={"version": "business", "enabled{}": "business"})
async def catalog_settings(actor, params: NoParams):
    # The route refuses every non-human principal, including linked chat.
    if getattr(actor, "kind", None) != "user":
        raise Refused("human_session")
    try:
        return CatalogSettings.model_validate(await asyncio.to_thread(settings.read))
    except settings.Unavailable:
        raise Refused("unavailable") from None

