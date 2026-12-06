import asyncio
from types import SimpleNamespace

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import auth
from services.config_actor import MIGRATION, SYSTEM, actor_from_user, actor_scope, current_actor
from services.revisions import Actor


def test_request_actor_reaches_sync_handlers_and_worker_threads():
    app = FastAPI(dependencies=[Depends(auth.config_actor_dependency)])
    app.dependency_overrides[auth.get_current_user] = lambda: SimpleNamespace(username="fixture-operator")

    @app.get("/sync")
    def sync_route():
        return current_actor().id

    @app.get("/worker")
    async def worker_route():
        return (await asyncio.to_thread(current_actor)).id

    with TestClient(app) as client:
        assert client.get("/sync").json() == "fixture-operator"
        assert client.get("/worker").json() == "fixture-operator"
    assert current_actor() == SYSTEM


def test_explicit_migration_actor_releases_context_on_failure():
    actor = actor_from_user(SimpleNamespace(username="fixture-operator"))
    assert actor == Actor("fixture-operator", "user")
    with actor_scope(actor):
        try:
            with actor_scope(MIGRATION):
                assert current_actor() == MIGRATION
                raise RuntimeError("fixture")
        except RuntimeError:
            pass
        assert current_actor() == actor
    assert current_actor() == SYSTEM
