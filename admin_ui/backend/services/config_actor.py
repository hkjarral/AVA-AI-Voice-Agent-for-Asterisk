"""Identity attached to configuration edits across request and worker boundaries."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar

from services.revisions import Actor


SYSTEM = Actor("system", "system")
MIGRATION = Actor("migration", "migration")
_actor = ContextVar("config_actor", default=SYSTEM)


def actor_from_user(user) -> Actor:
    return Actor(user.username, "user", getattr(user,"account_id",None))


def actor_from_principal(principal):
    return Actor(principal.name, "user", principal.id)


def current_actor() -> Actor:
    return _actor.get()


@contextmanager
def actor_scope(actor: Actor):
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)


def run_as_actor(actor, function, *args, **kwargs):
    """Carry only the initiating operator identity across a worker boundary."""
    with actor_scope(actor):
        return function(*args, **kwargs)


async def run_actor_io(function, *args, **kwargs):
    return await asyncio.to_thread(run_as_actor, current_actor(), function, *args, **kwargs)
