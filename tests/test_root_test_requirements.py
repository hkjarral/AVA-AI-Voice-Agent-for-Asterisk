"""The CI test union retains complete constraints and refuses silent pin drift."""
from pathlib import Path

import pytest
from scripts.root_test_requirements import MANIFESTS, requirements, TEST_OVERRIDES, union

ROOT = Path(__file__).resolve().parents[1]


def test_complete_canonical_union_preserves_extras_and_compatible_constraints():
    result = requirements(ROOT)
    for relative in ('requirements.txt', 'requirements-dev.txt', 'admin_ui/backend/requirements.txt'):
        for raw in (ROOT / relative).read_text().splitlines():
            line = raw.split('#', 1)[0].strip()
            if line and line not in {value[1] for value in TEST_OVERRIDES.values()}:
                assert line in result
    for core, admin in TEST_OVERRIDES.values():
        assert core in result and admin not in result


def examples():
    root, dev, admin = MANIFESTS
    return {
        root: "\n".join(pair[0] for pair in TEST_OVERRIDES.values()) + "\nExample.Lib[io]==1.0",
        dev: "Other>=2",
        admin: "\n".join(pair[1] for pair in TEST_OVERRIDES.values()) + "\nexample_lib==1.0.0\nOther==3",
    }


def test_union_keeps_extras_compatible_pins_and_ranges():
    assert set(union(examples())) >= {"Example.Lib[io]==1.0", "example_lib==1.0.0", "Other>=2", "Other==3"}


@pytest.mark.parametrize("relative", [MANIFESTS[0], MANIFESTS[2]])
def test_changed_conflicting_pin_requires_explicit_review(relative):
    inputs = examples()
    inputs[relative] = inputs[relative].replace("structlog==", "structlog>=1,==")
    with pytest.raises(ValueError, match="pin precedence: structlog"):
        union(inputs)


def test_conflict_lists_every_source_before_resolution():
    inputs = examples()
    inputs[MANIFESTS[1]] += "\nexample-LIB == 2\nOther==4"
    with pytest.raises(ValueError, match="example-lib") as error:
        union(inputs)
    assert all(path in str(error.value) for path in MANIFESTS)
    assert "other:" in str(error.value)


def test_live_agent_eval_install_has_compatible_direct_pins():
    """The live job installs the offline suite (including the harness) with Admin."""
    from scripts.root_test_requirements import pin_conflicts

    suite = 'tests/agent_evals/requirements.txt'
    manifests = {'admin_ui/backend/requirements.txt': (ROOT / 'admin_ui/backend/requirements.txt').read_text()}
    direct = []
    for line in (ROOT / suite).read_text().splitlines():
        if line.startswith('-r '):
            included = ((ROOT / suite).parent / line[3:].strip()).resolve()
            manifests[str(included.relative_to(ROOT))] = included.read_text()
        else:
            direct.append(line)
    manifests[suite] = '\n'.join(direct)
    assert pin_conflicts(manifests) == []
