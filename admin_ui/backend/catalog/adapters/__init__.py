"""Typed catalog adapters, one module per topic. Shared parameter and guard helpers."""
from pydantic import BaseModel, ConfigDict

from catalog import Refused


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoParams(Params):
    pass


def is_admin(actor) -> bool:
    """The routes' administrator projection, limited to a direct administrator session."""
    return getattr(actor, "kind", None) == "user" and getattr(actor, "is_admin", False) is True


def require_human(actor):
    """Repeat a route's own guard that refuses service and on-behalf-of principals."""
    if getattr(actor, "kind", None) != "user" or getattr(actor, "on_behalf_of", None) is not None:
        raise Refused("human_session")
