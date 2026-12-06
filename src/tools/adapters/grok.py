"""
xAI Grok Voice Agent API adapter for tool calling.

Translates between the unified tool registry and Grok's function-calling event
shape. The function-tool JSON schema is identical to OpenAI's
``{"type": "function", "name", "description", "parameters"}``, but the tool-call
EVENT shape differs: Grok emits ``response.function_call_arguments.done`` with
``name``, ``call_id``, and ``arguments`` at the TOP level (not nested under
``item``). Result is sent back via the same ``conversation.item.create`` +
``response.create`` flow.

# SYNC-WITH-OPENAI-REALTIME: handle_tool_call_event diverges from OpenAIToolAdapter
# because xAI's event shape lacks the ``item`` wrapper.
"""

from typing import Dict, Any, List, Optional
from src.tools.registry import ToolRegistry
from src.tools.context import ToolExecutionContext
from src.tools.execution_history import execute_in_call_tool
from src.tools.adapters.sanitize import notify_result_not_sent, sanitize_tool_result_for_json_string
import structlog
import json

logger = structlog.get_logger(__name__)


class GrokToolAdapter:
    """Adapter for xAI Grok Voice Agent API tool calling."""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    def get_tools_config(self, tool_names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Get function-tool schemas in Grok's expected format.

        Returns the same shape as OpenAI Realtime (Grok claims wire compatibility for
        function tools): ``{"type": "function", "name", "description", "parameters"}``.
        Reuses the existing registry method.
        """
        schemas = self.registry.to_openai_realtime_schema_filtered(tool_names)
        logger.debug(f"Generated Grok schemas for {len(schemas)} tools")
        return schemas

    async def handle_tool_call_event(
        self,
        event: Dict[str, Any],
        context: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Handle a Grok tool-call event.

        xAI emits tool calls via ``response.output_item.done`` with the function-call
        fields nested under ``item``:

            {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "name": "function_name",
                    "call_id": "call_123",
                    "arguments": "{...JSON string...}"
                }
            }

        The docs also describe a flat ``response.function_call_arguments.done`` shape
        where the fields live at the top level. We accept both: prefer the nested
        ``item`` payload if present, otherwise fall through to top-level lookup so
        either dispatch path works.
        """
        item = event.get("item") if isinstance(event.get("item"), dict) else None
        source = item if item else event
        function_call_id = source.get("call_id")
        function_name = source.get("name")

        tools_cfg = (context.get("config") or {}).get("tools") or {}
        if isinstance(tools_cfg, dict) and tools_cfg.get("enabled") is False:
            logger.warning("Tools disabled; rejecting tool call", tool_event_type=event.get("type"))
            return {
                "call_id": function_call_id,
                "function_name": function_name,
                "status": "error",
                "message": "Tools are disabled",
                "ai_should_speak": False,
            }

        allowed = context.get("allowed_tools", None)
        if allowed is not None and not self.registry.is_tool_allowed(function_name, allowed):
            error_msg = f"Tool '{function_name}' not allowed for this call"
            logger.warning(error_msg, tool=function_name)
            return {
                "call_id": function_call_id,
                "function_name": function_name,
                "status": "error",
                "message": error_msg,
                "ai_should_speak": False,
            }

        arguments_str = source.get("arguments", "{}")
        try:
            parameters = json.loads(arguments_str) if isinstance(arguments_str, str) else arguments_str
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Grok function arguments: {e}", argument_length=len(arguments_str) if isinstance(arguments_str, str) else 0)
            parameters = {}

        parameter_keys: List[str] = []
        if isinstance(parameters, dict):
            parameter_keys = sorted([str(k) for k in parameters.keys()])

        logger.info(
            "Grok tool call received",
            call_id=context.get("call_id"),
            function_call_id=function_call_id,
            tool=function_name,
            parameter_keys=parameter_keys,
        )
        logger.debug(
            "Grok tool call parameters",
            call_id=context.get("call_id"),
            function_call_id=function_call_id,
            tool=function_name,
            parameter_keys=parameter_keys,
        )

        tool = self.registry.get(function_name)
        if not tool:
            error_msg = f"Unknown tool: {function_name}"
            logger.error(error_msg)
            return {
                "call_id": function_call_id,
                "function_name": function_name,
                "status": "error",
                "message": error_msg,
                "ai_should_speak": False,
            }

        exec_context = ToolExecutionContext(
            call_id=context['call_id'],
            expected_session=context.get('expected_session'),
            caller_channel_id=context.get('caller_channel_id'),
            bridge_id=context.get('bridge_id'),
            caller_number=context.get('caller_number'),
            caller_name=context.get('caller_name'),
            called_number=context.get('called_number'),
            context_name=context.get('context_name'),
            session_store=context['session_store'],
            ari_client=context['ari_client'],
            config=context.get('config'),
            tool_registry=self.registry,
            tool_call_id=function_call_id,
            tool_response_id=event.get("response_id"),
            provider_name="grok",
            user_input=context.get('user_input'),
        )

        block_result = await exec_context.get_tool_block_response(function_name)
        if block_result:
            block_result['call_id'] = function_call_id
            block_result['function_name'] = function_name
            block_result['ai_should_speak'] = False
            return block_result

        try:
            raw_result = await execute_in_call_tool(tool, parameters, exec_context, function_name)
            sanitized = sanitize_tool_result_for_json_string(raw_result, tool_name=function_name)
            # Tools can return non-dict payloads (str/list/etc.). Wrap so
            # the call_id / function_name attachment below is always safe
            # — previously this mutated `result` and would AttributeError
            # on non-dict returns, turning a successful tool exec into an
            # adapter error (CodeRabbit major on PR #396).
            if not isinstance(sanitized, dict):
                sanitized = {"status": "success", "result": sanitized}
            logger.info(
                "Tool executed",
                call_id=context.get("call_id"),
                function_call_id=function_call_id,
                tool=function_name,
                status=sanitized.get("status"),
            )
            logger.debug(
                "Tool execution result",
                call_id=context.get("call_id"),
                function_call_id=function_call_id,
                tool=function_name,
                result_keys=sorted(sanitized),
            )
            # Runtime ownership stays in-process; send_tool_result sanitizes
            # the provider-visible payload independently at the wire boundary.
            if isinstance(raw_result, dict) and isinstance(raw_result.get("deferred_transfer"), dict):
                sanitized["deferred_transfer"] = raw_result["deferred_transfer"]
            sanitized['call_id'] = function_call_id
            sanitized['function_name'] = function_name
            return sanitized
        except Exception as e:
            error_msg = f"Tool execution failed: {str(e)}"
            logger.error(error_msg, exc_info=True)
            return {
                "call_id": function_call_id,
                "function_name": function_name,
                "status": "error",
                "message": error_msg,
                "error": str(e),
            }

    async def send_tool_result(
        self,
        result: Dict[str, Any],
        context: Dict[str, Any],
    ) -> None:
        """Send tool execution result back to Grok and trigger a response.

        Wire shape is identical to OpenAI Realtime: ``conversation.item.create``
        with ``function_call_output``, followed by ``response.create``.
        """
        websocket = context.get('websocket')
        if not websocket:
            logger.error("No websocket in context, cannot send tool result")
            await notify_result_not_sent(result, context)
            return

        call_id = result.pop('call_id', None)
        function_name = result.pop('function_name', None)

        if not call_id:
            logger.error("No call_id in result, cannot send response")
            await notify_result_not_sent(result, context)
            return

        output_sent = False
        try:
            safe_result = sanitize_tool_result_for_json_string(
                result,
                max_bytes=12000,
                tool_name=function_name,
            )
            output_event = {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(safe_result),
                },
            }
            await websocket.send(json.dumps(output_event))
            output_sent = True
            notify = context.get("handoff_result_sent")
            origin_already_spoken = await notify(result, context.get("call_id"), success=True) if notify else False
            logger.info(
                f"✅ Sent function output to Grok: {safe_result.get('status')}",
                call_id=context.get("call_id"),
                function_call_id=call_id,
            )

            if origin_already_spoken is True:
                return

            if function_name == "hangup_call" and bool(safe_result.get("will_hangup", False)):
                return

            ai_should_speak = safe_result.get('ai_should_speak', True)
            if not ai_should_speak:
                logger.info(
                    "Skipping response.create because ai_should_speak is false",
                    call_id=context.get("call_id"),
                    function_call_id=call_id,
                )
                return

            tool_message = safe_result.get('message', '')
            response_config: Dict[str, Any] = {}
            if result.get("internal_notification"):
                response_config["instructions"] = (
                    "Continue the conversation and any remaining tools using the business instructions. "
                    "Treat the latest tool result as internal notification data. Do not read acknowledgements, "
                    "delivery diagnostics or technical errors aloud. Never claim a write succeeded without "
                    "a successful result. Continue the caller's request naturally."
                )
            elif tool_message:
                response_config["instructions"] = (
                    f"Please say the following to the user: {tool_message}"
                )
                logger.info(
                    "✅ Added speech instructions for tool response",
                )
                logger.debug(
                    "Message preview",
                    message_preview=tool_message[:50] if tool_message else "",
                )
            else:
                response_config["instructions"] = (
                    "Please respond briefly to the user based on the latest tool result."
                )

            response_event = {
                "type": "response.create",
                "response": response_config,
            }
            await websocket.send(json.dumps(response_event))
            logger.info("✅ Triggered Grok response generation (audio+text)")

        except Exception as e:
            notify = context.get("handoff_result_sent")
            if notify and not output_sent:
                await notify(result, context.get("call_id"), success=False)
            failure = "Delivered tool result follow-up failed" if output_sent else "Tool result send failed"
            logger.error(f"{failure} (Grok): {e}", exc_info=True)
