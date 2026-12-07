"""Print the method, mounted path, and declared access policy for each Admin route."""
import sys
from pathlib import Path

from fastapi.routing import iter_route_contexts
from starlette.routing import WebSocketRoute

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from services.route_policy import policy_of


def methods_for(resolved):
    if isinstance(resolved.route, WebSocketRoute):
        return {"WS"}
    return resolved.methods or {"MOUNT"}


def inventory(app):
    for resolved in iter_route_contexts(app.routes):
        p = policy_of(resolved.route)
        value = "undeclared" if p is None else p.kind + (f"({','.join(p.names)})" if p.names else "")
        methods = methods_for(resolved)
        for method in sorted(methods):
            yield method, resolved.path, value


if __name__ == "__main__":
    from main import app
    for method, path, value in sorted(inventory(app), key=lambda r: (r[1], r[0])):
        print(f"{method:8} {path:65} {value}")
