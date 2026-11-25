"""An explicitly selected provider-neutral in-call callback-note producer."""

import asyncio
from src.core.callback_requests import Request, PENDING, ERROR
from src.tools.base import Tool, ToolCategory, ToolDefinition, ToolParameter


class RecordCallbackRequestTool(Tool):
    @property
    def definition(self):
        return ToolDefinition(
            name="record_callback_request",
            category=ToolCategory.BUSINESS,
            requires_channel=True,
            max_execution_time=4,
            description="Record a callback request only when this caller explicitly asks to be called back. Use confirmed details only; omit unknown optional fields. This does not place or schedule a call. The result is pending, not durable: do not say saved, confirmed or booked. The note is saved with normal Call History at call end; a restart can lose a pending request.",
            parameters=[
                ToolParameter(
                    "reason",
                    "string",
                    "What the caller wants a callback about (1–1000 characters).",
                    required=True,
                ),
                ToolParameter(
                    "caller_name", "string", "Caller-confirmed name, if supplied."
                ),
                ToolParameter(
                    "callback_number",
                    "string",
                    "Confirmed best number only if different; international format beginning +. Omit when unknown.",
                ),
                ToolParameter(
                    "due_at",
                    "string",
                    "Caller-confirmed specific time in ISO8601 with an explicit time-zone offset; omit rather than guess.",
                ),
            ],
        )

    async def execute(self, parameters, context):
        try:
            request = Request.model_validate(parameters).model_dump(mode="json")
            session = await context.get_session()
            from src.core.call_history import get_call_history_store_async

            history = await asyncio.wait_for(get_call_history_store_async(), 3)
            if not history._enabled or not getattr(history, "_callback_ready", False):
                return dict(ERROR)
            if not await asyncio.wait_for(
                history.callback_target_available(
                    session.history_record_id, session.call_id
                ),
                2,
            ):
                return dict(ERROR)
            if await context.get_tool_block_response("record_callback_request"):
                return dict(ERROR)
            return await context.session_store.queue_callback_request(
                context.call_id,
                context.caller_channel_id,
                session,
                request,
                context.tool_call_id,
            )
        except Exception:
            return dict(ERROR)
