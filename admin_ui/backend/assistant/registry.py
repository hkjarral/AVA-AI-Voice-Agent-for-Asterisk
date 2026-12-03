"""Typed registrations for the server-owned diagnostic and draft-only tools."""
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib import import_module
from inspect import iscoroutinefunction
from typing import Protocol

from pydantic import BaseModel

from src.core.phone_tools import PHONE_TOOLS, phone_tool_schemas


class Principal(Protocol):
    def has(self, capability: str) -> bool: ...


def direct_admin(principal: Principal) -> bool:
    """Only a directly authenticated administrator can read operator prose."""
    return getattr(principal, "kind", None) == "user" and getattr(principal, "is_admin", False)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    capability: str
    args: type[BaseModel]
    returns: type[BaseModel]
    summary: str
    handler: Callable[[Principal, BaseModel], Awaitable[dict | BaseModel]]


REGISTRY: dict[str, ToolSpec] = {}
_BUILTINS = (
    "assistant.tools.calls", "assistant.tools.system", "assistant.tools.agents",
    "assistant.tools.changes", "assistant.tools.propose", "assistant.tools.knowledge",
    "assistant.tools.pbx", "assistant.tools.pbx_catalog", "assistant.tools.frogman_reads",
    "assistant.tools.catalog", "assistant.tools.primitives", "assistant.tools.identity",
)
# Agent-only schemas. Core gates the current lane on assistant_tools_version 3;
# legacy Ask omits these unless a caller has checked the engine's capabilities.
AGENT_TOOLS = frozenset({"discover", "ava_read", "query_calls", "search_logs", "query_metrics", "self_description"})


PROPOSE_TOOLS = frozenset({"propose_agent_create", "propose_agent_update", "propose_setting_change"})


def permits_tool(principal, spec):
    if getattr(principal, "kind", None) == "phone":
        return spec.name in PHONE_TOOLS
    if spec.name == 'self_description':
        # Describing current grants reveals no operational data and cannot
        # require one of those grants. Keep service/phone identities excluded.
        from services.chat_authority import ChatPrincipal
        person=getattr(principal,'on_behalf_of',None)
        return ((getattr(principal,'kind',None)=='user' and person is None)
                or (isinstance(principal,ChatPrincipal) and principal.kind=='service'
                    and principal.id=='gateway' and person is not None and person.kind=='user')
                or (isinstance(principal,ChatPrincipal) and principal.kind=='group_guest' and principal.group_id is not None))
    if getattr(principal, "audience", None) == "counts":
        from services.chat_authority import COUNT_TOOLS
        return spec.name in COUNT_TOOLS and principal.has(spec.capability)
    if getattr(principal, "audience", None) == "call_content" and spec.name == "get_call_logs":
        return False
    from services import frogman_reads
    if spec.name in frogman_reads.ASSISTANT_NAMES:
        return frogman_reads.can_offer(principal, spec.name)
    if spec.name == "pbx_curated_read":
        from services.chat_authority import ChatPrincipal
        human = getattr(principal, "kind", None) == "user"
        linked = (
            isinstance(principal, ChatPrincipal)
            and principal.audience == "direct"
            and principal.kind == "service"
            and principal.id == "gateway"
            and principal.on_behalf_of is not None
            and principal.on_behalf_of.kind == "user"
        )
        return (human or linked) and principal.has(spec.capability)
    if spec.name == "find_contact":
        from services.contact_candidates import for_principal
        return for_principal(principal) is not None and principal.has(spec.capability)
    if spec.name in PROPOSE_TOOLS and not direct_admin(principal):
        from services.chat_approval import eligible
        if not eligible(principal):
            return False
    return principal.has(spec.capability)


def load_tools() -> None:
    for module in _BUILTINS:
        import_module(module)


def tool(name: str, *, capability: str, args: type[BaseModel], returns: type[BaseModel], summary: str):
    def register(handler):
        if name in REGISTRY:
            raise ValueError(f'Duplicate assistant tool: {name}')
        if not iscoroutinefunction(handler) or not issubclass(args, BaseModel) or not issubclass(returns, BaseModel):
            raise TypeError('Tools require an async handler and Pydantic argument and result models')
        REGISTRY[name] = ToolSpec(name, capability, args, returns, summary, handler)
        return handler
    return register


def tool_schemas(principal: Principal, *, frogman_available=None, agent_tools=False) -> list[dict]:
    load_tools()
    if getattr(principal, "kind", None) == "phone":
        return phone_tool_schemas()
    from services import frogman_reads
    if frogman_available is None:
        frogman_available = frogman_reads.available_names(principal)
    schemas = []
    for name, spec in sorted(REGISTRY.items()):
        if name in AGENT_TOOLS and not agent_tools:
            continue
        permitted = (
            name in frogman_available
            if name in frogman_reads.ASSISTANT_NAMES
            else permits_tool(principal, spec)
        )
        if permitted:
            params = spec.args.model_json_schema()
            if name == "get_call" and not principal.has("calls.content"):
                for field in ("turns_from", "turns_limit"):
                    params["properties"].pop(field, None)
            params['additionalProperties'] = False
            schemas.append({'type': 'function', 'function': {'name': name, 'description': spec.summary,
                                                              'parameters': params}})
    return schemas
