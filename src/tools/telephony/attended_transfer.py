"""
Attended (Warm) Transfer Tool - MOH + agent announcement + DTMF accept/decline.

This tool originates a separate "agent" call leg to a configured destination extension.
The engine then:
  - plays an announcement to the destination agent (TTS via Local AI Server),
  - waits for DTMF acceptance (1=accept, 2=decline),
  - bridges caller <-> destination and removes AI media on accept.
"""

import asyncio
from typing import Any, Dict, Optional, Tuple
import time
import unicodedata
import structlog

from src.tools.base import Tool, ToolCategory, ToolDefinition, ToolParameter
from src.tools.context import ToolExecutionContext
from src.tools.telephony.deferred_transfer import (
    build_deferred_transfer_action,
    build_deferred_transfer_result,
    store_pending_deferred_transfer,
    transfer_deferral_enabled,
)

logger = structlog.get_logger(__name__)

_CALLER_NAME_MAX_CHARS = 80
_CALL_REASON_MAX_CHARS = 200
_BRIEFING_KEYS = ("screened_caller_name", "screened_call_reason")
# Joiners that correct spelling needs in Persian, Urdu, Indic scripts and some emoji sequences.
_KEPT_FORMAT_CHARS = frozenset({"\u200c", "\u200d"})
# Placeholder values models put in optional arguments instead of omitting them.
_FILLER_VALUES = frozenset({"unknown", "n/a", "none", "not provided", "not given", "-"})


def _normalize_caller_statement(value: Any, max_len: int) -> Optional[str]:
    """Return a single-line, length-capped copy of caller-stated text, or None.

    Drops Unicode control and format characters (keeping ZWNJ and ZWJ),
    collapses whitespace, and cuts at a word boundary when one falls inside the
    cap.
    """
    if not isinstance(value, str):
        return None
    kept = "".join(
        ch
        for ch in value
        if ch.isspace() or ch in _KEPT_FORMAT_CHARS or not unicodedata.category(ch).startswith("C")
    )
    text = " ".join(kept.split())
    if not text.strip("\u200c\u200d "):
        return None
    if len(text) > max_len:
        cut = text[:max_len]
        if text[max_len] != " ":
            cut = cut.rsplit(" ", 1)[0] or cut
        text = cut.rstrip()
    return text or None


def _caller_briefing_from_parameters(parameters: Dict[str, Any]) -> Dict[str, str]:
    """Map the optional caller_name/call_reason arguments onto briefing keys."""
    briefing: Dict[str, str] = {}
    name = _normalize_caller_statement(parameters.get("caller_name"), _CALLER_NAME_MAX_CHARS)
    reason = _normalize_caller_statement(parameters.get("call_reason"), _CALL_REASON_MAX_CHARS)
    # Treat filler such as "unknown" or "N/A" as missing so the fallbacks still run.
    if name and name.casefold().rstrip(".") in _FILLER_VALUES:
        name = None
    if reason and reason.casefold().rstrip(".") in _FILLER_VALUES:
        reason = None
    if name:
        briefing["screened_caller_name"] = name
    if reason:
        briefing["screened_call_reason"] = reason
    return briefing


class AttendedTransferTool(Tool):
    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="attended_transfer",
            description=(
                "Warm transfer to a configured extension with a one-way announcement to the agent, "
                "then DTMF acceptance (1=accept, 2=decline). Caller is placed on MOH while the agent is contacted. "
                "The screening payload can be a basic TTS briefing, an experimental AI-generated summary, or a caller-recorded screening clip, depending on config. "
                "Use when you must brief a human before connecting the caller. "
                "Use exact configured destination keys exposed in the runtime prompt/context. "
                "If the caller has told you their name or why they are calling, pass it as caller_name or call_reason; "
                "the announcement uses them only if its template includes {screened_caller_display} or {screened_reason_display}. "
                "Pass only what the caller actually said; never guess."
            ),
            category=ToolCategory.TELEPHONY,
            requires_channel=True,
            max_execution_time=30,
            parameters=[
                ToolParameter(
                    name="destination",
                    type="string",
                    description=(
                        "Name of the configured destination to dial (must be an extension destination with attended transfer allowed). "
                        "Use a destination key configured in Tools -> Transfer Destinations."
                    ),
                    required=True,
                ),
                ToolParameter(
                    name="caller_name",
                    type="string",
                    description=(
                        "The caller's name as the caller stated it in this conversation. "
                        "Omit it if the caller has not said their name. Never guess, and never use caller ID."
                    ),
                    required=False,
                ),
                ToolParameter(
                    name="call_reason",
                    type="string",
                    description=(
                        "A short phrase giving the reason for the call in the caller's own words. "
                        "Omit it if the caller has not said why they are calling. Never guess or add detail."
                    ),
                    required=False,
                ),
            ],
        )

    async def execute(self, parameters: Dict[str, Any], context: ToolExecutionContext) -> Dict[str, Any]:
        destination = parameters.get("destination") or parameters.get("target")
        if not destination:
            return {"status": "failed", "message": "Missing destination"}

        cfg = context.get_config_value("tools.attended_transfer") or {}

        transfer_cfg = context.get_config_value("tools.transfer") or {}
        destinations = (transfer_cfg.get("destinations") or {}) if isinstance(transfer_cfg, dict) else {}
        destination = str(destination).strip()
        allowed_attended = self._allowed_attended_destinations(destinations)
        resolved_key = self._resolve_destination_key(destination, destinations, allowed_attended)
        if not resolved_key:
            allowed = sorted(allowed_attended.keys())
            return {
                "status": "failed",
                "message": (
                    f"Unknown destination: {destination}. "
                    + (f"Allowed attended destinations: {', '.join(allowed)}. " if allowed else "")
                    + "Use one of the configured destination keys (Tools → Transfer Destinations)."
                ),
            }

        destination = resolved_key

        dest_cfg = destinations[destination] or {}
        if dest_cfg.get("type") != "extension":
            return {"status": "failed", "message": "Attended transfer is only supported for extension destinations"}

        if not bool(dest_cfg.get("attended_allowed", False)):
            allowed = [
                k
                for k, v in destinations.items()
                if isinstance(v, dict)
                and v.get("type") == "extension"
                and bool(v.get("attended_allowed", False))
            ]
            return {
                "status": "failed",
                "message": (
                    f"Attended transfer is not enabled for destination: {destination}. "
                    + (f"Allowed attended destinations: {', '.join(sorted(allowed))}. " if allowed else "")
                    + "Enable it in Tools → Transfer Destinations (Allow Attended Transfer), then retry."
                ),
            }

        extension = str(dest_cfg.get("target") or "").strip()
        if not extension:
            return {"status": "failed", "message": f"Invalid destination target for: {destination}"}

        description = str(dest_cfg.get("description") or destination)

        # Determine dial endpoint.
        dial_endpoint = self._resolve_dial_endpoint(extension, dest_cfg, transfer_cfg, context)
        if not dial_endpoint:
            return {"status": "failed", "message": f"Unable to resolve dial endpoint for {destination}"}

        dial_timeout_sec = int(cfg.get("dial_timeout_seconds", 30) or 30)
        moh_class = str(cfg.get("moh_class", "default") or "default")
        screening_mode = self._resolve_screening_mode(cfg)
        raw_screening_mode = str((cfg or {}).get("screening_mode") or "").strip().lower()
        if screening_mode == "ai_briefing" and (
            raw_screening_mode == "ai_summary" or bool((cfg or {}).get("pass_caller_info_to_context", False))
        ):
            logger.warning(
                "Deprecated attended transfer ai_summary config mapped to ai_briefing",
                call_id=context.call_id,
                screening_mode=raw_screening_mode or "pass_caller_info_to_context",
                config_key="tools.attended_transfer.pass_caller_info_to_context",
                replacement="tools.attended_transfer.screening_mode=ai_briefing",
            )
        caller_screening_prompt = str(
            cfg.get("caller_screening_prompt")
            or "Before I connect you, please say your name and the reason for your call."
        ).strip()
        caller_screening_max_seconds = float(cfg.get("caller_screening_max_seconds", 6) or 6)
        caller_screening_silence_ms = int(cfg.get("caller_screening_silence_ms", 1200) or 1200)

        message = (
            caller_screening_prompt
            if screening_mode == "caller_recording"
            else f"Please hold while I connect you to {description}."
        )
        action = build_deferred_transfer_action(
            source_tool="attended_transfer",
            commit_tool="attended_transfer",
            transfer_type="attended_transfer",
            target=extension,
            description=description,
            destination_key=destination,
            payload={
                "dial_endpoint": dial_endpoint,
                "dial_timeout_seconds": dial_timeout_sec,
                "moh_class": moh_class,
                "screening_mode": screening_mode,
                "caller_screening_prompt": caller_screening_prompt,
                "caller_screening_max_seconds": caller_screening_max_seconds,
                "caller_screening_silence_ms": caller_screening_silence_ms,
            },
        )
        briefing = _caller_briefing_from_parameters(parameters)
        if briefing:
            # Underscore keys stay on the armed action but are never copied into
            # the provider-visible deferred_transfer result or its logs.
            action["_briefing"] = briefing

        if transfer_deferral_enabled(context):
            status, _ = await store_pending_deferred_transfer(context, action)
            if status != "armed":
                return {"status": "failed", "message": "A transfer is already in progress."}
            return build_deferred_transfer_result(
                action=action,
                message=message,
                extra={
                    "destination": destination,
                    "type": "attended_transfer",
                },
            )

        # Bind before origination: a fast failure may precede the tool result.
        invocation_id = getattr(context, "tool_call_id", None)
        if invocation_id:
            action["_tool_history_origin"] = {"tool_call_id": invocation_id}

        return await self.commit_deferred_action(action, context)

    async def commit_deferred_action(
        self,
        action: Dict[str, Any],
        context: ToolExecutionContext,
    ) -> Dict[str, Any]:
        """Start screening or dial the destination after the caller's handoff audio.

        Carry the deferred attempt ID and originating tool history into the
        active action so later completion/failure can be correlated. A success
        return acknowledges initiation, not an answered or accepted handoff.
        """
        payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
        destination = str(action.get("destination_key") or "").strip()
        extension = str(action.get("target") or "").strip()
        description = str(action.get("description") or extension or "").strip()
        dial_endpoint = str(payload.get("dial_endpoint") or "").strip()
        dial_timeout_sec = int(payload.get("dial_timeout_seconds", 30) or 30)
        moh_class = str(payload.get("moh_class", "default") or "default")
        screening_mode = str(payload.get("screening_mode") or "basic_tts")
        caller_screening_prompt = str(payload.get("caller_screening_prompt") or "").strip()
        caller_screening_max_seconds = float(payload.get("caller_screening_max_seconds", 6) or 6)
        caller_screening_silence_ms = int(payload.get("caller_screening_silence_ms", 1200) or 1200)

        session = await context.get_session()
        call_id = session.call_id

        logger.info(
            "📞 Attended transfer commit requested",
            call_id=call_id,
            destination_key=destination,
            extension=extension,
            dial_endpoint=dial_endpoint,
            deferred_action_id=action.get("id"),
        )

        # Keep this exact attempt across awaits: a newer transfer may replace it
        # while synthesis or origination is in flight.
        attempt = {
            "id": action.get("id"),
            "_tool_history_origin": action.get("_tool_history_origin"),
            "type": "attended_transfer",
            "destination_key": destination,
            "target": extension,
            "target_name": description,
            "dial_endpoint": dial_endpoint,
            "dial_timeout_seconds": dial_timeout_sec,
            "moh_class": moh_class,
            "started_at": time.time(),
            "agent_channel_id": None,
            "answered": False,
            "decision": None,
            "decision_digit": None,
            "screening_mode": screening_mode,
        }
        briefing = action.get("_briefing")
        # In caller_recording mode the caller's own clip is the briefing.
        if screening_mode != "caller_recording" and isinstance(briefing, dict):
            screened = {
                key: briefing[key]
                for key in _BRIEFING_KEYS
                if isinstance(briefing.get(key), str) and briefing[key]
            }
            if screened:
                attempt["briefing"] = screened
        previous = session.current_action
        if isinstance(previous, dict) and previous.get("type") == "attended_transfer":
            # A replacement inherits the original capture state, not the pause
            # applied by the transfer it supersedes.
            if "pre_transfer_audio_capture_enabled" in previous:
                attempt["pre_transfer_audio_capture_enabled"] = previous["pre_transfer_audio_capture_enabled"]
        session.stage_events.transfer("attended_transfer", "requested", evidence="attended transfer started", attempt_id=action.get("id"))
        session.current_action = attempt
        await context.session_store.upsert_call(session)

        if screening_mode == "caller_recording":
            attempt["screening_status"] = "pending"
            attempt["caller_screening_prompt"] = caller_screening_prompt
            attempt["caller_screening_max_seconds"] = caller_screening_max_seconds
            attempt["caller_screening_silence_ms"] = caller_screening_silence_ms
            await context.session_store.upsert_call(session)

            engine = getattr(context.ari_client, "engine", None)
            workflow = self._complete_caller_recording_transfer(
                context=context,
                attempt=attempt,
                destination=destination,
                extension=extension,
                description=description,
                dial_endpoint=dial_endpoint,
                dial_timeout_sec=dial_timeout_sec,
                moh_class=moh_class,
                screening_max_seconds=caller_screening_max_seconds,
                screening_silence_ms=caller_screening_silence_ms,
            )
            if engine and hasattr(engine, "_fire_and_forget_for_call"):
                engine._fire_and_forget_for_call(call_id, workflow, name=f"attx-screening-{call_id}")
            else:
                task = asyncio.create_task(workflow, name=f"attx-screening-{call_id}")
                task.add_done_callback(self._log_screening_task_result(call_id))
            return {
                "status": "success",
                "message": caller_screening_prompt,
                "destination": destination,
                "type": "attended_transfer",
            }

        try:
            prepared, moh_started = await self._prepare_announcement_audio(
                context, description=description, moh_class=moh_class, attempt=attempt
            )
        except asyncio.CancelledError:
            await self._cleanup_failed_originate(context, call_id, attempt=attempt, reason="tts-cancelled")
            raise
        if not prepared:
            await self._cleanup_failed_originate(context, call_id, attempt=attempt, reason="tts-unavailable")
            return {
                "status": "failed",
                "message": f"{description} could not be reached right now. Offer to take a message instead.",
            }

        result = await self._originate_attended_transfer_leg(
            context=context,
            destination=destination,
            extension=extension,
            dial_endpoint=dial_endpoint,
            dial_timeout_sec=dial_timeout_sec,
            moh_class=moh_class,
            attempt=attempt,
            moh_started=moh_started,
        )
        if not result:
            return {
                "status": "failed",
                "message": f"Unable to place the transfer call to {description}.",
            }

        return {
            "status": "success",
            "message": f"Please hold while I connect you to {description}.",
            "destination": destination,
            "type": "attended_transfer",
        }

    def _allowed_attended_destinations(self, destinations: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        allowed: Dict[str, Dict[str, Any]] = {}
        for key, cfg in (destinations or {}).items():
            if not isinstance(cfg, dict):
                continue
            if cfg.get("type") != "extension":
                continue
            if not bool(cfg.get("attended_allowed", False)):
                continue
            allowed[str(key)] = cfg
        return allowed

    def _resolve_destination_key(
        self,
        user_value: str,
        destinations: Dict[str, Any],
        allowed_attended: Dict[str, Dict[str, Any]],
    ) -> Optional[str]:
        # Exact key match.
        if user_value in destinations:
            return user_value

        raw = (user_value or "").strip()
        if not raw:
            return None
        raw_lower = raw.lower()

        # Case-insensitive exact key match.
        for key in destinations.keys():
            if str(key).lower() == raw_lower:
                return str(key)

        # Prefer matching only against attended-allowed extension destinations.
        candidates = allowed_attended if allowed_attended else {
            str(k): v for k, v in (destinations or {}).items() if isinstance(v, dict)
        }

        # If user provides an extension number (target), match by target.
        for key, cfg in candidates.items():
            target = str(cfg.get("target") or "").strip()
            if target and (raw == target or raw_lower == target.lower()):
                return key

        # If user uses common shorthand like "sales"/"support"/"agent", match by key/description.
        matches = []
        for key, cfg in candidates.items():
            key_lower = key.lower()
            desc_lower = str(cfg.get("description") or "").lower()
            if raw_lower in key_lower or raw_lower in desc_lower:
                matches.append(key)

        # Common aliases (non-exhaustive) to reduce first-attempt failures.
        if not matches:
            alias_map = {
                "sales": ["sales"],
                "support": ["support", "tech"],
                "agent": ["agent", "human", "representative", "rep", "person", "operator"],
                "human": ["agent", "human", "representative", "rep", "person", "operator"],
                "real person": ["agent", "human", "representative", "rep", "person", "operator"],
                "live agent": ["agent", "human", "representative", "rep", "person", "operator"],
            }
            tokens = alias_map.get(raw_lower)
            if tokens:
                for key, cfg in candidates.items():
                    key_lower = key.lower()
                    desc_lower = str(cfg.get("description") or "").lower()
                    if any(t in key_lower or t in desc_lower for t in tokens):
                        matches.append(key)

        # Deterministic: if exactly one match, use it; if multiple, prefer *_agent if present.
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            preferred = [m for m in matches if m.lower().endswith("_agent")]
            if len(preferred) == 1:
                return preferred[0]
        return None

    def _resolve_dial_endpoint(
        self,
        extension: str,
        dest_cfg: Dict[str, Any],
        transfer_cfg: Dict[str, Any],
        context: ToolExecutionContext,
    ) -> Optional[str]:
        if isinstance(dest_cfg, dict):
            dial_string = dest_cfg.get("dial_string")
            if dial_string:
                return str(dial_string)

        ext_cfg = context.get_config_value(f"tools.extensions.internal.{extension}") or {}
        if isinstance(ext_cfg, dict) and ext_cfg.get("dial_string"):
            return str(ext_cfg.get("dial_string"))

        technology = None
        if isinstance(transfer_cfg, dict):
            technology = transfer_cfg.get("technology")
        technology = str(technology or "PJSIP")
        return f"{technology}/{extension}"

    def _build_ai_caller_id(self, context: ToolExecutionContext) -> str:
        ai_name = str(context.get_config_value("tools.ai_identity.name", "AI Agent") or "AI Agent")
        ai_number = str(context.get_config_value("tools.ai_identity.number", "6789") or "6789")
        return f"\"{ai_name}\" <{ai_number}>"

    def _resolve_screening_mode(self, attended_cfg: Dict[str, Any]) -> str:
        raw_mode = str((attended_cfg or {}).get("screening_mode") or "").strip().lower()
        if raw_mode in {"basic_tts", "caller_recording", "ai_briefing"}:
            return raw_mode
        if raw_mode == "ai_summary":
            return "ai_briefing"
        if bool((attended_cfg or {}).get("pass_caller_info_to_context", False)):
            return "ai_briefing"
        return "basic_tts"

    @staticmethod
    def _log_screening_task_result(call_id: str):
        def _callback(task: asyncio.Task) -> None:
            if task.cancelled():
                return
            exc = task.exception()
            if exc:
                logger.error(
                    "Attended transfer screening background task failed",
                    call_id=call_id,
                    error=str(exc),
                    exc_info=exc,
                )
        return _callback

    async def _clear_pending_attended_transfer_state(
        self,
        context: ToolExecutionContext,
        *,
        clear_current_action: bool,
        restore_audio_capture: bool,
        reason: str,
        expected_action: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            session = await context.get_session()
        except Exception:
            logger.debug("Failed to load session while clearing attended transfer state", call_id=context.call_id, reason=reason, exc_info=True)
            return

        action = session.current_action or {}
        if expected_action is not None and action is not expected_action:
            return
        if not isinstance(action, dict) or action.get("type") != "attended_transfer":
            return

        prior_audio_capture = action.pop("pre_transfer_audio_capture_enabled", None)
        if clear_current_action:
            session.current_action = None
        else:
            session.current_action = action

        if restore_audio_capture and prior_audio_capture is not None:
            session.audio_capture_enabled = bool(prior_audio_capture)

        try:
            await context.session_store.upsert_call(session)
        except Exception:
            logger.debug("Failed to persist cleared attended transfer state", call_id=context.call_id, reason=reason, exc_info=True)

    async def _prepare_announcement_audio(
        self,
        context: ToolExecutionContext,
        *,
        description: str,
        moh_class: str,
        attempt: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, bool]:
        """Synthesize the agent-facing audio before dialling when a TTS provider is set.

        Without ``tools.attended_transfer.tts_provider`` nothing happens here
        and the engine synthesizes after answer, as before. Hosts without the
        engine hook also keep answer-time synthesis. Otherwise caller audio
        capture is turned off and hold music started first, so the caller
        does not sit in silence and the model neither hears nor answers the
        caller while the audio is synthesized. Failure cleanup restores
        capture.

        Returns ``(ok, moh_started)``. ``ok`` False means no leg may be
        originated; the caller is responsible for stopping the hold music.
        """
        cfg = context.get_config_value("tools.attended_transfer") or {}
        if not isinstance(cfg, dict) or not str(cfg.get("tts_provider") or "").strip():
            return True, False
        engine = getattr(context.ari_client, "engine", None)
        prepare = getattr(engine, "prepare_attended_transfer_audio", None)
        if not callable(prepare):
            logger.debug(
                "Attended transfer TTS provider set but engine cannot prepare audio; synthesizing at answer",
                call_id=context.call_id,
            )
            return True, False
        try:
            session = await context.get_session()
            if attempt is not None and (session.cleanup_in_progress or session.current_action is not attempt):
                return False, False
            action = session.current_action
            if isinstance(action, dict) and action.get("type") == "attended_transfer":
                action.setdefault(
                    "pre_transfer_audio_capture_enabled",
                    bool(getattr(session, "audio_capture_enabled", True)),
                )
            session.audio_capture_enabled = False
            await context.session_store.upsert_call(session)
        except Exception:
            if attempt is not None:
                return False, False
            logger.debug(
                "Failed to disable audio capture before attended transfer synthesis",
                call_id=context.call_id,
                exc_info=True,
            )
        moh_started = False
        try:
            await self._start_moh(context, moh_class)
            moh_started = True
        except Exception:
            logger.warning("Failed to start MOH for attended transfer", call_id=context.call_id, exc_info=True)
        try:
            ok = bool(
                await prepare(
                    call_id=context.call_id,
                    destination_description=description,
                    attended_cfg=cfg,
                    attempt=attempt,
                )
            )
        except Exception as exc:
            logger.warning(
                "Attended transfer audio preparation failed",
                call_id=context.call_id,
                error_type=exc.__class__.__name__,
            )
            ok = False
        return ok, moh_started

    async def _start_moh(self, context: ToolExecutionContext, moh_class: str) -> None:
        await context.ari_client.send_command(
            method="POST",
            resource=f"channels/{context.caller_channel_id}/moh",
            params={"mohClass": moh_class},
        )

    async def _originate_attended_transfer_leg(
        self,
        *,
        context: ToolExecutionContext,
        destination: str,
        extension: str,
        dial_endpoint: str,
        dial_timeout_sec: int,
        moh_class: str,
        attempt: Optional[Dict[str, Any]] = None,
        moh_started: bool = False,
    ) -> Optional[Dict[str, Any]]:
        call_id = context.call_id
        if attempt is not None:
            try:
                session = await context.get_session()
            except RuntimeError:
                return None
            if session.cleanup_in_progress or session.current_action is not attempt:
                return None
        if not moh_started:
            try:
                await self._start_moh(context, moh_class)
            except Exception:
                logger.warning("Failed to start MOH for attended transfer", call_id=call_id, exc_info=True)

        try:
            session = await context.get_session()
            if attempt is not None and (session.cleanup_in_progress or session.current_action is not attempt):
                return None
            if session.current_action and session.current_action.get("type") == "attended_transfer":
                # Pre-dial synthesis may already have recorded (and disabled) capture.
                session.current_action.setdefault(
                    "pre_transfer_audio_capture_enabled",
                    bool(getattr(session, "audio_capture_enabled", True)),
                )
                session.current_action["screening_status"] = session.current_action.get("screening_status") or "skipped"
            session.audio_capture_enabled = False
            await context.session_store.upsert_call(session)
        except Exception:
            if attempt is not None:
                return None
            logger.debug("Failed to update session before attended transfer originate", call_id=call_id, exc_info=True)

        if attempt is not None:
            try:
                session = await context.get_session()
            except RuntimeError:
                return None
            if session.cleanup_in_progress or session.current_action is not attempt:
                return None

        caller_id = self._build_ai_caller_id(context)
        app = str(context.get_config_value("asterisk.app_name", "asterisk-ai-voice-agent") or "asterisk-ai-voice-agent")

        try:
            result = await context.ari_client.send_command(
                method="POST",
                resource="channels",
                data={
                    "endpoint": dial_endpoint,
                    "callerId": caller_id,
                    "timeout": dial_timeout_sec,
                    "variables": {
                        "AGENT_ACTION": "attended_transfer",
                        "AGENT_CALL_ID": call_id,
                        "AGENT_TARGET": extension,
                        "AAVA_TRANSFER_DESTINATION_KEY": destination,
                    },
                },
                params={"app": app, "appArgs": f"attended-transfer,{call_id},{destination}"},
            )
        except Exception:
            result = None
            logger.error("Failed to originate attended transfer agent leg", call_id=call_id, exc_info=True)

        if not result or not isinstance(result, dict) or not result.get("id"):
            if attempt is not None:
                await self._recover_background_failure(context, attempt, reason="originate-failed")
            else:
                await self._cleanup_failed_originate(context, call_id)
            return None

        agent_channel_id = result["id"]
        if attempt is not None:
            try:
                session = await context.get_session()
            except RuntimeError:
                session = None
            if not session or session.cleanup_in_progress or session.current_action is not attempt:
                # Only the leg originated by this now-stale workflow is ours.
                await self._hangup_stale_attended_leg(context, agent_channel_id)
                return None
        try:
            # With an attempt, use the session validated above without opening
            # another await between the ownership check and the mutation.
            if attempt is None:
                session = await context.get_session()
            if session.current_action and session.current_action.get("type") == "attended_transfer":
                session.current_action["agent_channel_id"] = agent_channel_id
                session.current_action["screening_status"] = session.current_action.get("screening_status") or "skipped"
                await context.session_store.upsert_call(session)
        except Exception:
            logger.debug("Failed to persist attended transfer originate state", call_id=call_id, exc_info=True)

        if attempt is not None:
            try:
                session = await context.get_session()
            except RuntimeError:
                session = None
            if not session or session.cleanup_in_progress or session.current_action is not attempt:
                await self._hangup_stale_attended_leg(context, agent_channel_id)
                return None

        try:
            engine = getattr(context.ari_client, "engine", None)
            if engine and hasattr(engine, "register_attended_transfer_agent_channel"):
                engine.register_attended_transfer_agent_channel(call_id, agent_channel_id)
            if engine and hasattr(engine, "start_attended_transfer_timeout_guard"):
                engine.start_attended_transfer_timeout_guard(call_id, agent_channel_id, timeout_sec=dial_timeout_sec)
        except Exception:
            logger.debug("Failed to register attended transfer runtime helpers", call_id=call_id, exc_info=True)

        logger.info(
            "📞 Attended transfer agent leg originated",
            call_id=call_id,
            agent_channel_id=agent_channel_id,
            destination_key=destination,
        )
        return result

    async def _hangup_stale_attended_leg(
        self, context: ToolExecutionContext, agent_channel_id: str
    ) -> None:
        """Retire only this workflow's leg without failing its replacement."""
        try:
            await context.ari_client.send_command(method="DELETE", resource=f"channels/{agent_channel_id}")
        except Exception as exc:
            logger.warning(
                "Failed to hang up stale attended transfer leg",
                call_id=context.call_id,
                agent_channel_id=agent_channel_id,
                error_type=exc.__class__.__name__,
            )

    async def _complete_caller_recording_transfer(
        self,
        *,
        context: ToolExecutionContext,
        attempt: Dict[str, Any],
        destination: str,
        extension: str,
        description: str,
        dial_endpoint: str,
        dial_timeout_sec: int,
        moh_class: str,
        screening_max_seconds: float,
        screening_silence_ms: int,
    ) -> None:
        call_id = context.call_id
        engine = getattr(context.ari_client, "engine", None)
        screening_result = None
        try:
            session = await context.get_session()
            if session.cleanup_in_progress or session.current_action is not attempt:
                return
            if engine and hasattr(engine, "collect_attended_transfer_screening"):
                screening_result = await engine.collect_attended_transfer_screening(
                    call_id=call_id,
                    max_seconds=screening_max_seconds,
                    silence_ms=screening_silence_ms,
                )

            session = await context.get_session()
            action = session.current_action or {}
            if session.cleanup_in_progress or action is not attempt or action.get("type") != "attended_transfer":
                return

            if screening_result and screening_result.get("audio_ulaw"):
                action["screening_status"] = "captured"
                action["screening_payload"] = {
                    "kind": "caller_recording",
                    "audio_ulaw": screening_result.get("audio_ulaw"),
                    "duration_ms": int(screening_result.get("duration_ms") or 0),
                }
            else:
                action["screening_status"] = "fallback"
                action.pop("screening_payload", None)
            session.current_action = action
            await context.session_store.upsert_call(session)
        except Exception:
            logger.error("Caller-recording attended transfer screening failed", call_id=call_id, exc_info=True)
            await self._recover_background_failure(context, attempt, reason="screening-failed")
            return

        try:
            prepared, moh_started = await self._prepare_announcement_audio(
                context, description=description, moh_class=moh_class, attempt=attempt
            )
        except asyncio.CancelledError:
            await self._cleanup_failed_originate(context, call_id, attempt=attempt, reason="tts-cancelled")
            raise
        if not prepared:
            await self._recover_background_failure(context, attempt, reason="tts-unavailable")
            return

        result = await self._originate_attended_transfer_leg(
            context=context,
            destination=destination,
            extension=extension,
            dial_endpoint=dial_endpoint,
            dial_timeout_sec=dial_timeout_sec,
            moh_class=moh_class,
            attempt=attempt,
            moh_started=moh_started,
        )
        if result:
            return

        logger.warning("Caller-recording attended transfer fell back before origination", call_id=call_id, destination=description)

    async def _recover_background_failure(
        self, context: ToolExecutionContext, attempt: Dict[str, Any], *, reason: str
    ) -> None:
        engine = getattr(context.ari_client, "engine", None)
        if engine and hasattr(engine, "recover_attended_transfer_failure"):
            await engine.recover_attended_transfer_failure(context.call_id, attempt, reason=reason)
            return
        # Standalone/custom tool hosts retain best-effort cleanup.
        session = await context.get_session()
        if session.current_action is attempt and not session.cleanup_in_progress:
            await self._cleanup_failed_originate(context, context.call_id, attempt=attempt, reason=reason)

    async def _cleanup_failed_originate(
        self,
        context: ToolExecutionContext,
        call_id: str,
        *,
        attempt: Optional[Dict[str, Any]] = None,
        reason: str = "originate-failed",
    ) -> None:
        if attempt is not None:
            try:
                session = await context.get_session()
            except RuntimeError:
                return
            # MOH belongs to the current attempt too, not just its stored state.
            if session.cleanup_in_progress or session.current_action is not attempt:
                return
        try:
            await context.ari_client.send_command(
                method="DELETE",
                resource=f"channels/{context.caller_channel_id}/moh",
            )
        except Exception:
            logger.debug("Failed to stop MOH after originate failure", call_id=call_id, exc_info=True)

        await self._clear_pending_attended_transfer_state(
            context,
            clear_current_action=True,
            restore_audio_capture=True,
            reason=reason,
            expected_action=attempt,
        )
