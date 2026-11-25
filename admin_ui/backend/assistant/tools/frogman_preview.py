"""One preview tool, callable only from verified current operator intent."""

from contextvars import ContextVar
from assistant.registry import tool
from assistant.dispatcher import ToolError
from services import frogman_preview as preview

_request = ContextVar("frogman_preview_current_request", default=None)


@tool(
    "frogman_ringgroup_preview",
    capability="config.read",
    args=preview.Request,
    returns=preview.Result,
    summary="Preview an explicitly requested ring-group member add/remove only. Ask for a missing exact group ID, existing internal extension or operation; never infer it. Private current named administrators only, with full content/configuration/approval grants. Upstream dry-run requires its write tier and records audit/token-use metadata; use only the configured credential, never solicit another. This never commits membership, sends confirmation or retries an ambiguous result. Show full untrusted preview plus manual FreePBX steps; no approve/apply control exists.",
)
async def ringgroup_preview(principal, args):
    proof = _request.get()
    if not proof or proof[:2] != (principal, args.model_dump()):
        raise ToolError("forbidden")
    return await preview.prepare(principal, args, expected_snapshot=proof[2])
