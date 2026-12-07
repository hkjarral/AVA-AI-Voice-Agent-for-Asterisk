import base64
import hashlib
import re

import pytest

from pbx_helper.blocks import apply_block, find_block, remove_block
from services.pbx_detect import Detection, Target


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class SyntheticRuntime:
    async def writer_barrier(self, *, kill_run=None):
        pass  # This in-process helper double cannot outlive its caller.

    def __init__(self):
        self.raw = {"dialplan": b"; operator\n", "ari": b"; other user private\n"}
        self.original = self.raw.copy()
        self.original_env = self.env = b"OTHER=fixture\n"
        self.loaded = {"dialplan": self.raw["dialplan"], "ari": self.raw["ari"]}
        self.actions = []
        self.revisions = []
        self.probes = []
        self.idle = True
        self.fail = None

    async def detect(self):
        targets = []
        for k, raw in self.raw.items():
            basename = {"dialplan": "extensions_custom.conf", "ari": "ari_additional_custom.conf"}[k]
            state = find_block(raw)
            targets.append(
                Target(
                    target=k,
                    path=basename,
                    include_chain=[{"ari": "ari.conf", "dialplan": "extensions.conf"}[k], basename],
                    block_state=state.kind,
                    body_sha256=state.body_sha256,
                    sha256=digest(raw),
                    expected_writable=True,
                    uid=999,
                    gid=996,
                    mode=0o664,
                )
            )
        users = self.users()
        connected = b"ASTERISK_ARI_PASSWORD=" in self.env and bool(users)
        return Detection(
            mode="automatic",
            reason="ready",
            config_dir="/fixture/etc/asterisk",
            socket="/fixture/asterisk.ctl",
            socket_uid=999,
            socket_gid=996,
            flavour="freepbx",
            version="20.20.1",
            ava_user_in_use="ava" in users,
            targets=targets,
            connection_status="connected" if connected else "absent",
        )

    def users(self):
        return re.findall(r"^\[([^]]+)\]", find_block(self.loaded["ari"]).body.decode(), re.M)

    def lines(self, name):
        raw = find_block(self.loaded["dialplan"]).body.decode()
        match = re.search(r"(?m)^\[" + re.escape(name) + r"\]\n((?:(?!^\[)[\s\S])*)", raw)
        if not match:
            return None
        calls = re.findall(r"(?m)^\s*(?:exten => s,1,|same => n,)([^\n]+)", match[1])
        return [
            ("'s' => " if i == 1 else "") + str(i) + ". " + app + "   [extensions_custom.conf]"
            for i, app in enumerate(calls, 1)
        ]

    async def agents(self):
        return [{"slug": "desk", "is_active": 1}]

    async def app(self):
        return "ava-fixture"

    async def env_path(self):
        return "/fixture/project/.env"

    async def read_env(self):
        return self.env

    async def engine_idle(self):
        return self.idle

    async def persist_env(self, before, after, actor):
        assert self.env == before
        self.actions.append("env")
        self.env = after

    async def recreate(self):
        self.actions.append("recreate")
        return True

    async def engine_matches_env(self):
        return True

    async def probe(self, user, password):
        self.probes.append((user, password))
        return f"password={password}\n".encode() in find_block(self.loaded["ari"]).body

    async def history(self, run_id, actor, entries, *, undo=False, recovered=False):
        self.revisions.append((run_id, entries, "recovery" if recovered else undo))
        return len(self.revisions)

    async def helper(self, detection, req, *, write=False):
        if req["op"] == "cleanup_stage":
            return {"clean": True}
        op = req["op"]
        if op == "detect":
            return {"channels": 0, "ari_users": self.users(), "config_dir": detection.config_dir}
        if op == "check_access":
            return {"targets": [{"target": k, "writable": True} for k in self.raw]}
        if op == "apps":
            return {"apps": ["ava-fixture"]}
        kind = req.get("target") or ("ari" if op == "write_ari_user" else "dialplan")
        if op == "read_target":
            raw = self.raw[kind]
            return {
                "bytes_b64": base64.b64encode(raw).decode(),
                "sha256": digest(raw),
                "uid": 999,
                "gid": 996,
                "mode": 0o664,
            }
        if op == "read_state":
            present = req["username"] in self.users()
            return {
                "contexts": {n: self.lines(n) for n in req["contexts"]},
                "user_listed": present,
                "read_only": False if present else None,
            }
        assert write
        self.actions.append(op + ":" + kind)
        if op.startswith("write_"):
            assert digest(self.raw[kind]) == req["expected_sha256"]
            self.raw[kind] = apply_block(self.raw[kind], req["body"].encode())
            result = {"written_sha256": digest(self.raw[kind])}
        else:
            assert op == "restore"
            full = "bytes_b64" in req and digest(self.raw[kind]) in (
                req["written_sha256"],
                req["preimage_sha256"],
            )
            self.raw[kind] = base64.b64decode(req["bytes_b64"]) if full else remove_block(self.raw[kind])
            result = {"mode": "pre_image" if full else "surgical"}
        self.loaded[kind] = self.raw[kind]
        if kind == "dialplan":
            result.update(contexts={n: self.lines(n) for n in req["contexts"]})
        else:
            present = req["username"] in self.users()
            result.update(user_listed=present, read_only=False if present else None)
        return result


@pytest.fixture
def setup_runtime(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    return SyntheticRuntime()
