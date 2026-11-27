"""Compiled and Python safe parsing preserve the configuration contract."""
import json

import pytest
import yaml

from api import config
from test_onboarding_effective_config_reads import PUBLIC_CONFIGS


def parsed_with(monkeypatch, compiled, content):
    with monkeypatch.context() as patch:
        patch.setattr(yaml, "__with_libyaml__", compiled)
        return config._safe_load_no_duplicates(content)


def test_python_safe_loader_is_available_without_the_compiled_class(monkeypatch):
    monkeypatch.setattr(yaml, "__with_libyaml__", True)
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    assert config._safe_load_no_duplicates("answer: 42\n") == {"answer": 42}


@pytest.mark.parametrize("compiled", [False, True])
def test_selected_safe_parser_constructs_each_document_once(monkeypatch, compiled):
    if not hasattr(yaml, "CSafeLoader"):
        pytest.skip("Compiled loader is unavailable")
    used = []
    python_loader, compiled_loader = yaml.SafeLoader, yaml.CSafeLoader

    class PythonLoader(python_loader):
        def __init__(self, stream):
            used.append("python")
            super().__init__(stream)

    class CompiledLoader(compiled_loader):
        def __init__(self, stream):
            used.append("compiled")
            super().__init__(stream)

    monkeypatch.setattr(yaml, "SafeLoader", PythonLoader)
    monkeypatch.setattr(yaml, "CSafeLoader", CompiledLoader)
    assert parsed_with(monkeypatch, compiled, "answer: 42\n") == {"answer": 42}
    assert used == ["compiled" if compiled else "python"]


@pytest.mark.parametrize("path", PUBLIC_CONFIGS, ids=lambda path: path.name)
def test_public_documents_have_identical_safe_loader_payloads(monkeypatch, path):
    if not hasattr(yaml, "CSafeLoader"):
        pytest.skip("Compiled loader is unavailable")
    content = path.read_text()
    assert parsed_with(monkeypatch, True, content) == parsed_with(monkeypatch, False, content)


@pytest.mark.parametrize("content", [
    "", "null\n", "[]\n", "answer: true\n", "text: café\n",
    "shared: &shared {answer: 42}\ncopy: *shared\n",
    "base: &base {first: 1}\nmerged: {<<: *base, second: 2}\n",
    "yes: first\ntrue: second\n",  # Preserve existing safe-constructor key semantics.
    "value: .inf\n", "value: .nan\n",
])
def test_safe_loader_scalar_alias_and_merge_semantics_match(monkeypatch, content):
    if not hasattr(yaml, "CSafeLoader"):
        pytest.skip("Compiled loader is unavailable")
    values = [parsed_with(monkeypatch, compiled, content) for compiled in (False, True)]
    assert json.dumps(values[0], sort_keys=True) == json.dumps(values[1], sort_keys=True)


@pytest.mark.parametrize("content", [
    "mapping: [\n", "answer: 1\nanswer: 2\n",
    "nested: {duplicate: first, duplicate: second}\n",
    "recursive: &recursive {self: *recursive}\n",
    "list: &list [*list]\n", ".nan: invalid\n",
    "!!python/object/apply:os.system [synthetic-command]\n",
    "!unrecognized synthetic\n",
])
def test_both_safe_loaders_reject_the_same_invalid_documents(monkeypatch, content):
    if not hasattr(yaml, "CSafeLoader"):
        pytest.skip("Compiled loader is unavailable")
    errors = []
    for compiled in (False, True):
        with pytest.raises(yaml.YAMLError) as error:
            parsed_with(monkeypatch, compiled, content)
        errors.append(type(error.value))
    assert errors[0] is errors[1]
