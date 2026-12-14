"""Loopback LLM fixture for the isolated local_hybrid pilot."""

import json
import re

from aiohttp import web


async def respond(request):
    if request.method in ("GET", "HEAD") or not request.can_read_body:
        return web.json_response({"data": [{"id": "gpt-4o-mini"}]})
    payload = await request.json()
    turns = [m.get("content", "") for m in payload.get("messages", []) if m.get("role") == "user"]
    accepted = bool(turns and "blue" in re.findall(r"[a-z]+", str(turns[-1]).lower()))
    print(json.dumps({"recognized": accepted, "stream": bool(payload.get("stream"))}), flush=True)
    content = "Your blue bicycle is ready for pickup." if accepted else "Please try again."
    message = {"role": "assistant", "content": content}
    if not payload.get("stream"):
        return web.json_response({"choices": [{"message": message, "finish_reason": "stop"}]})
    chunks = [
        {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    return web.Response(
        text="".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n",
        content_type="text/event-stream",
    )


if __name__ == "__main__":
    app = web.Application(client_max_size=131072)
    app.router.add_route("*", "/{path:.*}", respond)
    web.run_app(app, host="127.0.0.1", port=18442, access_log=None)
