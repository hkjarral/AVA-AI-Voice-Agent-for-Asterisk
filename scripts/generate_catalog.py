"""Validate the AVA agent catalog against the Admin routes and write catalog.json.

Run with the Admin backend Python environment:
    python scripts/generate_catalog.py          # write admin_ui/backend/catalog/catalog.json
    python scripts/generate_catalog.py --check  # fail if validation fails or the file is stale

Generation fails when a route is missing, an adapter policy is weaker than the
route's effective policy, a response path is unclassified (or a classification is
stale), the shared secret or caller-identity classifiers disagree with a class, or the
discover page without arguments grows past 80 % of its limit.
"""
import hashlib
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "admin_ui/backend"
CATALOG = BACKEND / "catalog"
OUTPUT = CATALOG / "catalog.json"


def _offline_app(scratch: Path):
    """Import the Admin app for its OpenAPI schema without touching real state or devices."""
    for name, value in {"AAVA_ADMIN_STATE_DIR": scratch / "state", "AGENTS_DB_PATH": scratch / "agents.db",
                        "AAVA_MODELS_DIR": scratch / "models", "AAVA_MEDIA_DIR": scratch / "media",
                        "CALL_HISTORY_DB_PATH": scratch / "call_history.db", "UVICORN_HOST": "127.0.0.1",
                        "JWT_SECRET": secrets.token_hex(32), "ENABLE_API_DOCS": "true"}.items():
        os.environ[name] = str(value)
    sys.path[:0] = [str(BACKEND), str(ROOT)]
    try:
        import fastapi  # noqa: F401
    except ImportError:
        sys.exit("catalog: run with the Admin backend Python environment (admin_ui/backend/requirements.txt)")
    import auth
    import settings
    from services import frontend_static

    auth.USERS_PATH = settings.USERS_PATH = str(scratch / "users.json")
    auth.FIRST_RUN_PASSWORD_PATH = str(scratch / ".first-run-password")
    auth.save_users({"admin": {"username": "admin", "hashed_password": "placeholder-not-a-hash"}})
    with patch.object(frontend_static, "mount_frontend", lambda app, _: None):
        from main import app
    return app


def _routes(app):
    from fastapi.routing import iter_route_contexts
    from services.route_policy import policy_of

    table = {}
    for resolved in iter_route_contexts(app.routes):
        for method in resolved.methods or ():
            table[f"{method} {resolved.path}"] = policy_of(resolved.route)
    return table


def _policy_text(rule):
    if rule is None:
        return "admin (default)"
    return rule.kind + (f"({','.join(rule.names)})" if rule.names else "")


def _weaker(adapter_policy, rule):
    """True when the adapter would admit a principal the route refuses."""
    if rule is None or rule.kind in ("admin", "session", "service", "token", "credential", "chat-approval", "public"):
        return True  # ADMIN (the default), session approval and service routes are not resources.
    if rule.kind == "authenticated":
        return False
    wanted = adapter_policy.removeprefix("cap:")
    return not (rule.kind == "cap" and (rule.names[0] == wanted
                                       or (rule.names[0] == "calls.read" and wanted == "calls.content")))


def _response_schema(openapi, route):
    method, path = route.split(" ", 1)
    operation = openapi["paths"].get(path, {}).get(method.lower(), {})
    content = operation.get("responses", {}).get("200", {}).get("content", {}).get("application/json", {})
    return content.get("schema") or {}


def build(app):
    from assistant.redaction import _identity_field, _private_field, field_kind
    from api import support
    from catalog import path_tuple, resources, schema_paths

    openapi = app.openapi()
    components = openapi.get("components", {}).get("schemas", {})
    policies = _routes(app)
    errors, entries, fingerprint = [], [], []
    for name, resource in resources().items():
        adapter = resource.adapter
        if resource.route not in policies:
            errors.append(f"{name}: route {resource.route} does not exist")
            continue
        rule = policies[resource.route]
        if _weaker(resource.policy, rule):
            errors.append(f"{name}: policy {resource.policy} is weaker than route policy {_policy_text(rule)}")
        route_schema = _response_schema(openapi, resource.route)
        route_paths = schema_paths(route_schema, components) if route_schema else set()
        emitted = schema_paths(adapter.result.model_json_schema(mode="serialization"))
        known = emitted | route_paths
        for path in sorted(known - adapter.FIELDS.keys()):
            errors.append(f"{name}: response path {path!r} is not classified")
        for path in sorted(adapter.FIELDS.keys() - known):
            errors.append(f"{name}: classified path {path!r} is not in the adapter or route schema")
        for path in sorted(known & adapter.FIELDS.keys()):
            cls, key_path = adapter.FIELDS[path], path_tuple(path)
            last = str(key_path[-1]) if key_path else ""
            # redact_for masks a value when any key on its path is private; it exempts this one flag.
            private = any(isinstance(key_path[i], str) and _private_field(key_path[:i + 1])
                          and key_path[i] != "has_secret_change" for i in range(len(key_path)))
            if private and cls not in ("secret", "drop"):
                errors.append(f"{name}: {path!r} is a secret by the shared classifier but classified {cls}")
            identity = field_kind(key_path) == "phone" or _identity_field(key_path) or support._identity_key(last)
            if identity and cls not in ("caller_pii", "secret", "drop"):
                errors.append(f"{name}: {path!r} is caller identity by the shared classifier but classified {cls}")
        entries.append({
            "name": name, "topic": resource.topic, "summary": resource.summary, "route": resource.route,
            "route_policy": _policy_text(rule), "policy": resource.policy, "audiences": list(resource.audiences),
            "params": adapter.params.model_json_schema(), "fields": dict(sorted(adapter.FIELDS.items())),
        })
        fingerprint.append([name, resource.route, _policy_text(rule), sorted(route_paths)])
    errors += brief_errors(entries)
    digest = hashlib.sha256()
    digest.update((CATALOG / "manifest.yaml").read_bytes())
    for source in sorted((CATALOG / "adapters").glob("*.py")):
        digest.update(source.name.encode() + b"\0" + source.read_bytes())
    digest.update(json.dumps(fingerprint, sort_keys=True).encode())
    document = {"version": digest.hexdigest(), "resources": entries}
    return errors, json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def brief_errors(entries):
    """The discover page without arguments must stay under 80 % of its limit; name the longest summaries."""
    from assistant.tools import catalog as tools

    rows = tools.brief_rows({e["name"]: e for e in entries})
    size, limit = tools.brief_bytes(rows), tools._BRIEF_BYTES
    if size <= 0.8 * limit:
        return []
    longest = sorted(entries, key=lambda e: -len(tools.brief_summary(e["summary"])))[:3]
    names = ", ".join(f"{e['name']} ({len(tools.brief_summary(e['summary']))} chars)" for e in longest)
    return [f"discover brief page is {size} of {limit} bytes, over 80 %; shorten the longest summaries: {names}"]


def main(argv):
    check = "--check" in argv
    with tempfile.TemporaryDirectory(prefix="ava-catalog-") as scratch:
        errors, text = build(_offline_app(Path(scratch)))
    for error in errors:
        print("catalog:", error, file=sys.stderr)
    if errors:
        return 1
    if check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != text:
            print("catalog: catalog.json is stale; run python scripts/generate_catalog.py", file=sys.stderr)
            return 1
        print("catalog: OK")
        return 0
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"catalog: wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
