"""The saved operator choice is checked again for every model round."""
from types import SimpleNamespace

from src.core.assistant_providers import _choices, opted_in_provider


def settings():
    from api.config import _read_merged_config_dict
    try:
        config = _read_merged_config_dict()
        providers = [c.provider for c in _choices(SimpleNamespace(providers=config.get("providers", {})))]
        selected = opted_in_provider(config.get("operator_assistant"))
        configured = config.get("operator_assistant") or {}
        chosen = configured.get("provider") if isinstance(configured, dict) else None
        return {"enabled": bool(selected and selected in providers), "provider": chosen if chosen in providers else None,
                "providers": providers}
    except (OSError, TypeError, ValueError, AttributeError):
        return {"enabled": False, "provider": None, "providers": []}
