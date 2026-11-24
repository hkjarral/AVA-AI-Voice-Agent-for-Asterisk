# Add a read tool to the operator assistant

A tool receives the effective principal and a validated Pydantic argument model. It returns a typed projection of operator data. The dispatcher checks the capability before running the handler, validates the result, applies the shared redaction policy and enforces the response size limit.

## Implement and register

Choose the narrowest capability that permits the read. Reuse the existing store or service. Select the response fields explicitly, bound list sizes, and move blocking file or SQLite work to a worker thread. Give an unavailable resource a typed result so the assistant can explain it.

For example, this fixture returns the number of known agents from a fake inventory.

```python
from pydantic import BaseModel, Field

from assistant.registry import tool


class CountArgs(BaseModel):
    pass


class CountResult(BaseModel):
    count: int = Field(ge=0)


@tool("count_agents", capability="config.read", args=CountArgs, returns=CountResult,
      summary="Count agents in the inventory.")
async def count_agents(principal, args):
    return CountResult(count=await inventory.count())
```

Supply `inventory` from the same service used by the operator UI. Put the handler in one of the read-tool modules under `assistant/tools/`. The decorator registers its permission, argument model, result model and description together. If you create a new module, add its import name to the fixed built-in module list in `assistant/registry.py`.

## Verify the contract

Use `assistant.testing.FakePrincipal` with exactly the grants under test. Replace the inventory with an in-memory fake returning a known count. Exercise discovery and dispatch through `tool_schemas` and `call_tool`. Check that the permitted caller sees the schema and gets the expected result, a caller without the grant cannot invoke it, unknown arguments fail, and confidential fixture values never appear in the returned object or error. Add the name to the exact registry contents test when the tool is intended to ship.

Run `python -m pytest -q tests/assistant` from the Admin backend with the repository root on PYTHONPATH. The HTTP adapter takes its effective principal from the application's service policy. A request body supplies only tool arguments.

## Model round trips

Each request names the provider explicitly enabled in Providers. Ask starts with `model_binding: "auto"` to obtain a binding for that provider only. The engine checks the running configuration before it contacts the provider and returns an opaque binding for the provider, model and endpoint. Ask echoes that binding on each subsequent round before sending tool results. A binding expires when the engine restarts or that destination changes. If the selected model becomes unavailable, the operator sees the deterministic call explanation or the general model-availability message.

A model-backed call explanation requires a successful `get_call_stages` read for the selected call. An ordinary question without a selected call can finish without that read. Closing the drawer cancels its request. A browser or proxy disconnect stops the Admin tool loop, and the engine releases the completion slot when its client disconnects.

The dispatcher bounds each redacted result at 64 KiB. Oversized revision values carry a preview, `truncated: true`, and their original character count. A response that omits list entries reports `truncated: true` and the number `omitted`. Pagination cursors resume after the last returned row.
