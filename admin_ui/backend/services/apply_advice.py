"""The fixed operations that can be recommended in the configuration journal."""

_OPERATIONS = {
    ("ai_engine", "hot_reload"): "/api/system/containers/ai_engine/reload",
    ("ai_engine", "restart"): "/api/system/containers/ai_engine/restart",
    ("ai_engine", "recreate"): "/api/system/containers/ai_engine/restart",
    ("local_ai_server", "recreate"): "/api/system/containers/local_ai_server/restart",
    ("admin_ui", "restart"): "/api/system/containers/admin_ui/restart",
}


def _step(service, method):
    return {"service": service, "method": method, "endpoint": _OPERATIONS[service, method]}


def public_steps(plan):
    """Rebuild known operations, including when reading older journal metadata."""
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list):
        return []
    result = []
    for item in plan["steps"]:
        if not isinstance(item, dict):
            continue
        service, method = item.get("service"), item.get("method")
        if isinstance(service, str) and isinstance(method, str) and (service, method) in _OPERATIONS:
            step = _step(service, method)
            if step not in result:
                result.append(step)
    return result


def env_steps(changed_keys, credential_names):
    from api import config

    impacted = []
    if any(config._ai_engine_env_key(key) or key in credential_names for key in changed_keys):
        impacted.append(("ai_engine", "recreate"))
    if any(config._local_ai_env_key(key) for key in changed_keys):
        impacted.append(("local_ai_server", "recreate"))
    if any(config._admin_ui_env_key(key) for key in changed_keys):
        impacted.append(("admin_ui", "restart"))
    running = config._running_container_names() if impacted else set()
    return [_step(service, method) for service, method in impacted if service in running]
