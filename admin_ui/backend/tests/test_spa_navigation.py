"""Direct browser navigation and refresh through the mounted production Admin application."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from unittest.mock import patch

from test_no_secret_in_responses import BACKEND, REPO, _fixture, _isolate


def test_every_client_route_serves_the_shell_on_navigation_and_refresh(tmp_path):
    run = subprocess.run(
        [sys.executable, __file__, str(tmp_path)], cwd=tmp_path,
        env={"PYTHONPATH": os.pathsep.join(map(str, (BACKEND, REPO))), "PATH": os.defpath,
             "PYTHONDONTWRITEBYTECODE": "1", "PROJECT_ROOT": str(tmp_path), "TMPDIR": str(tmp_path),
             "AVA_BOT_ENABLED": "false"},
        capture_output=True, timeout=60, text=True,
    )
    assert run.returncode == 0, run.stderr[-1500:] or run.stdout[-1500:]


def exercise(root):
    from fastapi.testclient import TestClient

    frontend = REPO / "admin_ui/frontend"
    bundle = frontend / "dist"
    _fixture(root)
    if not (bundle / "index.html").is_file():
        # Backend-only checkouts still test routing with the shipped Vite shell.
        # The frontend build job also runs this check with its compiled assets.
        import shutil
        bundle = root / "static"
        shutil.copyfile(frontend / "index.html", bundle / "index.html")
        (bundle / "src").mkdir()
        shutil.copyfile(frontend / "src/main.tsx", bundle / "src/main.tsx")

    source = (frontend / "src/App.tsx").read_text()
    routes = set(re.findall(r'<Route\s+path="(/[^"]*)"', source))
    legacy = json.loads((frontend / "src/routes.7x.json").read_text())
    assert set(legacy) <= routes and "/mcp" in routes
    shell = (bundle / "index.html").read_bytes()
    asset = re.search(rb'<script\b[^>]*\bsrc="(/[^"]+)"', shell).group(1).decode()
    _isolate(root)
    from services import frontend_static, mcp_settings

    mount = frontend_static.mount_frontend
    with patch.object(frontend_static, "mount_frontend", lambda app, _: mount(app, bundle)):
        from main import app

    client = TestClient(app)
    for enabled in (False, True):
        with patch.object(mcp_settings, "is_enabled", return_value=enabled):
            for template in sorted(routes):
                path = re.sub(r":[^/]+", "fixture-agent", template)
                for headers in ({"Accept": "text/html"}, {"Accept": "text/html", "Cache-Control": "no-cache"}):
                    response = client.get(path, headers=headers, follow_redirects=False)
                    assert response.status_code == 200, (path, enabled, response.status_code)
                    assert response.content == shell and "no-cache" in response.headers["cache-control"], path
            resource = client.get(asset)
            assert resource.status_code == 200 and resource.content == (bundle / asset[1:]).read_bytes()
            assert client.post("/mcp", json={}).status_code == 405
            for accept in ("text/html", "text/event-stream"):
                probe = client.get("/api/v1/mcp", headers={"Accept": accept})
                assert probe.status_code == (405 if enabled else 404) and probe.content == b""


if __name__ == "__main__":
    exercise(Path(sys.argv[1]))
