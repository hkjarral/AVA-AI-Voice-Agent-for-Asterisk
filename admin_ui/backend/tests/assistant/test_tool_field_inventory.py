"""Review gate: each registered result leaf has an explicit privacy class."""
from assistant.registry import REGISTRY, load_tools
from assistant.redaction import field_kind


def _leaves(schema, defs, path=()):
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return {path} if name == "JsonValue" else _leaves(defs[name], defs, path)
    if "anyOf" in schema:
        return set().union(*(_leaves(choice, defs, path) for choice in schema["anyOf"] if choice.get("type") != "null"))
    if "properties" in schema:
        return set().union(*(_leaves(v, defs, (*path, k)) for k, v in schema["properties"].items()))
    if "items" in schema:
        return _leaves(schema["items"], defs, path)
    return {path}


def paths(prefix, labels):
    return " ".join(prefix + "." + label for label in labels.split())


CALL = "avg_turn_latency_ms call_id called_number caller_number context_name duration_seconds end_time outcome pipeline_name provider_name start_time total_turns"
AGENT = "audio_profile display_name is_active is_default provider slug voice"
REV = "actor_type has_secret_change rev state summary target ts"
BOUND = "omitted truncated"

PROPOSAL = "proposal_id version content_hash summary changes.path changes.before changes.after reasons warnings"

MEASURES = "abandon_rate abandoned calls duration_avg_s duration_p50_s failing_stages latency_p50_ms latency_p95_ms latency_turns"

PBX = "state source limitations observed_at unknown_since endpoints.technology endpoints.resource endpoints.state endpoints.since omitted registration live_channels queued_callers waits.state waits.wait_seconds cause clarification choices"

FROGMAN = "tool observed_at limitations data.total data.by_tech.tech data.by_tech.count data.trunks.tech data.trunks.disabled data.trunks.count data.count data.extensions.extension data.extensions.name data.extensions.tech data.trunks.trunkid data.trunks.name data.ringgroups.grpnum data.ringgroups.description data.grpnum data.description data.members data.member_count data.strategy data.name data.version data.status data.directory_exists"
INVENTORY = {
    "frogman_extension_context":"observed_at source data.extension data.configured data.technology next_step limitations",
    **{name:FROGMAN for name in ("fm_count_extensions","fm_count_trunks","fm_list_extensions","fm_list_trunks","fm_list_ringgroups","fm_get_ringgroup","fm_module_status")},
    "pbx_curated_read": "data.measurement data.value data.detail data.output data.truncated data.sanitized coverage observed_at data.uptime_seconds data.reload_seconds data.active_channels data.active_calls data.calls_processed data.state data.use_count data.observed_queues data.queued_callers data.observed_members data.observed_endpoints data.unavailable_endpoints data.observed_contacts data.available_contacts data.inventory_complete data.schema_version data.in_use_endpoints data.not_in_use_endpoints data.listed_contacts data.nonqualified_contacts data.unavailable_contacts data.version data.max_active_calls data.observed_bridges data.observed_bridge_member_channels data.observed_bridge_technologies data.observed_suspended_technologies data.reported_taskprocessors data.queued_tasks data.nonempty_queues data.largest_current_queue data.historical_max_depth data.processed_tasks data.reported_alerted_subsystems data.observed_registrations data.registered_registrations data.unregistered_registrations data.rejected_registrations data.stopped_registrations data.registered_applications data.observed_modules data.running_modules data.not_running_modules data.observed_codecs data.audio_codecs data.video_codecs data.image_codecs data.text_codecs data.registered_channeltypes data.registered_file_formats data.registered_image_formats data.pjproject_version reason limitations",
    **{name: PBX for name in ("pbx_trunk_status", "pbx_extension_status", "pbx_live_calls", "pbx_diagnose")},
    "propose_agent_create": PROPOSAL,
    "propose_agent_update": PROPOSAL,
    "propose_setting_change": PROPOSAL,
    "list_calls": paths("calls", CALL) + " " + BOUND,
    "self_description": "text",
    "find_contact": "count matches.handle matches.match matches.observed_on matches.source truncated",
    "call_stats": "answer_unknown answered avg_duration_seconds completed failed period total transferred window_hours",
    "list_active_calls": "active_calls available " + paths("sessions","call_id context conversation_state pipeline provider status"),
    "get_call": "found " + BOUND + " " + paths("call",CALL+" conversation_history.at_ms conversation_history.content conversation_history.original_length conversation_history.role conversation_history.truncated next_turn turns_from turns_total"),
    "get_call_stages": "found " + BOUND + " " + paths("stages","at_ms detail name source status") + " " +
                       paths("explain","evidence failing_stage legacy next_step not_observed"),
    "compare_calls": "basis differences.field differences.other differences.this found other_call_id revisions_available revisions_between.rev revisions_between.ts",
    "get_call_logs": "available events.category events.level events.message events.ts found",
    "latency_by_stack": "stacks.median_ms stacks.p95_ms stacks.samples stacks.stack window_hours",
    "system_health": paths("checks", "id title status detail fix source") + " components.name components.state state " + BOUND + " " + paths("alerts", "id kind subject severity summary href"),
    "provider_health": "available providers.name providers.ready",
    "effective_settings": "available section settings",
    "search_knowledge": "status " + paths("passages", "text source note section effective linked_from"),
    "list_agents": paths("agents",AGENT) + " next_after " + BOUND,
    "get_agent": paths("agent",AGENT) + " found " + paths("saved_opening", "text source state effective_resolved effective_text effective_source display_text scope truncated"),
    "list_changes": "available next_before reason " + BOUND + " " + paths("revisions",REV),
    "get_change": "available found reason " + BOUND + " " + paths("revision",REV+" changes.after changes.before changes.path"),
    # Agent-phase tools. ava_read's data is projected by the catalog's reviewed field classes first.
    "discover": "total truncated " + paths("resources", "needs params resource summary topic"),
    "ava_read": "data next_cursor truncated",
    "query_calls": "status refused " + paths("totals", MEASURES) + " " + paths("groups", "group " + MEASURES) + " " +
                   paths("calls", "agent call_id caller_name caller_number duration_seconds outcome pipeline provider routing_method start_time trunk") + " " +
                   paths("coverage", "calls_without_turns complete denominator groups_capped matched scanned trunk_unknown turns_capped tz tz_fallback period_resolved.end period_resolved.label period_resolved.start") + " window.since window.until",
    "search_logs": "available matched projection truncated window.since window.until " + paths("events", "call_id channel_id error_class event level logger message provider stage ts"),
    "query_metrics": "allowlist available refused window_s " + paths("series", "current delta labels metric samples stale"),
}

# Timestamp strings and dynamic, previously authorized change values remain text.
# Counts/durations/flags are typed values rather than telephone numbers.
# Contact handles use cc_ plus lowercase letters, so text scrubbing preserves them.
# Saved opening text/source/state use free-text scrubbing. effective_resolved is a
# typed boolean: the text fallback preserves its bool without widening policy.
CLASSES = {
    "phone": "called_number caller_number",
    "identifier": "channel_id routing_method proposal_id content_hash id subject call_id context_name pipeline_name provider_name context pipeline provider failing_stage name other_call_id rev stack section audio_profile slug voice next_after next_before extension trunkid grpnum tech disabled strategy members",
    "value": "sanitized observed_bridges observed_bridge_member_channels observed_bridge_technologies observed_suspended_technologies observed_registrations registered_registrations unregistered_registrations rejected_registrations stopped_registrations reported_taskprocessors queued_tasks nonempty_queues largest_current_queue historical_max_depth processed_tasks reported_alerted_subsystems registered_applications observed_modules running_modules not_running_modules unavailable_contacts observed_codecs audio_codecs video_codecs image_codecs text_codecs registered_channeltypes registered_file_formats registered_image_formats max_active_calls schema_version in_use_endpoints not_in_use_endpoints listed_contacts nonqualified_contacts observed_queues observed_members observed_endpoints unavailable_endpoints observed_contacts available_contacts inventory_complete uptime_seconds reload_seconds active_channels calls_processed use_count version count answered answer_unknown avg_duration_seconds completed failed total transferred window_hours omitted original_length truncated avg_turn_latency_ms duration_seconds total_turns active_calls available next_turn turns_from turns_total found at_ms legacy revisions_available median_ms p95_ms samples ready is_active is_default has_secret_change configured member_count directory_exists",
    "text": "effective_text effective_source display_text scope effective_resolved abandon_rate abandoned agent allowlist caller_name calls calls_without_turns complete current data delta denominator duration_avg_s duration_p50_s end error_class event failing_stages group groups_capped label labels latency_p50_ms latency_p95_ms latency_turns logger matched metric needs next_cursor params projection refused scanned stage stale start topic trunk trunk_unknown turns_capped tz tz_fallback window_s output measurement value pjproject_version coverage handle match observed_on period reasons warnings kind severity href end_time outcome start_time conversation_state status content role detail source evidence next_step not_observed basis field other this ts category level message state settings display_name reason actor_type summary target after before path title fix limitations observed_at unknown_since technology resource since until registration live_channels queued_callers wait_seconds cause clarification choices tool description text note effective linked_from",
}


def test_all_registered_scalar_and_dynamic_result_fields_have_reviewed_privacy_semantics():
    load_tools()
    assert REGISTRY.keys() == INVENTORY.keys()
    classes = {field: category for category, fields in CLASSES.items() for field in fields.split()}
    for name, fields in INVENTORY.items():
        schema = REGISTRY[name].returns.model_json_schema()
        actual = _leaves(schema, schema.get("$defs", {}))
        assert {".".join(path) for path in actual} == set(fields.split()), name
        for path in actual:
            if name == "search_knowledge" and path[0] == "passages":
                expected = "text"
            elif name.startswith("fm_") and path[-1] in {"name", "version"}:
                expected = "text"
            elif name == "pbx_curated_read" and path == ("data", "version"):
                expected = "text"
            elif name == "pbx_curated_read" and path == ("data", "queued_callers"):
                expected = "value"
            else:
                expected = classes[path[-1]]
            assert field_kind(path) == expected, (name, path)


def test_chat_counts_and_contact_handles_keep_their_values_after_redaction():
    from assistant.redaction import redact_for
    from services.principal import Principal

    viewer = Principal("user", "fixture", "fixture", frozenset({"calls.read"}), False)
    contact = {"handle": "cc_" + "a" * 24, "match": "partial",
               "source": "call_history", "observed_on": "2026-11-24"}
    result = {"count": 1234567890, "matches": [contact], "truncated": True}
    assert redact_for(viewer, result) == result
    stats = {"period": "today", "answered": 1234567890, "answer_unknown": 3}
    assert redact_for(viewer, stats) == stats

    arbitrary = {"before": {"matches": [{"handle": "2025550141"}]}}
    assert redact_for(viewer, arbitrary)["before"]["matches"][0]["handle"] == "••••0141"
