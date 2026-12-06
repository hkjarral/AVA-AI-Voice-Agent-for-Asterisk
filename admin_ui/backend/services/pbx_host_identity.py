"""Internal identity of the privileged local console; compared by object identity."""
from enum import Enum


class _LocalConsole(Enum):
    CONSOLE = "local console"

    @property
    def id(self):
        return "host:local-console"

    @property
    def kind(self):
        return "host"


HOST_CLI = _LocalConsole.CONSOLE
