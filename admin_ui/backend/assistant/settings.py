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
            result["ineligible"] = _ineligible(config.get("providers") or {}, providers)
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
                    if choice.operator_profile is not None:
                        result["operator_profile"] = choice.operator_profile
        return result
    except (OSError, TypeError, ValueError, AttributeError):
        return {"enabled": False, "provider": None, "providers": []}


def key_reference(entry):
    """The entry's key reference fields (never a literal key), or None."""
    fields = {field: entry[field] for field in ("api_key_env", "api_key_file")
              if isinstance(entry.get(field), str) and entry[field].strip()}
    if isinstance(entry.get("api_key"), str) and entry["api_key"].strip().startswith("${"):
        fields["api_key"] = entry["api_key"]
    return fields or None


def _ineligible(configured, eligible):
    """Text entries the assistant cannot use; disabled ones only when their key is actually set."""
    from api.config import _modular_validation_key
    rows = []
    for key, entry in configured.items():
        if not (isinstance(key, str) and key.endswith("_llm") and isinstance(entry, dict)) or key in eligible:
            continue
        if entry.get("enabled") is False and not _modular_validation_key(key, entry):
            continue
        row = {"provider": key, "reason": rejection_reason(entry)}
        if row["reason"] == "google" and key_reference(entry):
            row.update(reuse_as="gemini", reuse_from=key)
        rows.append(row)
    return rows
