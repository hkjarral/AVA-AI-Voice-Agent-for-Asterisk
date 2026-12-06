"""The existing strict configuration parser, shared without app initialization."""
import math
from typing import Optional

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, SequenceNode, ScalarNode


class _RecursiveYamlAliasError(ConstructorError):
    """Raised when YAML aliases create a cycle in the configuration graph."""


class _NonFiniteYamlKeyError(ConstructorError):
    """Raised when a YAML mapping uses a non-JSON-compatible numeric key."""


def _assert_no_duplicate_yaml_keys(
    node: yaml.Node,
    visiting: Optional[set[int]] = None,
) -> None:
    """
    Detect duplicate mapping keys before calling yaml.safe_load().

    We avoid yaml.load() here to keep CodeQL happy while still enforcing our
    "no duplicate keys" constraint for Admin UI config edits.
    """
    if not isinstance(node, (MappingNode, SequenceNode)):
        return

    active = visiting if visiting is not None else set()
    node_id = id(node)
    if node_id in active:
        raise _RecursiveYamlAliasError(
            "while constructing the configuration",
            node.start_mark,
            "found recursive YAML alias",
            node.start_mark,
        )

    active.add(node_id)
    try:
        if isinstance(node, MappingNode):
            seen: dict[str, ScalarNode] = {}
            for key_node, value_node in node.value:
                # Config files use string keys; if not, fall back to a stable repr.
                if isinstance(key_node, ScalarNode):
                    if key_node.tag == "tag:yaml.org,2002:float":
                        parsed_key = yaml.safe_load(key_node.value)
                        if isinstance(parsed_key, float) and not math.isfinite(parsed_key):
                            raise _NonFiniteYamlKeyError(
                                "while constructing a mapping",
                                node.start_mark,
                                f"found non-finite numeric key ({key_node.value!r})",
                                key_node.start_mark,
                            )
                    key = str(key_node.value)
                else:
                    key = str(key_node)
                if key in seen:
                    raise ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        f"found duplicate key ({key!r})",
                        key_node.start_mark,
                    )
                if isinstance(key_node, ScalarNode):
                    seen[key] = key_node
                _assert_no_duplicate_yaml_keys(value_node, active)
        else:
            for item in node.value:
                _assert_no_duplicate_yaml_keys(item, active)
    finally:
        active.remove(node_id)


def _safe_load_no_duplicates(content: str):
    # Compose and construct once with the same SafeConstructor implementation.
    loader_type = getattr(yaml, "CSafeLoader", yaml.SafeLoader) if getattr(yaml, "__with_libyaml__", False) else yaml.SafeLoader
    loader = loader_type(content)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _assert_no_duplicate_yaml_keys(node)
        return loader.construct_document(node)
    finally:
        loader.dispose()
