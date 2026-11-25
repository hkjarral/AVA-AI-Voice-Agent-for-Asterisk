"""Production adapters for the Asterisk setup transaction."""
import asyncio
import hmac
import io
import re

import docker
from dotenv import dotenv_values
import settings

from services import env_writes, pbx_detect, pbx_engine_probe, pbx_history, pbx_launcher
from services.agent_writes import _agent_reader
from services.dialplan import stasis_app


class HelperFailed(RuntimeError):
    def __init__(self, written_sha256=None, *, before_write=False):
        super().__init__("Asterisk helper could not verify the operation.")
        self.written_sha256 = written_sha256
        self.before_write = before_write


def _agents():
    with _agent_reader() as db:
        return [dict(row) for row in db.execute("SELECT slug, is_active FROM agents ORDER BY slug")] if db else []


def _engine_stopped():
    """Only Docker's positive observation of a stopped process can replace engine stats."""
    try:
        client = docker.from_env(timeout=3)
        try:
            state = client.containers.get("ai_engine").attrs["State"]
            return (state.get("Status") in ("created", "exited")
                    and state.get("Running") is False and state.get("Restarting") is False
                    and state.get("Paused") is False and type(state.get("Pid")) is int
                    and state["Pid"] == 0)
        finally:
            client.close()
    except (docker.errors.DockerException, OSError, KeyError, TypeError, AttributeError):
        return False


def _running_bindings_match():
    raw = env_writes.read_setup_env()
    expected = dotenv_values(stream=io.StringIO((raw or b"").decode()), interpolate=False)
    client = docker.from_env(timeout=5)
    try:
        attrs = client.containers.get("ai_engine").attrs
        if attrs["State"]["Running"] is not True:
            return False
        environ = attrs["Config"]["Env"]
        if not isinstance(environ, list):
            return False
        actual = {}
        for binding in environ:
            key, sep, value = binding.partition("=")
            if not sep or key in actual:
                return False
            actual[key] = value
        def settings_for(values):
            return (values.get("ASTERISK_ARI_USERNAME") or values.get("ARI_USERNAME") or "",
                    values.get("ASTERISK_ARI_PASSWORD") or values.get("ARI_PASSWORD") or "",
                    values.get("ASTERISK_HOST", "127.0.0.1"),
                    values.get("ASTERISK_ARI_SCHEME", "http"),
                    values.get("ASTERISK_ARI_PORT", "8088"),
                    values.get("ASTERISK_ARI_SSL_VERIFY", "true").lower() not in {"false", "0", "no"})
        bindings = zip(settings_for(expected), settings_for(actual))
        return all(hmac.compare_digest(str(a).encode(), str(b).encode()) for a, b in bindings)
    finally:
        client.close()


class Runtime:
    async def writer_barrier(self, *, kill_run=None):
        await pbx_launcher.writer_barrier(kill_run=kill_run)

    async def detect(self):
        return await pbx_detect.detect()

    async def agents(self):
        return await asyncio.to_thread(_agents)

    async def app(self):
        from api.config import _read_merged_config_dict
        return stasis_app(await asyncio.to_thread(_read_merged_config_dict))

    async def env_path(self):
        return str(settings.ENV_PATH)

    async def read_env(self):
        return await asyncio.to_thread(env_writes.read_setup_env)

    async def persist_env(self, before, after, actor):
        await asyncio.to_thread(env_writes.replace_setup_env, before, after, actor)

    async def engine_idle(self):
        from api.system import _fetch_ai_engine_sessions_stats
        try:
            stats = await _fetch_ai_engine_sessions_stats()
        except Exception:
            stats = None
        if stats is None:
            return await asyncio.to_thread(_engine_stopped)
        if not isinstance(stats, dict):
            return False
        counts = [stats[key] for key in ("active_calls", "active_sessions") if key in stats]
        return bool(counts) and all(type(n) is int and n == 0 for n in counts)

    async def helper(self, detection, request, *, write=False):
        try:
            reply = await pbx_launcher.run_helper(
                request, paths=pbx_launcher.HostPaths(detection.config_dir, detection.socket),
                ids=pbx_launcher.HostIds(detection.socket_uid, detection.socket_gid), read_only=not write)
        except Exception:
            raise HelperFailed() from None
        if isinstance(reply, dict):
            if reply.get("ok") is True and isinstance(reply.get("result"), dict):
                return reply["result"]
            digest = reply.get("written_sha256")
            if write and isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest):
                raise HelperFailed(digest)
            if (write and request.get("op") in ("write_dialplan", "write_ari_user")
                    and reply.get("ok") is False and "written_sha256" not in reply
                    and reply.get("error") in ("stale", "calls_in_progress", "existing_resource")):
                raise HelperFailed(before_write=True)
        raise HelperFailed()

    async def probe(self, username, password):
        from api.system import _ari_env_settings
        target = await asyncio.to_thread(_ari_env_settings)
        reply = await pbx_engine_probe.probe_candidate_ari(
            username=username, password=password, **{key:target[key] for key in ("host","port","scheme")})
        return reply.get("reachable") is True and reply.get("login") is True

    async def recreate(self):
        from api import system
        if not await self.engine_idle():
            return False
        try:
            binding = await asyncio.to_thread(system._compose_operation_binding, "ai_engine")
            root = binding["host_root"]
            if not root:
                return False
            code, _ = await asyncio.to_thread(
                system._run_updater_ephemeral, root, env={"PROJECT_ROOT":root},
                command=system._compose_service_command("ai_engine", build=False, recreate=True, binding=binding),
                timeout_sec=60)
            return code == 0
        except Exception:
            return False

    async def engine_matches_env(self):
        try:
            return await asyncio.to_thread(_running_bindings_match)
        except Exception:
            return False

    async def history(self, run_id, actor, entries, *, undo=False, recovered=False):
        return await asyncio.to_thread(pbx_history.record_pbx_setup, run_id, actor, entries, undo=undo, recovered=recovered)
