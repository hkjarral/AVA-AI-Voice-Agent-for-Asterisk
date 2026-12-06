"""Read-only checks shared by the knowledge inspector and operator diagnostics."""
from src.config.provider_instances import provider_kind
from src.knowledge.grants import agent_folders, needs_hosted_prompt


def provider_blocks():
    from api.config import _read_merged_config_dict
    return _read_merged_config_dict().get("providers") or {}


def hosted_prompt_missing(agent, providers):
    key = agent.get("provider") or ""
    return needs_hosted_prompt(provider_kind(key, providers.get(key)), agent.get("prompt"))


def hosted_knowledge_counts():
    from services.agent_writes import _agent_reader
    providers = provider_blocks()
    assigned = missing = granted = 0
    with _agent_reader() as db:
        if db is None:
            return {}
        for row in db.execute("SELECT provider,prompt,tool_configs_json FROM agents WHERE is_active=1"):
            key = row["provider"] or ""
            try:
                if not agent_folders(row["tool_configs_json"]):
                    continue
            except ValueError:
                continue
            granted += 1
            if provider_kind(key, providers.get(key)) != "elevenlabs_agent":
                continue
            assigned += 1
            missing += needs_hosted_prompt("elevenlabs_agent", row["prompt"])
    return {"assigned": assigned, "missing": missing, "granted": granted}
