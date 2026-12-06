from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal, get_principal
from services.route_policy import ADMIN, AUTHENTICATED, PUBLIC, cap, enforce, policy, policy_of, router_policy, service


def app_for(principal=None):
    app=FastAPI(dependencies=[Depends(enforce)])
    if principal:
        app.dependency_overrides[get_principal]=lambda: principal
    router=APIRouter()
    @router.get("/read")
    @policy(cap("calls.read"))
    def read(): return True
    @router.get("/dial")
    @policy(cap("outbound.call"))
    def dial(): return True
    @router.get("/user")
    @policy(AUTHENTICATED)
    def user(): return True
    @router.get("/tool")
    @policy(service("assistant"))
    def tool(): return True
    @router.get("/health")
    @policy(PUBLIC)
    def health(): return True
    @router.get("/declared-admin")
    def declared(): return True
    router_policy(router, ADMIN)
    app.include_router(router)
    @app.get("/undeclared")
    def undeclared(): return True
    return app


def test_public_credentials_optional_but_private_routes_authenticate():
    client=TestClient(app_for())
    assert client.get("/health").status_code==200
    assert client.get("/read").status_code==401
    assert client.get("/undeclared").status_code==401


def test_declared_capabilities_and_runtime_default():
    user=Principal("user","staff","staff",frozenset({"calls.read"}),False)
    app=app_for(user)
    client=TestClient(app)
    assert client.get("/read").status_code==200
    assert client.get("/declared-admin").status_code==403
    assert client.get("/undeclared").status_code==403
    assert policy_of(app.routes[-1]) is None
    admin=Principal("user","admin","admin",frozenset({"calls.read"}),True)
    client=TestClient(app_for(admin))
    assert client.get("/undeclared").status_code==200
    assert client.get("/dial").status_code==403
    assert client.get("/tool").status_code==403


def test_service_only_allowed_on_listed_routes():
    agent=Principal("service","assistant","assistant",frozenset({"calls.read"}),False)
    client=TestClient(app_for(agent))
    assert client.get("/tool").status_code==200
    for path in ("/user","/declared-admin","/undeclared","/read"):
        assert client.get(path).status_code==403


def test_router_default_does_not_authorize_future_undeclared_router():
    from fastapi.routing import iter_route_contexts
    app=app_for()
    records={r.path:policy_of(r.route) for r in iter_route_contexts(app.routes) if hasattr(r,'route')}
    assert records["/declared-admin"]==ADMIN
    assert records["/read"]==cap("calls.read")
    assert records["/undeclared"] is None
