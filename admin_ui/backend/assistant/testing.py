"""Explicit test fixtures; importing this module never registers a production tool."""
from contextlib import contextmanager
from pydantic import BaseModel

from assistant import registry


class FakePrincipal:
    def __init__(self, *capabilities: str):
        self.capabilities = frozenset(capabilities)

    def has(self, capability: str) -> bool:
        return capability in self.capabilities


class _Echo(BaseModel):
    text: str


@contextmanager
def fake_tool(name: str = 'fake_echo', capability: str = 'calls.read'):
    @registry.tool(name, capability=capability, args=_Echo, returns=_Echo, summary='Echo synthetic test text')
    async def echo(principal, args):
        return args

    try:
        yield echo
    finally:
        del registry.REGISTRY[name]
