import pytest
from fastapi import FastAPI

from tools.list_routes import inventory


def missing(app):
    return [f"{method} {path}" for method,path,policy in inventory(app) if policy=="undeclared"]


def test_inventory_names_an_undeclared_route():
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    @app.get("/fixture")
    def future_route(): return True
    assert missing(app)==["GET /fixture"]


def test_current_application_declares_all_routes(tmp_path,monkeypatch):
    from unittest.mock import patch
    from services import frontend_static
    import auth,settings
    monkeypatch.setattr(auth,"USERS_PATH",str(tmp_path/"users.json"))
    monkeypatch.setattr(settings,"USERS_PATH",auth.USERS_PATH)
    monkeypatch.setenv("ENABLE_API_DOCS","true")
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("fixture-password")}})
    static=tmp_path/"static"
    (static/"assets").mkdir(parents=True)
    (static/"index.html").write_text("fixture")
    actual=frontend_static.mount_frontend
    with patch.object(frontend_static,"mount_frontend",lambda app,_:actual(app,static)):
        from main import app
    assert missing(app)==[]
    routes={(method,path):value for method,path,value in inventory(app)}
    for pair in [("GET","/docs"),("GET","/redoc"),("GET","/openapi.json"),("POST","/api/config/import")]:
        assert routes[pair]=="admin"
    assert routes["GET","/v1/models"]=="credential(speech)"
    assert routes["POST","/api/system/live-status/publish"]=="credential(engine_push)"
    assert routes["GET","/api/calls/{record_id}/transcript"]=="cap(calls.content)"
    assert routes["GET","/api/changes"]=="cap(config.read)"

    from services.route_policy import PUBLIC_PATHS
    assert {path for (_, path), access in routes.items() if access == "public"} <= PUBLIC_PATHS

    assert routes["GET","/api/support/call-logs"] == "cap(calls.content)"
    assert routes["POST","/api/alerts/{id}/acknowledge"] == "admin"
    assert routes["POST","/api/home/checklist/dismiss"] == "admin"


def test_reviewed_routes_detect_new_missing_and_reclassified_permissions():
    from reviewed_access import differences

    entries = {("GET", "/fixture"): "cap(config.read)"}
    assert differences(entries, entries) == []
    narrowed = {("GET", "/fixture"): "admin"}
    assert differences(narrowed, entries)
    assert differences({}, entries)
    widened = {**entries, ("POST", "/future-setting"): "cap(config.read)"}
    assert differences(widened, entries)
    # Even editing the fixture cannot admit an unreviewed non-read method.
    assert any("non-read" in problem for problem in differences(widened, widened))
