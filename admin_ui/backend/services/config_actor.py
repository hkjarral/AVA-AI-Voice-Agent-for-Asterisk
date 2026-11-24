"""Identity attached to configuration edits across request and worker boundaries."""

from contextlib import contextmanager
from contextvars import ContextVar

from services.revisions import Actor


SYSTEM = Actor("system", "system")
MIGRATION = Actor("migration", "migration")
_actor = ContextVar("config_actor", default=SYSTEM)


def actor_from_user(user) -> Actor:
    return Actor(user.username, "user")


def current_actor() -> Actor:
    return _actor.get()


@contextmanager
def actor_scope(actor: Actor):
    token = _actor.set(actor)
    try:
        yield
    finally:
        _actor.reset(token)
