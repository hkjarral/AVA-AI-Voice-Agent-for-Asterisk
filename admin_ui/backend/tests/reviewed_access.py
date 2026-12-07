"""Independent access contract for the real route matrix and its structural guard."""
import json
from pathlib import Path

# Body-based reads need a separate review even when listed in the access fixture.
NON_READ_CAPABILITIES = {
    ("PUT", "/api/frogman/groups"): "A current named administrator approves the full passive group map with group and connection CAS versions, current session-generation fence and audit; no PBX change.",
    ("POST", "/api/frogman/discover"): "A named administrator with current configuration approval can test the saved connection and read its catalog.",
    ("PUT", "/api/frogman/settings"): "An administrator can replace the private connector credential and origin after a fresh version and permission check.",
    ("PUT", "/api/chat/phone-lines/{line_id}/name"): "A named current administrator with configuration approval CAS-saves an audited AVA display alias for an exact freshly verified registration; no PBX configuration changes.",
    ("POST", "/api/pbx/catalog/read"): "A human with configuration read access requests one enabled display from the closed grammar; channel and queue counts also require call read access.",
    ("PUT", "/api/pbx/catalog/settings"): "An administrator session with configuration approval saves version-checked display groups and an access audit entry.",
    ("PUT", "/api/chat/alert-settings"): "An administrator session with configuration approval saves version-checked operator alert kinds, eligible transfer extensions and bounded thresholds through the access audit outbox.",
    ("PUT", "/api/chat/business-profile"): "An administrator saves a version-checked operator profile through Change History.",
    ("DELETE", "/api/chat/me/notes/{number}"): "A named operator may delete only their own saved note.",
    ("POST", "/api/notices/{notice_id}/read"): "A signed-in account marks one current notice read in its own UI preferences.",
    ("POST", "/api/notices/{notice_id}/dismiss"): "A signed-in account hides one current What's new notice in its own UI preferences.",
    ("POST", "/api/calls/{record_id}/notes"): "A named content-granted operator may create a note on a live ordinary call.",
    ("PATCH", "/api/calls/{record_id}/notes/{note_id}"): "Authors and named administrators may edit a live ordinary call note with a matching version.",
    ("PUT", "/api/chat/actions/master"): "Administrator changes the installation chat action master switch.",
    ("PUT", "/api/chat/actions/settings/{name}"): "Administrator changes a registered chat action switch.",
    ("PUT", "/api/chat/actions/backups"): "Administrator selects version-checked backup engines for eligible agents; this saves configuration without switching calls.",
    ("POST", "/api/chat/actions/engine-check/{name}"): "Administrator starts a bounded, configured engine session check without caller content or a call.",
    ("PUT", "/api/chat/calling"): "Administrator saves version-checked calling hours, limits and the eligible outbound agent through audited controls.",
    ("PUT", "/api/chat/calling/suppression"): "Administrator changes the system do-not-call list with a matching controls version and number-free audit.",
    ("POST", "/api/chat/bot/calling/route-test"): "Administrator with configuration read access runs a read-only check of outbound routes and trunk status for one entered number; no PBX change, no call and no audit write.",
    ("POST", "/api/chat/calling/drafts/{job_id}/approve"): "Only the original currently linked administrator with explicit outbound.call may approve the exact version/hash through the shared action switch, ceiling and single-attempt mechanism.",
    ("PUT", "/api/chat/approval-settings"): "Administrator changes the installation chat approval policy.",
    ("POST", "/api/chat/proposal-review"): "Administrator permits one exact proposal in their own linked direct chat.",
    ("POST", "/api/chat/me/reports"): "Create an owned report for a linked recipient.",
    ("PUT", "/api/chat/me/reports/{handle}"): "Change an owned report schedule or pause it.",
    ("DELETE", "/api/chat/me/reports/{handle}"): "Cancel an owned report.",
    ("POST", "/api/chat/me/reports/{handle}/send"): "Request a fresh delivery under current grants.",
    ("POST", "/internal/chat/proposal-decision"): "A current linked administrator decides one exact delivered card in a direct conversation.",
    ("POST", "/internal/chat/deliveries"): "Service a stored subscription for the verified chat installation.",
    ("POST", "/internal/chat/live-calls"): "List and confirm live call one-liners for the verified chat installation's every-call recipients.",
    ("PUT", "/api/chat/activity/settings"): "Administrator changes opt-in retention of linked chat troubleshooting text.",
    ("PUT", "/api/chat/activity/eval-capture"): "Administrator turns the seven-day redacted assistant evaluation capture on or off.",
    ("DELETE", "/api/chat/links/{link_id}"): "Administrator removes one external chat association.",
    ("DELETE", "/api/chat/groups/{channel}/{group_id}"): "Administrator removes a chat group audience.",
    ("PUT", "/api/chat/groups"): "Administrator registers a chat group audience.",
    ("POST", "/api/chat/groups/{channel}/{group_id}/allow"): "Administrator turns on a pending chat group at a chosen audience.",
    ("PATCH", "/api/chat/groups/{channel}/{group_id}"): "Administrator changes a chat group's audience or reply mode.",
    ("PUT", "/api/chat/groups/pause"): "Administrator pauses or resumes all group replies, with audit.",
    ("POST", "/api/ava-bot/onboarding"): "Count one guided-setup step; counters only, nothing identifying.",
    ("POST", "/api/chat/bot/telegram/check"): "Check a typed Telegram token with Telegram; nothing is stored or logged.",
    ("PUT", "/api/chat/me/feed"): "Change the call-card level of the caller's own linked chat.",
    ("POST", "/api/chat/bot/remove"): "A current named administrator with configuration approval chooses whole-service keep or erase removal through the audited fixed installer; no bearer, phone or linked chat approval.",
    ("POST", "/api/chat/bot/retry"): "Retry the optional bot package from a named administrator session.",
    ("POST", "/api/system/host-network/fix"): "After explicit confirmation, run the fixed host network script on the host through the update helper.",
    ("POST", "/api/chat/bot/channels/whatsapp/service"): "Start or stop the optional local WhatsApp service through the fixed updater script from an administrator session.",
    ("PUT", "/api/chat/bot/channels/{channel}"): "Save settings for a specific optional chat adapter from an administrator session.",
    ("PUT", "/api/chat/bot"): "Save optional bot settings from a named administrator session.",
    ("POST", "/internal/chat/control"): "Provide fixed installation control operations to the paired local bot.",
    ("POST", "/internal/chat/redeem"): "Redeem a link code from a signed chat identity.",
    ("POST", "/internal/chat/message"): "Resolve a signed channel sender for one message.",
    ("POST", "/internal/agent/bootstrap"): "Admit the signed assistant container and return revocations; no account grant.",
    ("POST", "/internal/agent/health"): "Record the signed assistant container's heartbeat and turn states.",
    ("POST", "/internal/agent/context"): "Return context for a Core-admitted turn after re-resolving its sender.",
    ("POST", "/internal/agent/intent"): "A signed agent requests one bounded Core-built classification from the admitted current operator request; Core persists the result without granting execution authority.",
    ("POST", "/internal/agent/complete"): "Forward one bounded model round for a Core-admitted turn.",
    ("POST", "/internal/agent/tool"): "Run one tool through the dispatcher and admission as the turn's sender.",
    ("POST", "/internal/agent/cancel_pending"): "A signed assistant container declines one pending card only as its freshly resolved owner; persist cancellation and terminal turn settlement without execution or an approval grant.",
    ("POST", "/internal/agent/action"): "Prepare one confirmation card through admission; never an execution.",
    ("POST", "/internal/agent/reply"): "Store and deliver one reply for a Core-admitted turn, idempotent per sequence.",
    ("POST", "/internal/agent/ack"): "Acknowledge one delivered resume for a Core-admitted turn.",
    ("POST", "/internal/agent/investigation"): "Close the turn's investigation and open a new one in the same conversation.",
    ("POST", "/api/system/phone-pairing/repair"): "Rotate the engine-owned phone signing identity from an administrator session.",
    ("PUT", "/api/call-ava"): "Update versioned phone settings from an administrator session.",
    ("POST", "/api/call-ava/locks/{id}/clear"): "Dismiss a single private phone lock from an administrator session.",
    ("POST", "/api/call-ava/regenerate-pin"): "Rotate the phone PIN from an administrator session.",
    ("WS", "/api/agents/test/audio"): "Test a draft using an administrator microphone session.",
    ("WS", "/api/agents/{slug}/test/audio"): "Test a saved agent using an administrator microphone session.",
    ("POST", "/api/pbx/selftest"): "Start an internal route and echo diagnostic in an administrator session.",
    ("POST", "/api/pbx/confirm-audio"): "Record the administrator’s real-call audio observation.",
    ("POST", "/api/pbx/plan"): "Create a pending managed plan in the administrator’s own session.",
    ("POST", "/api/pbx/apply"): "Apply the reviewed plan in the administrator's own session.",
    ("POST", "/api/pbx/resolve"): "Recover the specified interrupted operation in the administrator's own session.",
    ("POST", "/api/pbx/undo"): "Undo AVA-owned PBX changes in the administrator's own session.",
    ("POST", "/api/knowledge/test-question"): "Inspect read-only passage selection over the selected knowledge folders.",
    ("PATCH", "/api/assistant/proposals/{id}"): "Revise the exact pending draft in an administrator session.",
    ("POST", "/api/assistant/proposals/{id}/approve"): "Apply the reviewed version once in an administrator session.",
    ("POST", "/api/assistant/proposals/{id}/reject"): "Dismiss the reviewed version in an administrator session.",
    ("POST", "/api/agents/test/turn"): "Test a draft with a bounded model turn and no call or tool execution.",
    ("POST", "/api/agents/{slug}/test/turn"): "Test a saved agent with a bounded model turn and no call or tool execution.",
    ("POST", "/api/assistant/ask"): "Answer a read-only operator question supplied in the request body.",
    ("POST", "/api/assistant/tools/{name}"): "Invoke a scoped read tool with structured arguments.",
    ("POST", "/api/support/call-bundle"): "Download the diagnostics selected for a call.",
}


def reviewed_routes():
    groups = json.loads(Path(__file__).with_name("fixtures").joinpath("reviewed_route_access.json").read_text())
    return {tuple(entry.split(" ", 1)): access for access, entries in groups.items() for entry in entries}


def differences(mounted, reviewed):
    problems = []
    actual = {pair: access for pair, access in mounted.items() if access != "admin"}
    for pair in sorted(actual.keys() | reviewed.keys()):
        if actual.get(pair) != reviewed.get(pair):
            problems.append(f"{pair}: expected {reviewed.get(pair)}, mounted {actual.get(pair)}")
    for pair, access in actual.items():
        if (access.startswith(("cap(", "service(", "session(", "chat-approval(")) and pair[0] not in {"GET", "HEAD"}
                and pair not in NON_READ_CAPABILITIES):
            problems.append(f"Unreviewed non-read method for {access}: {pair}")
    return problems
