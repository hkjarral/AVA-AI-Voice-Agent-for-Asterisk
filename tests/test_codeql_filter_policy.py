"""Pin the reviewed CodeQL exceptions without excluding files from other queries."""
from pathlib import Path
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
LEGACY = {
    ("admin_ui/backend/api/config.py", "py/path-injection"),
    ("admin_ui/backend/api/config.py", "py/clear-text-storage-sensitive-data"),
    ("src/config/provider_instances.py", "py/path-injection"),
    ("src/config/provider_instances.py", "py/clear-text-storage-sensitive-data"),
}
# Each pair is a reviewed exception; new pairs require another disposition.
AUDITED = {
    ('src/knowledge/vault.py', 'py/path-injection'),
    ('admin_ui/backend/services/pbx_journal.py', 'py/path-injection'),
    ('admin_ui/backend/services/knowledge_writes.py', 'py/path-injection'),
    ('admin_ui/backend/services/knowledge_uploads.py', 'py/path-injection'),
    ('admin_ui/backend/services/knowledge_recovery.py', 'py/path-injection'),
    ('admin_ui/backend/services/host_network_fix.py', 'py/path-injection'),
    ('admin_ui/backend/services/update_build_retry.py', 'py/path-injection'),
    ('admin_ui/backend/tests/test_sqlite_file_locking.py', 'py/overly-permissive-file'),
    ('ava_bot/tests/harness/conftest.py', 'py/overly-permissive-file'),
    ('ava_bot/tests/harness/test_signing.py', 'py/overly-permissive-file'),
    ('tests/upgrade/test_prepare8_host.py', 'py/overly-permissive-file'),
    ('admin_ui/backend/services/agent_command_key.py', 'py/overly-permissive-file'),
    ('ava_bot/migration.py', 'py/overly-permissive-file'),
    ('admin_ui/backend/services/knowledge_writes.py', 'py/overly-permissive-file'),
    ('cli/internal/prepare8/host.py', 'py/overly-permissive-file'),
    ('admin_ui/backend/services/config_state.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/services/checklist.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/services/pbx_plan.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/pbx_helper/blocks.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/pbx_helper/ops.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/tests/pbx/test_ops.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/tests/pbx/test_setup_api.py', 'py/weak-sensitive-data-hashing'),
    ('admin_ui/backend/tests/frogman/test_trusted_ca.py', 'py/insecure-protocol'),
    ('tests/qualification/optional_package/k2fu_scenario.py', 'py/clear-text-storage-sensitive-data'),
    ('admin_ui/backend/services/telegram_admin.py', 'py/partial-ssrf'),
    ('admin_ui/backend/api/system.py', 'py/partial-ssrf'),
    ('admin_ui/backend/api/agents.py', 'py/stack-trace-exposure'),
    ('admin_ui/backend/api/chat_calling.py', 'py/stack-trace-exposure'),
    ('src/core/playback_manager.py', 'py/overly-permissive-file'),
    ('scripts/optional-whatsapp.py', 'py/clear-text-storage-sensitive-data'),
}


def _workflow():
    return yaml.load((ROOT / ".github/workflows/codeql.yml").read_text(), Loader=yaml.BaseLoader)


def _validate_patterns(patterns, reasons=None):
    if reasons is None:
        reasons = (ROOT / ".github/workflows/codeql.yml").read_text()
    seen = set()
    for line in patterns.splitlines():
        line = line.strip()
        if not line:
            continue
        assert line.startswith("-") and not any(c in line for c in "*?[]!"), line
        pair = tuple(line[1:].split(":"))
        assert pair in LEGACY | AUDITED, pair
        assert pair not in seen, pair
        assert pair in LEGACY or ("# " + ":".join(pair) + " — ") in reasons, pair
        seen.add(pair)
    assert seen == LEGACY | AUDITED


def test_codeql_filters_are_exact_reviewed_pairs_with_reasons():
    steps = _workflow()["jobs"]["analyze"]["steps"]
    filters = [step for step in steps if step.get("uses") == "advanced-security/filter-sarif@v1"]
    assert len(filters) == 1
    _validate_patterns(filters[0]["with"]["patterns"])


@pytest.mark.parametrize("bad", [
    "-admin_ui/backend/api/outbound.py:py/path-injection",
    "-admin_ui/backend/api/support.py:py/polynomial-redos",
    "-admin_ui/backend/services/agent_files.py:py/polynomial-redos",
    "-admin_ui/backend/api/system.py:py/stack-trace-exposure",
    "-local_ai_server/stt_backends.py:py/clear-text-logging-sensitive-data",
    "-**:py/path-injection",
])
def test_filter_policy_rejects_unreviewed_broad_real_fix_or_unreasoned_entry(bad):
    with pytest.raises(AssertionError):
        steps = _workflow()["jobs"]["analyze"]["steps"]
        patterns = next(step["with"]["patterns"] for step in steps if step.get("uses") == "advanced-security/filter-sarif@v1")
        _validate_patterns(patterns + "\n" + bad)


def test_each_new_filter_requires_its_own_reason():
    steps = _workflow()["jobs"]["analyze"]["steps"]
    patterns = next(step["with"]["patterns"] for step in steps if step.get("uses") == "advanced-security/filter-sarif@v1")
    source = (ROOT / ".github/workflows/codeql.yml").read_text()
    for pair in AUDITED:
        prefix = "# " + ":".join(pair) + " — "
        reason_line = next(line for line in source.splitlines() if prefix in line)
        assert reason_line.split(prefix, 1)[1].strip()
        with pytest.raises(AssertionError):
            _validate_patterns(patterns, source.replace(reason_line, ""))


def test_codeql_extended_queries_and_filtered_upload_gate_remain_enabled():
    steps = _workflow()["jobs"]["analyze"]["steps"]
    init = next(step for step in steps if step.get("uses") == "github/codeql-action/init@v4")
    assert init["with"]["queries"] == "security-extended"
    assert init["with"]["config-file"] == "./.github/codeql/codeql-config.yml"
    analysis = next(step for step in steps if step.get("uses") == "github/codeql-action/analyze@v4")
    filtering = next(step for step in steps if step.get("uses") == "advanced-security/filter-sarif@v1")
    upload = next(step for step in steps if step.get("uses") == "github/codeql-action/upload-sarif@v4")
    assert analysis["with"]["upload"] == "failure-only"
    assert analysis["with"]["output"] == "sarif-results"
    assert filtering["with"]["input"] == filtering["with"]["output"] == "sarif-results/python.sarif"
    assert upload["with"]["sarif_file"] == "sarif-results/python.sarif"
    assert steps.index(analysis) < steps.index(filtering) < steps.index(upload)
    for step in (init, analysis, filtering, upload):
        assert "if" not in step and step.get("continue-on-error", "false") == "false"
    config = yaml.load((ROOT / ".github/codeql/codeql-config.yml").read_text(), Loader=yaml.BaseLoader)
    assert config["paths-ignore"] == ["admin_ui/backend/api/config.py", "src/config/provider_instances.py"]
    assert config["queries"] == [{"uses": "security-extended"}]


def test_runtime_whatsapp_exception_requires_private_create_and_parent_checks():
    source = (ROOT / "scripts/optional-whatsapp.py").read_text()
    import ast
    tree = ast.parse(source)
    write = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "write_private")
    calls = [node for node in ast.walk(write) if isinstance(node, ast.Call)]
    assert sum(isinstance(call.func, ast.Name) and call.func.id == "require_private" for call in calls) == 2
    assert "parent_before.st_dev, parent_before.st_ino" in ast.get_source_segment(source, write)
    create = next(call for call in calls if isinstance(call.func, ast.Attribute) and call.func.attr == "open")
    assert ast.literal_eval(create.args[2]) == 0o600
    assert "O_EXCL" in ast.unparse(create.args[1]) and "O_NOFOLLOW" in ast.unparse(create.args[1])
