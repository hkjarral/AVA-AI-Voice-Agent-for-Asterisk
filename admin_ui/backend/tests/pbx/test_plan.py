import hashlib
import re

import pytest
from fastapi.encoders import jsonable_encoder
from pydantic import SecretStr

from pbx_helper.blocks import BEGIN, apply_block, find_block
from services import dialplan, pbx_detect, pbx_plan as plans

PASSWORD = "ab12_CD3" * 4
PRIVATE = "other-user-credential-is-private"
FILES = {"dialplan": "extensions_custom.conf", "ari": "ari_additional_custom.conf"}
FIRST = {"dialplan": "extensions.conf", "ari": "ari.conf"}


def fixture(ari=None, dp=None, *, occupied=(), recorded=None, username=None):
    raw = {
        "dialplan": dp if dp is not None else b"; unmanaged operator material\n",
        "ari": ari if ari is not None else f"[elsewhere]\ntype=user\npassword={PRIVATE}\n".encode(),
    }
    targets = []
    for key, contents in raw.items():
        state = find_block(contents)
        targets.append(
            pbx_detect.Target(
                target=key,
                path=FILES[key],
                include_chain=[FIRST[key], FILES[key]],
                block_state=state.kind,
                body_sha256=state.body_sha256,
                sha256=hashlib.sha256(contents).hexdigest(),
                expected_writable=True,
                uid=109,
                gid=110,
                mode=0o640,
            )
        )
    detection = pbx_detect.Detection(
        mode="automatic",
        reason="ready",
        config_dir="/fixture/asterisk",
        socket="/fixture/asterisk.ctl",
        ava_user_in_use="ava" in occupied,
        targets=targets,
    )
    options = plans.PlanOptions(
        preimages=raw,
        loaded_ari_users=occupied,
        password=SecretStr(PASSWORD),
        recorded_body_hashes=recorded or {},
        recorded_username=username,
    )
    return (
        detection,
        [
            {"slug": "sales", "is_active": 1},
            {"slug": "disabled", "is_active": 0},
            {"slug": "desk", "is_active": 1},
        ],
        options,
    )


def test_same_inputs_repeat_actual_agent_generator_and_safe_complete_preview(monkeypatch):
    detection, agents, options = fixture()
    calls = []
    original = dialplan.agent_dialplan

    def render(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(dialplan, "agent_dialplan", render)
    plan = plans.build_plan(detection, agents, options)
    assert [call[0][0] for call in calls] == ["desk", "sales"]
    dp, ari = plan.targets
    assert plan.status == "ready" and plan.ari_username == "ava"
    assert plan.contexts == ("from-ai-agent-desk", "from-ai-agent-sales", "ava-selftest")
    assert original("sales", dialplan.DEFAULT_APP, context="from-ai-agent-sales") in dp.block_body
    assert "[ava-selftest]\nexten => s,1,Answer()\n same => n,Echo()\n" in dp.block_body
    assert "[from-internal-custom]" not in dp.block_body
    assert f"password={PASSWORD}" in ari.block_body
    assert (
        ari.current_sha256 == detection.targets[1].sha256
        and ari.path == "/fixture/asterisk/ari_additional_custom.conf"
    )
    assert "password=********" in ari.masked_preview
    assert all(
        secret not in surface
        for secret in (PASSWORD, PRIVATE, "unmanaged operator material")
        for surface in (str(jsonable_encoder(plan)), plan.model_dump_json(), repr(plan), str(plan))
    )
    assert (
        plans.build_plan(detection, list(reversed(agents)), options).targets[1].block_body
        == ari.block_body
    )
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", plans.generate_password().get_secret_value())


def test_provenance_and_replacement_decision_never_expose_operator_lines():
    det, agents, opts = fixture()
    first = plans.build_plan(det, agents, opts)
    dp, ari = (target.block_body.encode() for target in first.targets)
    known = {"dialplan": hashlib.sha256(dp).hexdigest(), "ari": hashlib.sha256(ari).hexdigest()}
    det, agents, opts = fixture(
        ari=apply_block(b"", ari),
        dp=apply_block(b"", dp),
        recorded=known,
        username="ava",
        occupied=["ava"],
    )
    assert plans.build_plan(det, agents, opts).status == "already_up_to_date"
    edited = ari.replace(b"read_only=no", b"read_only=yes") + f"; secret {PRIVATE}\n".encode()
    det, agents, opts = fixture(
        ari=apply_block(b"", edited),
        dp=apply_block(b"", dp),
        recorded=known,
        username="ava",
        occupied=["ava"],
    )
    plan = plans.build_plan(det, agents, opts)
    assert plan.status == "needs_decision" and plan.targets[1].needs_decision
    assert (
        "read_only=yes" in plan.targets[1].masked_diff and "read_only=no" in plan.targets[1].masked_diff
    )
    assert PRIVATE not in plan.model_dump_json() and PASSWORD not in plan.model_dump_json()
    # Matching bytes without a trusted previous receipt still require an operator decision.
    det, agents, opts = fixture(ari=apply_block(b"", ari))
    assert plans.build_plan(det, agents, opts).status == "needs_decision"


def test_foreign_username_and_hash_drift():
    det, agents, opts = fixture(ari=b"[ava]\npassword=foreign\n", occupied=["ava"])
    first = plans.build_plan(det, agents, opts)
    assert re.fullmatch(r"ava-[a-f0-9]{4}", first.ari_username)
    det, agents, opts = fixture(ari=b"[ava]\npassword=foreign\n", occupied=["ava", first.ari_username])
    assert plans.build_plan(det, agents, opts).ari_username not in {"ava", first.ari_username}
    det.targets[0].sha256 = "a" * 64
    with pytest.raises(plans.PlanError, match="target_changed"):
        plans.build_plan(det, agents, opts)


def test_connected_password_is_untouched_and_does_not_require_ari_bytes():
    from dataclasses import replace

    detection, agents, options = fixture()
    detection.connection_status = "connected"
    options = replace(
        options, preimages={"dialplan": options.preimages["dialplan"]}, loaded_ari_users=None
    )
    plan = plans.build_plan(detection, agents, options)
    assert plan.ari_username is None and [row.target for row in plan.targets] == ["dialplan"]


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        ("9281", "sales", "free"),
        ("9280", "sales", "occupied"),
        ("9280", "sales", "unknown"),
        ("9280", "disabled", "free"),
    ],
)
def test_optional_extension_requires_exact_live_evidence_and_enabled_agent(evidence):
    from dataclasses import replace

    detection, agents, options = fixture()
    check = plans.ExtensionCheck(*evidence) if evidence else None
    with pytest.raises(plans.PlanError, match="extension_not_verified"):
        plans.build_plan(
            detection, agents, replace(options, test_extension="9280", extension_check=check)
        )


def test_optional_extension_preview_applies_only_to_the_selected_route():
    from dataclasses import replace

    detection, agents, options = fixture()
    options = replace(
        options, test_extension="9280", extension_check=plans.ExtensionCheck("9280", "sales", "free")
    )
    plan = plans.build_plan(detection, agents, options)
    assert "from-internal-custom" in plan.contexts
    assert (
        "[from-internal-custom]\nexten => 9280,1,Goto(from-ai-agent-sales,s,1)"
        in plan.targets[0].masked_preview
    )


def test_old_or_invalid_structures_and_bounded_contexts_have_fixed_refusals():
    det, agents, opts = fixture(dp=b"; BEGIN AVA\nsecret\n")
    with pytest.raises(plans.PlanError, match="damaged_markers"):
        plans.build_plan(det, agents, opts)
    det, agents, opts = fixture()
    for slug in ("sales\n[other]", "..", PRIVATE + ";secret"):
        with pytest.raises(plans.PlanError, match="^invalid_agent$"):
            plans.build_plan(det, [{"is_active": True, "slug": slug}], opts)
    rows = [{"is_active": True, "slug": "z" * 60 + f"{i:04}"} for i in range(32)]
    with pytest.raises(plans.PlanError, match="^too_many_contexts$"):
        plans.build_plan(det, rows, opts)
    bounded = plans.build_plan(det, rows[:-1], opts)
    assert len(set(bounded.contexts)) == 32 and max(map(len, bounded.contexts)) <= 64


def test_first_append_preview_includes_real_newline_provenance_and_line_endings():
    det, agents, opts = fixture(dp=b"; operator-only private line\r\n; other private text")
    preview = plans.build_plan(det, agents, opts).targets[0].masked_preview
    assert preview.startswith("\r\n" + BEGIN.decode() + "\r\n; AVA: this file had no final newline\r\n")
    assert preview.endswith("; END AVA\r\n") and "private" not in preview


def test_inconsistent_loaded_user_snapshot_cannot_select_an_occupied_username():
    det, agents, opts = fixture(occupied=[])
    det.ava_user_in_use = True
    with pytest.raises(plans.PlanError, match="^ari_users_unverified$"):
        plans.build_plan(det, agents, opts)


@pytest.mark.parametrize("context", ["from-ai-agent-sales", "ava-selftest"])
def test_contexts_already_in_unmanaged_dialplan_require_resolution(context):
    det, agents, opts = fixture(dp=f"[{context}]\nexten => s,1,Hangup()\n".encode())
    with pytest.raises(plans.PlanError, match="^context_collision$"):
        plans.build_plan(det, agents, opts)


def test_disabling_agent_warns_which_committed_route_stops_reaching_ava():
    det, agents, opts = fixture()
    previous = plans.build_plan(det, agents, opts).targets[0].block_body.encode()
    det, agents, opts = fixture(
        dp=apply_block(b"", previous), recorded={"dialplan": hashlib.sha256(previous).hexdigest()}
    )
    reduced = [row for row in agents if row["slug"] != "sales"]
    plan = plans.build_plan(det, reduced, opts)
    assert any(
        "from-ai-agent-sales" in message and "no longer reach AVA" in message
        for message in plan.targets[0].warnings
    )
    assert "from-ai-agent-sales will no longer reach AVA" in plan.targets[0].masked_diff
    foreign = previous + b"[from-ai-agent-private-name]\n"
    det, _, opts = fixture(
        dp=apply_block(b"", foreign), recorded={"dialplan": hashlib.sha256(previous).hexdigest()}
    )
    assert "private-name" not in plans.build_plan(det, reduced, opts).model_dump_json()


def test_case_only_context_collision_is_refused():
    det, _, opts = fixture()
    with pytest.raises(plans.PlanError, match="^context_collision$"):
        plans.build_plan(det, [{"slug": slug, "is_active": True} for slug in ("sales", "Sales")], opts)


def test_detected_subdirectory_is_preserved_and_cannot_disagree_with_chain():
    det, agents, opts = fixture()
    row = det.targets[0]
    row.path = "operator/includes/extensions_custom.conf"
    row.include_chain[-1] = row.path
    assert (
        plans.build_plan(det, agents, opts).targets[0].path
        == "/fixture/asterisk/operator/includes/extensions_custom.conf"
    )
    row.include_chain[-1] = "other/extensions_custom.conf"
    with pytest.raises(plans.PlanError, match="^targets_unverified$"):
        plans.build_plan(det, agents, opts)
