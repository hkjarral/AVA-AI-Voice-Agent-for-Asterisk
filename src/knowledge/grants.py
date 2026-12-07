"""Folder grants stored on an Agent and checked against its current vault."""

import json

from .vault import GENERAL, VaultPathError, _directory, _vault_fd, validate_name


def agent_folders(tool_configs) -> list[str]:
    if tool_configs is None or tool_configs == "":
        return []
    if isinstance(tool_configs, str):
        tool_configs = json.loads(tool_configs)
    if not isinstance(tool_configs, dict):
        raise ValueError("Invalid Agent tool configuration")
    if "search_knowledge" not in tool_configs:
        return []
    scope = tool_configs["search_knowledge"]
    if (
        not isinstance(scope, dict)
        or set(scope) != {"folders"}
        or not isinstance(scope["folders"], list)
    ):
        raise ValueError("Knowledge access needs a list of folders")
    return list(dict.fromkeys(validate_name(name) for name in scope["folders"]))


def existing_folders(names, *, data_dir=None) -> list[str]:
    if not names:
        return []
    allowed = []
    try:
        with _vault_fd(data_dir) as root:
            for name in dict.fromkeys(names):
                name = validate_name(name)
                if name == GENERAL:
                    allowed.append(name)
                    continue
                try:
                    with _directory(name, parent_fd=root):
                        allowed.append(name)
                except (OSError, VaultPathError):
                    continue
    except (OSError, VaultPathError):
        return []
    return allowed



def needs_hosted_prompt(kind, prompt):
    return kind == "elevenlabs_agent" and not (isinstance(prompt, str) and prompt.strip())
