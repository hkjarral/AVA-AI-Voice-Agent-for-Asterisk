"""Exercise the real ASGI policy for every mounted method, without executing mutations."""
import asyncio
from collections import Counter
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from unittest.mock import patch

from test_no_secret_in_responses import ASSET, BACKEND, REPO, _fixture, _isolate, _request


def test_every_route_with_six_authentication_identities(tmp_path):
    result = subprocess.run([sys.executable, __file__, str(tmp_path)], cwd=tmp_path,
        env={"PYTHONPATH":os.pathsep.join(map(str,(BACKEND,REPO))),"PYTHONDONTWRITEBYTECODE":"1",
             "TMPDIR":str(tmp_path),"PROJECT_ROOT":str(tmp_path),"PATH":os.defpath,"ENABLE_API_DOCS":"true"},
        capture_output=True, timeout=120)
    receipt = tmp_path / "route-access.json"
    assert receipt.is_file(), f"Route matrix worker exited {result.returncode}"
    report = json.loads(receipt.read_text())
    assert not report["errors"], "\n".join(report["errors"])
    assert result.returncode == 0
    print("Mounted route matrix", json.dumps(report["counts"], sort_keys=True))


def concrete(path):
    if path == "/assets":
        return ASSET
    if path == "/{full_path:path}":
        return "/index.html"
    return re.sub(r"\{[^}]+\}", "17", path)


def expected(identity, path, rule):
    service = path in {"/api/assistant/tools", "/api/assistant/tools/{name}"}
    if service or identity in ("assistant", "gateway"):
        return service and identity in ("assistant", "gateway")
    if identity == "api_token":
        return path == "/api/v1/openapi.json" or (path.startswith("/api/v1/") and rule == "cap(calls.read)")
    if rule == "public":
        return True
    if identity == "viewer":
        return rule in ("authenticated", "cap(calls.read)", "cap(config.read)")
    return rule == f"credential({identity})"


async def exercise(root, report):
    _fixture(root)
    _isolate(root)
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    from fastapi import Depends, HTTPException, Request
    from fastapi.routing import iter_route_contexts
    from services import api_tokens, frontend_static, route_policy
    from services.accounts import AccountStore
    from services.principal import get_principal
    from services.service_identities import issue_service_token
    import auth
    auth.save_users({})
    mount = frontend_static.mount_frontend
    with patch.object(frontend_static, "mount_frontend", lambda app, _: mount(app, root/"static")):
        from main import app

    store = AccountStore()
    viewer = store.create("matrix-viewer", secrets.token_urlsafe(24), "viewer")
    issued = api_tokens.issue(store,name="matrix-read",scopes=["calls.read"],expires_at=None,
                              actor="matrix-admin",creator_id=viewer.id)
    from api.live_status import _push_token
    identities = {
        "viewer": (auth.create_access_token({"sub":"u:"+viewer.id,"tv":viewer.token_version}), {}),
        "assistant": (issue_service_token("assistant"), {}),
        "gateway": (issue_service_token("gateway"), {"X-AVA-On-Behalf-Of":viewer.id}),
        "api_token": (issued["token"], {}),
        "speech": (os.environ["AAVA_SPEECH_API_KEY"], {}),
        "engine_push": (_push_token(), {}),
    }
    labels = []
    async def after_real_policy(request: Request, principal=Depends(get_principal)):
        await route_policy.enforce(request, principal)
        labels.append(request.scope["endpoint"])
        raise HTTPException(418, "Policy admitted the fixture")
    app.dependency_overrides[route_policy.enforce] = after_real_policy
    from tools.list_routes import inventory
    routes = {(r.path, method): r for r in iter_route_contexts(app.routes) for method in (r.methods or {"MOUNT"})}
    counts = {name: Counter() for name in identities}
    matrix = list(inventory(app))
    assert any(rule == "credential(speech)" for _, _, rule in matrix)
    assert {path for _,path,rule in matrix if rule.startswith("service(")} == {"/api/assistant/tools","/api/assistant/tools/{name}"}
    assert any(path == "/api/v1/calls/{id}" for _,path,_ in matrix)
    for method, path, rule in matrix:
        route = routes[path, method]
        if method != "MOUNT":
            if not any(dependency.call is route_policy.enforce for dependency in route.dependant.dependencies):
                report["errors"].append(f"{method} {path} lacks the application admission gate")
                continue
        elif path != "/assets":
            raise AssertionError("Unrecognized mounted resource")
        for identity, (token, headers) in identities.items():
            for actual_method in (("GET","HEAD") if method == "MOUNT" else (method,)):
                labels.clear()
                status, _ = await _request(app, concrete(path), token, method=actual_method, extra_headers=headers)
                allow = expected(identity, path, rule)
                if method == "MOUNT":
                    correct = status == 200 if allow else status in (401,403)
                elif allow:
                    correct = status == 418 and labels == [route.endpoint]
                else:
                    correct = status in (401,403) and not labels
                counts[identity]["admitted" if allow else "refused"] += 1
                if not correct:
                    report["errors"].append(f"{identity} {actual_method} {path} {rule} returned {status}")
    report["counts"] = {"registered":len(matrix),"per_identity":counts}
    assert {sum(group.values()) for group in counts.values()} == {len(matrix)+1}


if __name__ == "__main__":
    root = Path(sys.argv[1])
    receipt = {"errors":[], "counts":{}}
    try:
        asyncio.run(exercise(root, receipt))
    except Exception as exc:
        import traceback
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        receipt["errors"].append(f"{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}")
    (root / "route-access.json").write_text(json.dumps(receipt))
