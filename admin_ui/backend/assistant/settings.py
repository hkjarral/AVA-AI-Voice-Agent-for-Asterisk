"""The saved operator choice is checked again for every model round."""
from types import SimpleNamespace
import re

from services.credential_spans import credential_spans
from services.yaml_secrets import credential_literals

from src.core.assistant_providers import _choices, _override, opted_in_provider, qualification_id, rejection_reason


def settings(*, include_model=False):
    from api.config import _read_merged_config_dict
    try:
        config = _read_merged_config_dict()
        choices = _choices(SimpleNamespace(providers=config.get("providers", {}),
                                           operator_assistant=config.get("operator_assistant")))
        providers = [c.provider for c in choices]
        selected = opted_in_provider(config.get("operator_assistant"))
        configured = config.get("operator_assistant") or {}
        chosen = configured.get("provider") if isinstance(configured, dict) else None
        result = {"enabled": bool(selected and selected in providers),
                  "provider": chosen if chosen in providers else None, "providers": providers}
        if include_model:
            # Enabled text entries the assistant cannot use, for greyed cards in the Admin UI.
            result["ineligible"] = [
                {"provider": key, "reason": rejection_reason(entry)}
                for key, entry in (config.get("providers") or {}).items()
                if isinstance(key, str) and key.endswith("_llm") and isinstance(entry, dict)
                and entry.get("enabled") is not False and key not in providers]
            # The gate also requires "enabled"; status reports the saved provider's model either way.
            choice = next((c for c in choices if c.provider == chosen), None)
            model = choice.model if choice else None
            result["model_override"] = bool(choice and _override(SimpleNamespace(operator_assistant=configured))[1] == model)
            if model and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,255}", model):
                names = (chosen, model)
                literals = credential_literals(config)
                if all(not credential_spans(name, template=True) and
                       not any((secret in name if len(secret) >= 4 else secret == name) for secret in literals)
                       for name in names):
                    result["model"] = model
                    result["qualification"] = qualification_id(choice.kind, choice.endpoint, choice.provider, choice.model)
        return result
    except (OSError, TypeError, ValueError, AttributeError):
        return {"enabled": False, "provider": None, "providers": []}
