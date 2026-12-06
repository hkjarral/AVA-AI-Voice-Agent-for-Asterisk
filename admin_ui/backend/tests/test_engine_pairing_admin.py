"""Pairing topology and operator actions with synthetic mount inventories only."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TRUST = "/var/lib/ava-engine-trust"


def inventory():
    def container(name, rw):
        return {"Names": ["/"+name], "Mounts": [{"Type": "volume", "Name": "project_engine_trust",
                "Source": "/var/lib/docker/volumes/project_engine_trust/_data", "Destination": TRUST, "RW": rw}]}
    return [container("admin_ui", True), container("ai_engine", False)]


def test_install_and_upgrade_images_seed_shared_trust_regardless_of_start_order():
    compose = yaml.safe_load((ROOT/"docker-compose.yml").read_text())
    assert "engine_trust" in compose["volumes"]
    mounts = [(n,v) for n,s in compose["services"].items() for v in s.get("volumes",[]) if isinstance(v,str) and v.startswith("engine_trust:")]
    assert sorted(mounts) == [("admin_ui","engine_trust:"+TRUST+":rw"),("ai_engine","engine_trust:"+TRUST+":ro")]
    for file in ("Dockerfile","admin_ui/Dockerfile"):
        assert "install -d -m 0755 -o appuser -g appuser "+TRUST in (ROOT/file).read_text()


@pytest.mark.parametrize("case", ["healthy","engine_rw","missing","admin_ro","wrong_volume","bind_alias","other_rw","third_ro","engine_alias","unrelated"])
def test_observable_mount_topology(case):
    from services.pairing_checks import mount_status
    rows = inventory()
    if case == "engine_rw": rows[1]["Mounts"][0]["RW"] = True
    if case == "missing": rows[1]["Mounts"].clear()
    if case == "admin_ro": rows[0]["Mounts"][0]["RW"] = False
    if case == "wrong_volume": rows[1]["Mounts"][0]["Name"] = "other"
    if case in ("bind_alias","other_rw","third_ro","unrelated","engine_alias"):
        extra = deepcopy(rows[0]["Mounts"][0])
        extra["Destination"]="/alternate"
        if case == "third_ro": extra["RW"] = False
        if case == "bind_alias": extra.update(Type="bind",Name="")
        if case == "unrelated": extra.update(Name="unrelated",Source="/somewhere-else")
        if case == "engine_alias": rows[1]["Mounts"].append(extra)
        else: rows.append({"Names":["/some_other_service"],"Mounts":[extra]})
    assert mount_status(rows) == ("verified" if case in ("healthy","unrelated") else "unsafe")


def test_repair_refuses_unsafe_mount_and_never_reflects_client_input(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import engine_pairing as routes
    from services import engine_pairing, pairing_checks
    from services.route_policy import ADMIN, policy_of
    app=FastAPI();app.include_router(routes.router,prefix="/api/system")
    assert all(policy_of(r)==ADMIN for r in routes.router.routes)
    client=TestClient(app)
    monkeypatch.setattr(pairing_checks,"observe_mounts",lambda:"unsafe")
    monkeypatch.setattr(engine_pairing,"pairing_status",lambda:"paired")
    repair=Mock(return_value="paired")
    monkeypatch.setattr(engine_pairing,"repair_pairing",repair)
    assert client.get("/api/system/engine-pairing").json()=={"status":"unavailable","mounts":"unsafe"}
    assert client.post("/api/system/engine-pairing/repair").status_code==409
    repair.assert_not_called()
    monkeypatch.setattr(pairing_checks,"observe_mounts",lambda:"verified")
    monkeypatch.setattr(engine_pairing,"pairing_status",lambda:"not_paired")
    assert client.get("/api/system/engine-pairing").json()["status"]=="not_paired"
    assert pairing_checks.connection_check()["message"].startswith("Engine not paired")
    assert client.post("/api/system/engine-pairing/repair").json()=={"status":"paired","mounts":"verified"}
    repair.assert_called_once_with()


def test_connection_check_detects_real_file_permissions_and_repair_rejects_inputs(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import engine_pairing as routes
    from services import engine_pairing, pairing_checks
    private, trust = tmp_path/"private", tmp_path/"trust"
    private.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust/"admin.pub")
    monkeypatch.setattr(pairing_checks,"observe_mounts", lambda:"verified")
    assert engine_pairing.ensure_pairing() == "paired"
    assert pairing_checks.connection_check()["status"] == "ok"
    (trust/"admin.pub").chmod(0o666)
    check=pairing_checks.connection_check()
    assert check["status"] != "ok" and "permissions" in check["message"]
    app=FastAPI();app.include_router(routes.router,prefix="/api/system")
    client=TestClient(app);spy=Mock()
    monkeypatch.setattr(engine_pairing,"repair_pairing",spy)
    for url,options in (("/api/system/engine-pairing/repair?volume=elsewhere",{}),
                        ("/api/system/engine-pairing/repair",{"json":{"key":"arbitrary"}})):
        assert client.post(url,**options).status_code == 400
    spy.assert_not_called()
