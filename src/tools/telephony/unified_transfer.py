"""
Unified Transfer Tool - Transfer calls to configured PBX destinations.

This tool implements the canonical `blind_transfer` tool and replaces the legacy
`transfer_call` and `transfer_to_queue` tools with a single unified interface.
"""

from typing import Dict, Any, Optional, Tuple, List, Callable, Awaitable
import asyncio
import aiohttp
import structlog

from ..base import Tool, ToolDefinition, ToolParameter, ToolCategory
from ..context import ToolExecutionContext, StaleToolContextError
from .deferred_transfer import (
    build_deferred_transfer_action,
    build_deferred_transfer_result,
    store_pending_deferred_transfer,
    transfer_deferral_enabled,
)

logger = structlog.get_logger(__name__)


class UnifiedTransferTool(Tool):
    """
    Unified tool for transferring calls to various destinations:
    - Extensions: Direct SIP/PJSIP endpoints
    - Queues: ACD queues via FreePBX ext-queues context
    - Ring Groups: Ring groups via FreePBX ext-group context
    
    Note: Available destinations are configured in tools.transfer.destinations
    and validated at execution time.
    """
    
    @property
    def definition(self) -> ToolDefinition:
        """Return tool definition."""
        return ToolDefinition(
            name="blind_transfer",
            description=(
                "Blind transfer the caller to another configured destination. "
                "Supports configured extensions, queues, ring groups, and custom dialplan routes such as IVRs. "
                "Use a configured destination key from Tools -> Transfer Destinations. "
                "The system validates that the destination exists before transferring. "
                "Prefer exact destination keys exposed in the runtime prompt/context instead of inventing names."
            ),
            category=ToolCategory.TELEPHONY,
            requires_channel=True,
            max_execution_time=30,
            parameters=[
                ToolParameter(
                    name="destination",
                    type="string",
                    description=(
                        "Configured Transfer Destinations key or close match "
                        "(matched against destination key/description)."
                    ),
                    required=True
                )
            ]
        )

    @staticmethod
    def _normalize_text(value: str) -> str:
        return " ".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())

    @staticmethod
    def _resolve_dialplan_context(
        transfer_type: str,
        dest_config: Dict[str, Any],
        transfer_config: Dict[str, Any],
    ) -> str:
        configured = ""
        if isinstance(dest_config, dict):
            configured = str(dest_config.get("dialplan_context") or dest_config.get("context") or "").strip()
        if configured:
            return configured

        if transfer_type == "extension":
            return str((transfer_config or {}).get("extension_context") or "from-internal").strip() or "from-internal"
        if transfer_type == "queue":
            return str((transfer_config or {}).get("queue_context") or "ext-queues").strip() or "ext-queues"
        if transfer_type == "ringgroup":
            return str((transfer_config or {}).get("ringgroup_context") or "ext-group").strip() or "ext-group"
        return "from-internal"

    async def _defer_or_commit_transfer(
        self,
        *,
        context: ToolExecutionContext,
        source_tool: str,
        transfer_type: str,
        target: str,
        description: str,
        dialplan_context: str,
        destination_key: Optional[str] = None,
        priority: int = 1,
    ) -> Dict[str, Any]:
        session = await context.get_session()
        lock = getattr(session, "_transfer_dispatch_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            session._transfer_dispatch_lock = lock
        async with lock:
            if await context.session_store.get_by_call_id(context.call_id) is not session:
                return {"status": "failed", "message": "Call ownership changed."}
            return await self._prepare_transfer_locked(
                context=context, source_tool=source_tool, transfer_type=transfer_type,
                target=target, description=description, dialplan_context=dialplan_context,
                destination_key=destination_key, priority=priority)

    async def _prepare_transfer_locked(self, *, context, source_tool, transfer_type,
                                       target, description, dialplan_context,
                                       destination_key, priority):
        if transfer_deferral_enabled(context):
            try:
                session = await context.get_session()
                pending = getattr(session, "pending_deferred_transfer", None)
                if isinstance(pending, dict) and pending.get("kind") == "transfer":
                    pending_payload = pending.get("payload") if isinstance(pending.get("payload"), dict) else {}
                    same_pending_transfer = (
                        str(pending.get("transfer_type") or "").strip() == str(transfer_type or "").strip()
                        and str(pending.get("target") or "").strip() == str(target or "").strip()
                        and str(pending.get("dialplan_context") or "").strip() == str(dialplan_context or "").strip()
                        and pending_payload.get("priority", 1) == priority
                    )
                    if not same_pending_transfer:
                        logger.warning(
                            "Conflicting deferred transfer request while another transfer is pending",
                            call_id=context.call_id,
                            existing_action_id=pending.get("id"),
                            existing_target=pending.get("target"),
                            existing_transfer_type=pending.get("transfer_type"),
                            requested_target=target,
                            requested_transfer_type=transfer_type,
                        )
                        return {
                            "status": "failed",
                            "message": "A transfer is already pending. Please wait for it to complete.",
                        }
                    logger.info(
                        "Suppressing duplicate deferred transfer request",
                        call_id=context.call_id,
                        existing_action_id=pending.get("id"),
                        existing_target=pending.get("target"),
                        requested_target=target,
                    )
                    return build_deferred_transfer_result(
                        action=pending,
                        message=f"Transferring you to {pending.get('description') or description} now.",
                        extra={
                            "destination": pending.get("target") or target,
                            "type": pending.get("transfer_type") or transfer_type,
                            "duplicate_suppressed": True,
                        },
                    )
            except Exception:
                logger.debug("Failed to check duplicate deferred transfer", call_id=context.call_id, exc_info=True)

        action = build_deferred_transfer_action(
            source_tool=source_tool,
            commit_tool="blind_transfer",
            transfer_type=transfer_type,
            target=target,
            description=description,
            dialplan_context=dialplan_context,
            destination_key=destination_key,
            payload={"priority": priority},
        )

        if transfer_deferral_enabled(context):
            if source_tool == "blind_transfer" and context.tool_response_id:
                action["_tool_response_id"] = context.tool_response_id
            action["_preparing"] = True
            preparation_owner = await context.get_session()
            try:
                try:
                    status, _ = await store_pending_deferred_transfer(context, action)
                except RuntimeError:
                    return {"status": "failed", "message": "Call no longer admits a transfer."}
                if status != "armed":
                    return {"status": "failed", "message": "Call no longer admits a transfer."}
                await self._maybe_start_predial_transfer(context, action)
                try:
                    session = await context.get_session()
                except StaleToolContextError:
                    return {"status": "failed", "message": "Call ownership changed."}
                if (not session or session.cleanup_in_progress or session.cleanup_completed
                        or (session.pending_deferred_transfer or {}).get("id") != action["id"]):
                    return {"status": "failed", "message": "Transfer was cancelled or call ownership changed."}
                action["_preparing"] = False
                status, _ = await store_pending_deferred_transfer(context, action, session=session)
                if status != "armed":
                    return {"status": "failed", "message": "Transfer was cancelled or call ownership changed."}
                return build_deferred_transfer_result(
                    action=action,
                    message=f"Transferring you to {description} now.",
                    extra={
                        "destination": target,
                        "type": transfer_type,
                    },
                )
            except asyncio.CancelledError:
                await self._retire_cancelled_preparation(context, preparation_owner, action)
                raise

        action["_immediate"] = True
        owner = await context.get_session()
        result = await self.commit_deferred_action(action, context)
        if result.get("handoff_indeterminate"):
            engine = getattr(context.ari_client, "engine", None)
            observer = getattr(engine, "_observe_uncertain_dialplan_handoff", None)
            if callable(observer):
                engine._fire_and_forget_for_call(context.call_id, observer(owner),
                    name=f"immediate-transfer-reconcile-{context.call_id}")
        return result

    async def _retire_cancelled_preparation(self, context, session, action):
        """Release this reservation; keep a cleanup owner for any known predial leg."""
        from src.core.session_store import SessionStore
        if not isinstance(context.session_store, SessionStore):
            return
        active = session.current_action or {}
        channel_id = (active.get("predial_channel_id")
                      if active.get("deferred_action_id") == action["id"] else None)
        engine = getattr(context.ari_client, "engine", None)
        on_cancel = None
        if channel_id:
            if not (callable(getattr(engine, "register_predial_transfer_channel", None))
                    and callable(getattr(engine, "_schedule_deferred_predial_forced_hangup_retry", None))):
                return  # Retain the known leg until a cleanup owner is available.
            def on_cancel():
                engine.register_predial_transfer_channel(context.call_id, channel_id)
                engine._schedule_deferred_predial_forced_hangup_retry(
                    call_id=context.call_id, channel_id=channel_id)
        await context.session_store.cancel_deferred_transfer(session, action["id"], on_cancel=on_cancel)

    def _deferred_strategy(self, context: ToolExecutionContext) -> str:
        transfer_config = context.get_config_value("tools.transfer") or {}
        if not isinstance(transfer_config, dict):
            return "drain_then_dial"
        strategy = str(transfer_config.get("deferred_strategy") or "drain_then_dial").strip().lower()
        if strategy in {"predial", "pre_dial", "pre-dial", "predial_then_bridge"}:
            return "predial_then_bridge"
        return "drain_then_dial"

    def _predial_endpoint_for_action(self, action: Dict[str, Any]) -> str:
        target = str(action.get("target") or "").strip()
        dialplan_context = str(action.get("dialplan_context") or "").strip()
        if not target or not dialplan_context:
            return ""
        return f"Local/{target}@{dialplan_context}"

    def _caller_id_for_predial(self, context: ToolExecutionContext) -> str:
        number = str(context.caller_number or "").strip()
        name = str(context.caller_name or "").strip()
        if name and number:
            safe_name = name.replace('"', "").replace("<", "").replace(">", "").strip()
            return f'"{safe_name}" <{number}>'
        return number or name or ""

    async def _maybe_start_predial_transfer(
        self,
        context: ToolExecutionContext,
        action: Dict[str, Any],
    ) -> None:
        if action.get("transfer_type") == "dialplan" or self._deferred_strategy(context) != "predial_then_bridge":
            return

        endpoint = self._predial_endpoint_for_action(action)
        if not endpoint:
            logger.warning("Predial transfer skipped - endpoint unavailable", call_id=context.call_id, action=action)
            return

        app = str(context.get_config_value("asterisk.app_name", "asterisk-ai-voice-agent") or "asterisk-ai-voice-agent")
        transfer_config = context.get_config_value("tools.transfer") or {}
        try:
            dial_timeout_sec = int((transfer_config if isinstance(transfer_config, dict) else {}).get("predial_timeout_seconds", 30) or 30)
        except (TypeError, ValueError):
            dial_timeout_sec = 30

        destination_key = str(action.get("destination_key") or action.get("target") or "").strip()
        try:
            session = await context.get_session()
            if (not session or session.cleanup_in_progress or session.cleanup_completed
                    or (session.pending_deferred_transfer or {}).get("id") != action.get("id")):
                return
            marker = {
                "type": "predial_transfer",
                "deferred_action_id": action.get("id"),
                "destination_key": destination_key,
                "target": action.get("target"),
                "target_name": action.get("description"),
                "transfer_type": action.get("transfer_type"),
                "dialplan_context": action.get("dialplan_context"),
                "endpoint": endpoint,
                "answered": False,
                "ready_to_bridge": False,
                "bridged": False,
            }
            from src.core.session_store import SessionStore
            if isinstance(context.session_store, SessionStore):
                if not await context.session_store.update_deferred_predial(session, action["id"], marker, begin=True):
                    return
            else:
                session.current_action = marker
                await context.session_store.upsert_call(session)
        except Exception:
            logger.debug("Failed to persist predial transfer action state", call_id=context.call_id, exc_info=True)
            return

        try:
            result = await context.ari_client.send_command(
                method="POST",
                resource="channels",
                allow_redirects=False,
                data={
                    "variables": {
                        "AGENT_ACTION": "predial_transfer",
                        "AGENT_CALL_ID": context.call_id,
                        "AGENT_TARGET": str(action.get("target") or ""),
                        "AAVA_TRANSFER_DESTINATION_KEY": destination_key,
                    }
                },
                params={
                    "endpoint": endpoint,
                    "app": app,
                    "appArgs": f"predial-transfer,{context.call_id},{destination_key},{action['id']}",
                    "callerId": self._caller_id_for_predial(context),
                    "timeout": dial_timeout_sec,
                },
            )
        except (aiohttp.ClientConnectorError, aiohttp.InvalidURL):
            from src.core.session_store import SessionStore
            if isinstance(context.session_store, SessionStore):
                await context.session_store.retire_failed_predial(session, action.get("id"))
            else:
                session.current_action = None
                await context.session_store.upsert_call(session)
            logger.warning("Predial originate could not be dispatched", call_id=context.call_id, exc_info=True)
            return
        except Exception:
            logger.warning("Predial transfer originate failed", call_id=context.call_id, endpoint=endpoint, exc_info=True)
            return

        if not isinstance(result, dict) or not result.get("id"):
            logger.warning("Predial transfer originate returned no channel", call_id=context.call_id, endpoint=endpoint, response=result)
            if not (isinstance(result, dict) and (result.get("request_started") is False
                    or isinstance(result.get("status"), int) and 400 <= result["status"] < 500)):
                return  # No channel ID is not proof that a possibly submitted POST was rejected.
            from src.core.session_store import SessionStore
            if isinstance(context.session_store, SessionStore):
                await context.session_store.retire_failed_predial(session, action.get("id"))
            elif isinstance(session.current_action, dict) and session.current_action.get("deferred_action_id") == action.get("id"):
                session.current_action = None
                await context.session_store.upsert_call(session)
            return

        predial_channel_id = str(result["id"])
        from src.core.session_store import SessionStore
        if isinstance(context.session_store, SessionStore):
            published = await context.session_store.update_deferred_predial(
                session, action["id"], {"predial_channel_id": predial_channel_id})
        else:
            latest = await context.session_store.get_by_call_id(context.call_id)
            published = (latest is session and not session.cleanup_in_progress and not session.cleanup_completed
                         and (session.pending_deferred_transfer or {}).get("id") == action.get("id")
                         and (session.current_action or {}).get("deferred_action_id") == action.get("id"))
        if not published:
            engine = getattr(context.ari_client, "engine", None)
            if engine and hasattr(engine, "_unregister_predial_transfer_channel"):
                engine._unregister_predial_transfer_channel(predial_channel_id)
            retained = engine and callable(getattr(engine, "_schedule_deferred_predial_forced_hangup_retry", None))
            if retained:
                engine.register_predial_transfer_channel(context.call_id, predial_channel_id)
                engine._schedule_deferred_predial_forced_hangup_retry(call_id=context.call_id, channel_id=predial_channel_id)
            accepted = await context.ari_client.hangup_channel(predial_channel_id)
            if retained and accepted is True:
                engine._release_deferred_predial_hangup_ownership(predial_channel_id)
            return
        action["payload"] = {
            **(action.get("payload") if isinstance(action.get("payload"), dict) else {}),
            "predial": {
                "enabled": True,
                "endpoint": endpoint,
                "channel_id": predial_channel_id,
                "destination_key": destination_key,
            },
        }
        try:
            if not isinstance(context.session_store, SessionStore):
                session.current_action["predial_channel_id"] = predial_channel_id
                await context.session_store.upsert_call(session)
            engine = getattr(context.ari_client, "engine", None)
            if engine and hasattr(engine, "register_predial_transfer_channel"):
                engine.register_predial_transfer_channel(context.call_id, predial_channel_id)
        except Exception:
            logger.debug("Failed to register predial transfer channel", call_id=context.call_id, predial_channel_id=predial_channel_id, exc_info=True)

        logger.info(
            "Predial transfer leg originated",
            call_id=context.call_id,
            endpoint=endpoint,
            predial_channel_id=predial_channel_id,
            destination_key=destination_key,
        )

    async def prepare_or_execute_extension_transfer(
        self,
        context: ToolExecutionContext,
        extension: str,
        description: str,
        *,
        source_tool: str = "blind_transfer",
        destination_key: Optional[str] = None,
        dest_config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        transfer_config = context.get_config_value("tools.transfer") or {}
        dialplan_context = self._resolve_dialplan_context(
            "extension",
            dest_config or {},
            transfer_config if isinstance(transfer_config, dict) else {},
        )
        return await self._defer_or_commit_transfer(
            context=context,
            source_tool=source_tool,
            transfer_type="extension",
            target=extension,
            description=description,
            dialplan_context=dialplan_context,
            destination_key=destination_key,
        )

    def _resolve_destination_key(self, destination: Any, destinations: Dict[str, Any]) -> Tuple[Optional[str], str]:
        raw = str(destination or "").strip()
        if not raw:
            return None, "empty_input"

        if raw in destinations:
            return raw, "exact_key"

        normalized = self._normalize_text(raw)

        # Case-insensitive exact key match.
        for key in destinations.keys():
            if self._normalize_text(key) == normalized:
                return str(key), "casefold_key"

        # Key prefix/contains matching.
        for key in destinations.keys():
            key_norm = self._normalize_text(key)
            if key_norm.startswith(normalized) or normalized in key_norm:
                return str(key), "partial_key"

        # Direct target number match (e.g., destination="6000" should map
        # to a configured key such as "support_agent" with target=6000).
        target_matches: List[str] = []
        for key, cfg in destinations.items():
            if not isinstance(cfg, dict):
                continue
            target_norm = self._normalize_text(str(cfg.get("target", "")))
            if target_norm and target_norm == normalized:
                target_matches.append(str(key))
        if len(target_matches) == 1:
            return target_matches[0], "exact_target"
        if len(target_matches) > 1:
            return None, "ambiguous_target"

        # Description prefix/contains matching.
        for key, cfg in destinations.items():
            if not isinstance(cfg, dict):
                continue
            description_norm = self._normalize_text(cfg.get("description", ""))
            if description_norm and (description_norm.startswith(normalized) or normalized in description_norm):
                return str(key), "partial_description"

        # Multi-word fallback (e.g., "live agent"): all tokens must match key or description.
        tokens = [t for t in normalized.split() if t]
        if tokens:
            token_matches = []
            for key, cfg in destinations.items():
                if not isinstance(cfg, dict):
                    continue
                haystack = f"{self._normalize_text(key)} {self._normalize_text(cfg.get('description', ''))}".strip()
                if all(token in haystack for token in tokens):
                    token_matches.append(str(key))
            if len(token_matches) == 1:
                return token_matches[0], "token_match"
            if len(token_matches) > 1:
                return None, "ambiguous_token_match"

        # Generic "human transfer" fallback:
        # If the user asks for a person/agent and exactly one extension destination exists,
        # use that destination.
        human_intent_tokens = {"agent", "human", "person", "representative", "rep", "operator", "live"}
        if any(t in human_intent_tokens for t in tokens):
            extension_keys = [
                str(key)
                for key, cfg in destinations.items()
                if isinstance(cfg, dict) and str(cfg.get("type", "")).strip().lower() == "extension"
            ]
            if len(extension_keys) == 1:
                return extension_keys[0], "single_extension_human_fallback"

        return None, "no_match"
    
    async def execute(
        self,
        parameters: Dict[str, Any],
        context: ToolExecutionContext
    ) -> Dict[str, Any]:
        """
        Execute transfer to the specified destination.
        
        Args:
            parameters: {destination: str}
            context: Tool execution context
        
        Returns:
            Dict with status and message
        """
        # Support both 'destination' (canonical) and 'target' (ElevenLabs uses this)
        destination = parameters.get('destination') or parameters.get('target')
        
        # Get destinations from config via context
        config = context.get_config_value("tools.transfer") or {}
        if isinstance(config, dict) and config.get("enabled") is False:
            logger.info("Unified transfer tool disabled by config", call_id=context.call_id)
            return {
                "status": "failed",
                "message": "Transfer service is disabled",
            }
        destinations = (config.get('destinations') or {}) if isinstance(config, dict) else {}
        if not destinations:
            logger.warning("Unified transfer tool not configured", call_id=context.call_id)
            return {
                "status": "failed",
                "message": "Transfer service is not available",
            }
        
        # Resolve exact / fuzzy destination name without hardcoded destination keys.
        if destination and destination not in destinations:
            matched, match_reason = self._resolve_destination_key(destination, destinations)
            if matched:
                dest_cfg = destinations.get(matched) if isinstance(destinations, dict) else {}
                logger.info(
                    "Resolved destination alias",
                    call_id=context.call_id,
                    original=destination,
                    matched=matched,
                    reason=match_reason,
                    matched_type=(dest_cfg or {}).get("type"),
                    matched_target=(dest_cfg or {}).get("target"),
                )
                destination = matched
            else:
                destination_debug = []
                for key, cfg in destinations.items():
                    if not isinstance(cfg, dict):
                        continue
                    destination_debug.append(
                        {
                            "key": str(key),
                            "type": str(cfg.get("type", "")),
                            "target": str(cfg.get("target", "")),
                            "description": str(cfg.get("description", ""))[:80],
                        }
                    )
                logger.warning(
                    "Transfer destination resolution failed",
                    call_id=context.call_id,
                    requested_destination=destination,
                    reason=match_reason,
                    configured_destinations=destination_debug[:12],
                )

        # Validate destination exists
        if destination not in destinations:
            available_keys = [str(k) for k in destinations.keys()]
            logger.error(
                "Invalid destination",
                call_id=context.call_id,
                destination=destination,
                available=available_keys,
            )
            available_hint = ", ".join(sorted(available_keys)[:12])
            message = f"Unknown destination: {destination}"
            if available_hint:
                message += f". Available destinations: {available_hint}"
            return {
                "status": "failed",
                "message": message
            }
        
        dest_config = destinations[destination] or {}
        transfer_type = dest_config.get('type')
        target = dest_config.get('target')
        description = dest_config.get('description', destination)
        
        logger.info(
            "Transfer requested",
            call_id=context.call_id,
            destination=destination,
            type=transfer_type,
            target=target
        )

        if transfer_type in {'vicidial_extension', 'vicidial_ingroup'}:
            from .vicidial import execute_vicidial_transfer

            return await execute_vicidial_transfer(
                context=context,
                destination={
                    **dest_config,
                    "type": transfer_type,
                    "description": description,
                },
            )
        
        dialplan_context = self._resolve_dialplan_context(
            str(transfer_type or ""),
            dest_config if isinstance(dest_config, dict) else {},
            config if isinstance(config, dict) else {},
        )

        # Route based on transfer type
        if transfer_type == 'extension':
            return await self._defer_or_commit_transfer(
                context=context,
                source_tool="blind_transfer",
                transfer_type="extension",
                target=target,
                description=description,
                dialplan_context=dialplan_context,
                destination_key=str(destination),
            )
        elif transfer_type == 'queue':
            return await self._defer_or_commit_transfer(
                context=context,
                source_tool="blind_transfer",
                transfer_type="queue",
                target=target,
                description=description,
                dialplan_context=dialplan_context,
                destination_key=str(destination),
            )
        elif transfer_type == 'dialplan':
            if getattr(await context.get_session(), "external_platform", None) or getattr(await context.get_session(), "is_outbound", False):
                return {"status": "failed", "message": "Dialplan handoff is unavailable for externally owned calls."}
            return await self._defer_or_commit_transfer(
                context=context, source_tool="blind_transfer", transfer_type="dialplan",
                target=target, description=description, dialplan_context=dialplan_context,
                destination_key=str(destination), priority=dest_config.get("priority", 1),
            )
        elif transfer_type == 'ringgroup':
            return await self._defer_or_commit_transfer(
                context=context,
                source_tool="blind_transfer",
                transfer_type="ringgroup",
                target=target,
                description=description,
                dialplan_context=dialplan_context,
                destination_key=str(destination),
            )
        else:
            logger.error("Invalid transfer type", type=transfer_type)
            return {
                "status": "failed",
                "message": f"Invalid transfer type: {transfer_type}"
            }

    async def commit_deferred_action(
        self,
        action: Dict[str, Any],
        context: ToolExecutionContext,
    ) -> Dict[str, Any]:
        if action.get("_preparing"):
            return {"status": "pending", "message": "Transfer preparation is in progress."}
        transfer_type = str(action.get("transfer_type") or "").strip()
        target = str(action.get("target") or "").strip()
        description = str(action.get("description") or target or "").strip()
        dialplan_context = str(action.get("dialplan_context") or "").strip()
        payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
        predial = payload.get("predial") if isinstance(payload.get("predial"), dict) else None

        if predial and predial.get("enabled"):
            engine = getattr(context.ari_client, "engine", None)
            if engine and hasattr(engine, "finalize_predial_transfer"):
                result = await engine.finalize_predial_transfer(context, action)
                if result and result.get("status") == "success":
                    return result
                logger.warning(
                    "Predial transfer finalize failed; falling back to dialplan transfer",
                    call_id=context.call_id,
                    result=result,
                )

        if transfer_type in {"dialplan", "extension", "queue", "ringgroup"}:
            return await self._continue_to_dialplan(
                context=context, target=target, description=description, transfer_type=transfer_type,
                dialplan_context=dialplan_context, priority=payload.get("priority", 1),
                transfer_state={"dialplan": "blind_transferred", "extension": "transferring",
                                "queue": "in_queue", "ringgroup": "in_ringgroup"}[transfer_type],
                require_valid_target=transfer_type == "dialplan",
                attempt_id=action.get("id"),
                expected_deferred_id=None if action.get("_immediate") else action.get("id"),
            )

        return {
            "status": "failed",
            "message": f"Invalid deferred transfer type: {transfer_type}",
        }
    
    async def _transfer_to_extension(
        self,
        context: ToolExecutionContext,
        extension: str,
        description: str,
        *,
        dialplan_context: Optional[str] = None,
        attempt_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Transfer to a direct extension using ARI redirect.
        Channel stays in Stasis, so cleanup waits naturally.
        
        Args:
            context: Execution context
            extension: Extension number
            description: Human-readable description
        
        Returns:
            Result dict
        """
        logger.info("Extension transfer", call_id=context.call_id, 
                   extension=extension, description=description)
        
        # Get dialplan context for extension transfers (default: from-internal for FreePBX)
        config = context.get_config_value("tools.transfer") or {}
        dialplan_context = (
            str(dialplan_context or "").strip()
            or self._resolve_dialplan_context("extension", {}, config if isinstance(config, dict) else {})
        )
        
        return await self._continue_to_dialplan(
            context=context,
            target=str(extension or "").strip(),
            description=description,
            transfer_type="extension",
            dialplan_context=dialplan_context,
            attempt_id=attempt_id,
            transfer_state="transferring",
        )
    
    async def _transfer_to_queue(
        self,
        context: ToolExecutionContext,
        queue: str,
        description: str,
        *,
        dialplan_context: Optional[str] = None,
        attempt_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Transfer to a queue using ARI continue to FreePBX ext-queues context.
        Channel leaves Stasis, so we must set transfer_active flag first.
        
        Args:
            context: Execution context
            queue: Queue number/name
            description: Human-readable description
        
        Returns:
            Result dict
        """
        logger.info("Queue transfer", call_id=context.call_id,
                   queue=queue, description=description)

        config = context.get_config_value("tools.transfer") or {}
        dialplan_context = (
            str(dialplan_context or "").strip()
            or self._resolve_dialplan_context("queue", {}, config if isinstance(config, dict) else {})
        )
        
        return await self._continue_to_dialplan(
            context=context,
            target=str(queue or "").strip(),
            description=description,
            transfer_type="queue",
            dialplan_context=dialplan_context,
            attempt_id=attempt_id,
            transfer_state="in_queue",
        )
    
    async def _transfer_to_ringgroup(
        self,
        context: ToolExecutionContext,
        ringgroup: str,
        description: str,
        *,
        dialplan_context: Optional[str] = None,
        attempt_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Transfer to a ring group using ARI continue to FreePBX ext-group context.
        Channel leaves Stasis, so we must set transfer_active flag first.
        
        Args:
            context: Execution context
            ringgroup: Ring group number
            description: Human-readable description
        
        Returns:
            Result dict
        """
        logger.info("Ring group transfer", call_id=context.call_id,
                   ringgroup=ringgroup, description=description)

        config = context.get_config_value("tools.transfer") or {}
        dialplan_context = (
            str(dialplan_context or "").strip()
            or self._resolve_dialplan_context("ringgroup", {}, config if isinstance(config, dict) else {})
        )
        
        return await self._continue_to_dialplan(
            context=context,
            target=str(ringgroup or "").strip(),
            description=description,
            transfer_type="ringgroup",
            dialplan_context=dialplan_context,
            attempt_id=attempt_id,
            transfer_state="in_ringgroup",
        )

    async def _continue_to_dialplan(self, **kwargs) -> Dict[str, Any]:
        from .dialplan_handoff import continue_to_dialplan
        return await continue_to_dialplan(**kwargs)
