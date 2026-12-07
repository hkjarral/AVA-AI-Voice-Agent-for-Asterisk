"""Subprocess fixture for a hard process kill at a PBX transaction boundary."""

import asyncio
import json
import os
from pathlib import Path
import signal
import sys

from conftest import SyntheticRuntime
from services import pbx_setup as setup
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


class FilesRuntime(SyntheticRuntime):
    def __init__(self, root):
        super().__init__()
        self.root = root
        if (root / "dialplan").exists():
            self.raw = {key: (root / key).read_bytes() for key in self.raw}
            self.loaded = self.raw.copy()
            self.env = (root / ".env").read_bytes()
            self.revisions = json.loads((root / "receipts.json").read_text())
        else:
            self.flush()

    def flush(self):
        for name, raw in self.raw.items():
            (self.root / name).write_bytes(raw)
        (self.root / ".env").write_bytes(self.env)
        (self.root / "receipts.json").write_text(json.dumps(self.revisions))

    async def helper(self, d, req, *, write=False):
        result = await super().helper(d, req, write=write)
        if write:
            self.flush()
        return result

    async def persist_env(self, before, after, actor):
        await super().persist_env(before, after, actor)
        self.flush()

    async def history(self, key, actor, entries, *, undo=False, recovered=False):
        num = next((i for i, row in enumerate(self.revisions, 1) if row[0] == key), None)
        if not num:
            num = await super().history(key, actor, entries, undo=undo, recovered=recovered)
            self.flush()
        return num


async def child(root, point, notify):
    runtime = FilesRuntime(root)
    candidate = await setup.preview(ADMIN, runtime=runtime)
    original = setup._step

    def stop(row, name, status):
        original(row, name, status)
        if name == point and status == "pass":
            os.write(notify, candidate.plan_id.encode())
            os.kill(os.getpid(), signal.SIGSTOP)

    setup._step = stop
    await setup.apply(candidate.plan_id, ADMIN, consent=True, runtime=runtime)
    raise RuntimeError("Fixture failed to reach requested termination point.")


if __name__ == "__main__":
    asyncio.run(child(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])))
