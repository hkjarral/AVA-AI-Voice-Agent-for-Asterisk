"""C3 transaction against actual Asterisk files, reloads and ARI authentication."""

import asyncio
from pathlib import Path

import pytest

from runner import fixture, fixture_coordinates

# The optional Linux integration suite also uses Admin and Docker dependencies.
fixture_coordinates()

from services.pbx_setup_runtime import Runtime

# Fixed loopback-only HTTP clients inside the PBX namespace. Credentials are
# read from the test driver's private stdin, never from a Docker argument.
_LOGIN = """
import base64,json,sys,urllib.request,urllib.error
user,pwd=json.load(sys.stdin)
request=urllib.request.Request('http://127.0.0.1:8088/ari/asterisk/info')
request.add_header('Authorization','Basic '+base64.b64encode((user+':'+pwd).encode()).decode())
try:
    with urllib.request.urlopen(request,timeout=2) as result: print(result.status)
except urllib.error.HTTPError as err: print(err.code)
"""
_SUBSCRIBE = """
import base64,json,sys,websocket
user,pwd=json.loads(sys.stdin.readline())
basic=base64.b64encode((user+':'+pwd).encode()).decode()
ws=websocket.create_connection('ws://127.0.0.1:8088/ari/events?app=ava-fixture',header=['Authorization: Basic '+basic],timeout=2)
try: sys.stdin.read()
finally: ws.close()
"""


class FixtureRuntime(Runtime):
    """Run the production adapter with its host-facing services bound to this isolated fixture."""

    def __init__(self, command, tmp, monkeypatch):
        from api import system
        from services import pbx_engine_probe, pbx_launcher

        monkeypatch.setenv("DOCKER_HOST", command.verified_socket)
        monkeypatch.delenv("DOCKER_TLS_VERIFY", raising=False)
        monkeypatch.delenv("DOCKER_CERT_PATH", raising=False)
        self.command = command
        self.path = tmp / ".env"
        self.path.write_bytes(b"OTHER=fixture\n")
        self.subscriber = None
        self.running = None
        import settings

        monkeypatch.setattr(settings, "ENV_PATH", str(self.path))
        monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp))

        # No host dotenv, Docker socket, health URL or ARI endpoint enters the fixture.
        def settings_for_fixture():
            user, password = self.creds()
            return {
                "host": "127.0.0.1",
                "port": 8088,
                "scheme": "http",
                "username": user,
                "password": password,
                "ssl_verify": True,
            }

        async def launch(request, *, paths, ids, read_only):
            op = request["op"]
            socket_only = op in {"probe_socket", "socket_settings"}
            assert paths.socket == "/run/asterisk/asterisk.ctl"
            assert paths.config == (None if socket_only else "/etc/asterisk")
            assert (ids.uid, ids.gid) == ((65534, 65534) if op == "probe_socket" else (999, 996))
            assert read_only == (
                op not in {"check_access", "write_dialplan", "write_ari_user", "restore", "cleanup_stage"}
            )
            return await asyncio.to_thread(command.helper_reply, request, write=not read_only)

        async def probe(*, host, port, scheme, username, password):
            assert (host, port, scheme) == ("127.0.0.1", 8088, "http")
            code = await asyncio.to_thread(command.python_input, _LOGIN, [username, password])
            return {
                "reachable": True,
                "login": code == "200",
                "detail": "authenticated" if code == "200" else "rejected",
            }

        async def sessions():
            return {"active_calls": 0, "active_sessions": 0}

        def fixture_updater(root, *, env, command, timeout_sec):
            assert root == str(tmp) and env == {"PROJECT_ROOT": str(tmp)} and timeout_sec == 60
            assert command == system._compose_service_command("ai_engine", build=False, recreate=True)
            self.close()
            credentials = self.creds()
            self.running = credentials
            if all(credentials):
                self.subscriber = self.command.python_input(_SUBSCRIBE, credentials, start=True)
            return 0, ""

        monkeypatch.setattr(system, "_ari_env_settings", settings_for_fixture)
        monkeypatch.setattr(pbx_launcher, "run_helper", launch)
        monkeypatch.setattr(pbx_engine_probe, "probe_candidate_ari", probe)
        monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", sessions)
        monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp))
        monkeypatch.setattr(system, "_run_updater_ephemeral", fixture_updater)

    async def agents(self):
        return [{"slug": "desk", "is_active": True}]

    async def app(self):
        return "ava-fixture"

    def creds(self):
        from services.pbx_setup import _env_values, _KEYS

        parsed = _env_values(self.path.read_bytes())
        return [parsed[key] for key in _KEYS]

    def close(self):
        if self.subscriber:
            self.subscriber.stdin.close()
            self.subscriber.wait(timeout=8)
            self.subscriber = None

    async def engine_matches_env(self):
        return self.running == self.creds() and (not self.subscriber or self.subscriber.poll() is None)


@pytest.mark.slow
@pytest.mark.asyncio
async def test_setup_dedup_regeneration_and_byte_identical_undo(tmp_path, monkeypatch):
    from services import pbx_setup as setup
    from services.principal import Principal
    import settings

    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    principal = Principal("user", "test-id", "fixture-admin", frozenset({"config.read"}), True)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    with fixture("yes") as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)
        files = (
            "extensions_custom",
            "ari_additional_custom",
            "ari_general_custom",
            "http_custom",
            "manager_custom",
        )

        def fingerprints():
            return [command("sha256sum", "/etc/asterisk/" + name + ".conf").split()[0] for name in files]

        before = fingerprints()
        try:
            d = await runtime.detect()
            assert d.mode == "automatic" and d.connection_status == "absent"
            candidate = await setup.preview(principal, runtime=runtime)
            result = await setup.apply(candidate.plan_id, principal, consent=True, runtime=runtime)
            assert result.outcome == "applied", result.message
            assert await runtime.probe(*runtime.creds())
            repeat = await setup.preview(principal, runtime=runtime)
            assert (
                await setup.apply(repeat.plan_id, principal, consent=True, runtime=runtime)
            ).outcome == "already_up_to_date"
            # Simulate regeneration of the generated file, retaining its literal include.
            command(
                "sh",
                "-c",
                "cp /etc/asterisk/extensions.conf /etc/asterisk/extensions.next && mv /etc/asterisk/extensions.next /etc/asterisk/extensions.conf",
            )
            command("asterisk", "-rx", "dialplan reload")
            assert "Stasis(ava-fixture)" in command(
                "asterisk", "-rx", "dialplan show from-ai-agent-desk"
            )
            assert "Echo()" in command("asterisk", "-rx", "dialplan show ava-selftest")
            # Release the fixture subscription so the real D1 listener can own this app.
            runtime.close()
            assert command.probe() == {
                "audiosocket": ["pass", "pass"],
                "externalmedia": ["pass", "pass"],
            }
            assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
            result = await setup.undo(principal, runtime=runtime)
            assert result.outcome == "applied", result.message
            assert before == fingerprints() and runtime.path.read_bytes() == b"OTHER=fixture\n"
            assert command.helper(
                {
                    "op": "read_state",
                    "contexts": ["from-ai-agent-desk", "ava-selftest"],
                    "username": "ava",
                    "proof_key": "1" * 64,
                }
            ) == {
                "contexts": {"from-ai-agent-desk": None, "ava-selftest": None},
                "user_listed": False,
                "read_only": None,
            }
            assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
        finally:
            runtime.close()


@pytest.mark.slow
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step", ["idle", "access", "capture", "dialplan", "ari", "login", "env", "engine", "apps", "history"]
)
@pytest.mark.parametrize("failure", ["operation", "proof"])
async def test_transaction_failure_matrix_on_real_asterisk(tmp_path, monkeypatch, step, failure):
    """Inject one controlled failure; independently read all files and Asterisk's loaded state."""
    import settings
    from services import pbx_setup as setup
    from services.principal import Principal

    principal = Principal("user", "test-id", "fixture-admin", frozenset({"config.read"}), True)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setattr(settings, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(setup, "_APP_TIMEOUT", 0.35)
    monkeypatch.setattr(setup, "_APP_POLL", 0.01)
    with fixture("yes") as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)

        def fingerprints():
            names = [
                "extensions_custom",
                "ari_additional_custom",
                "ari_general_custom",
                "http_custom",
                "manager_custom",
            ]
            return command("sha256sum", *["/etc/asterisk/" + n + ".conf" for n in names])

        hashes = fingerprints()
        candidate = await setup.preview(principal, runtime=runtime)
        triggered = False

        def fault(negative):
            nonlocal triggered
            triggered = True
            if failure == "operation":
                raise OSError("Fixture failure.")
            return negative

        helper = runtime.helper

        async def inject(d, req, *, write=False):
            op = req["op"]
            if step == "apps" and op == "apps":
                return fault({"apps": []})
            result = await helper(d, req, write=write)
            if not triggered:
                if step == "access" and op == "check_access":
                    return fault({"targets": []})
                if step == "capture" and op == "read_target":
                    return fault({**result, "sha256": "a" * 64})
                if (
                    step in ("dialplan", "ari")
                    and op == {"dialplan": "write_dialplan", "ari": "write_ari_user"}[step]
                ):
                    return fault({**result, "written_sha256": "a" * 64})
            return result

        runtime.helper = inject
        for name, label in (
            ("engine_idle", "idle"),
            ("probe", "login"),
            ("recreate", "engine"),
            ("history", "history"),
        ):
            if step == label:
                original = getattr(runtime, name)

                async def once(*args, **kwargs):
                    if not triggered:
                        return fault(False)
                    return await original(*args, **kwargs)

                setattr(runtime, name, once)
        if step == "env":
            persist = runtime.persist_env

            async def env(before, after, actor):
                if not triggered:
                    if failure == "operation":
                        await persist(before, after, actor)
                    return fault(None)
                return await persist(before, after, actor)

            runtime.persist_env = env
        try:
            result = await setup.apply(candidate.plan_id, principal, consent=True, runtime=runtime)
            wanted = "refused" if step in {"idle", "access", "capture"} else "rolled_back"
            assert triggered and result.outcome == wanted, result.message
            assert fingerprints() == hashes and runtime.path.read_bytes() == b"OTHER=fixture\n"
            assert helper is not None
            observed = await helper(
                await runtime.detect(),
                {
                    "op": "read_state",
                    "username": "ava",
                    "contexts": ["from-ai-agent-desk", "ava-selftest"],
                    "proof_key": "1" * 64,
                },
            )
            assert observed == {
                "user_listed": False,
                "read_only": None,
                "contexts": {"from-ai-agent-desk": None, "ava-selftest": None},
            }
            assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
        finally:
            runtime.close()


@pytest.mark.slow
@pytest.mark.asyncio
async def test_no_includes_is_guided_and_read_only_until_manual_include(tmp_path, monkeypatch):
    with fixture("no") as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)
        d = await runtime.detect()
        assert d.mode == "guided_same_host"
        base = command(
            "sha256sum", "/etc/asterisk/extensions.conf", "/etc/asterisk/extensions_custom.conf"
        )
        req = {
            "op": "read_state",
            "contexts": ["fixture_manual"],
            "username": "ava",
            "proof_key": "1" * 64,
        }
        assert (await runtime.helper(d, req))["contexts"]["fixture_manual"] is None
        assert base == command(
            "sha256sum", "/etc/asterisk/extensions.conf", "/etc/asterisk/extensions_custom.conf"
        )
        command(
            "sh",
            "-c",
            'printf "\\n[fixture_manual]\\nexten => s,1,Hangup()\\n" >> /etc/asterisk/extensions_custom.conf',
        )
        command("asterisk", "-rx", "dialplan reload")
        assert (await runtime.helper(d, req))["contexts"]["fixture_manual"] is None
        command(
            "sh", "-c", 'printf "\\n#include extensions_custom.conf\\n" >> /etc/asterisk/extensions.conf'
        )
        command("asterisk", "-rx", "dialplan reload")
        assert (await runtime.helper(d, req))["contexts"]["fixture_manual"]


@pytest.mark.slow
@pytest.mark.asyncio
async def test_optional_extension_loaded_collisions_ownership_and_removal(tmp_path, monkeypatch):
    from services import pbx_setup as setup
    from services.principal import Principal

    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(private))
    principal = Principal('user', 'fixture-admin', 'fixture-admin', frozenset({'config.read'}), True)
    seed = ('\n[from-internal]\ninclude => from-internal-custom\ninclude => fixture-generated\n'
            '[from-internal-custom]\nexten => 700,1,NoOp(Operator)\n'
            '[fixture-generated]\nexten => 811,1,NoOp(Extension)\n'
            'exten => 812,1,NoOp(Ring group)\nexten => 813/100,1,NoOp(CID)\n'
            'exten => _82X,1,NoOp(Pattern)\n')
    with fixture('yes') as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)
        try:
            command('sh','-c','printf "%s" "$1" >> /etc/asterisk/extensions_custom.conf','fixture',seed)
            command('asterisk','-rx','dialplan reload')
            original = command('sha256sum','/etc/asterisk/extensions_custom.conf')
            async def preview(number):
                return await setup.preview(principal, runtime=runtime, test_extension={'number': number, 'agent': 'desk'})
            for number in ('700','811','812','813','825'):
                with pytest.raises(setup.Refused, match='extension_occupied'):
                    await preview(number)
            plan = await preview('091')
            run = await setup.apply(plan.plan_id, principal, consent=True, runtime=runtime)
            assert run.outcome == 'applied', run.model_dump()
            assert 'Goto(from-ai-agent-desk,s,1)' in command('asterisk','-rx','dialplan show 091@from-internal')
            assert await setup.installed_extensions(await runtime.detect(), runtime) == [{'number':'091','agent':'desk'}]
            repeat = await setup.preview(principal, runtime=runtime)
            assert (await setup.apply(repeat.plan_id, principal, consent=True, runtime=runtime)).outcome == 'already_up_to_date'
            remove = await setup.preview(principal, runtime=runtime, test_extension=None)
            assert (await setup.apply(remove.plan_id, principal, consent=True, runtime=runtime)).outcome == 'applied'
            assert 'no existence of 091@from-internal extension' in command('asterisk','-rx','dialplan show 091@from-internal')
            assert 'NoOp(Operator)' in command('asterisk','-rx','dialplan show 700@from-internal')
            again = await preview('099')
            assert (await setup.apply(again.plan_id, principal, consent=True, runtime=runtime)).outcome == 'applied'
            assert (await setup.undo(principal, runtime=runtime)).outcome == 'applied'
            assert command('sha256sum','/etc/asterisk/extensions_custom.conf') == original
            assert '0 active channels' in command('asterisk','-rx','core show channels count')
        finally:
            runtime.close()


@pytest.mark.slow
@pytest.mark.asyncio
async def test_internal_phone_and_agent_extensions_remain_independent(tmp_path, monkeypatch):
    from services import pbx_setup as setup
    from services.principal import Principal

    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    principal = Principal("user", "fixture-admin", "fixture-admin", frozenset({"config.read"}), True)
    ordinary = {"number": "093", "agent": "desk"}
    phone = {"number": "094", "agent": "ava-system-phone"}
    seed = "\n[from-internal]\ninclude => from-internal-custom\n[from-internal-custom]\nexten => 900,1,NoOp(Existing)\n"
    with fixture("yes") as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)
        async def change(selection, slot):
            plan = await setup.preview(principal, runtime=runtime, test_extension=selection, extension_target=slot)
            run = await setup.apply(plan.plan_id, principal, consent=True, runtime=runtime)
            assert run.outcome == "applied", run.model_dump()
            return await setup.installed_extensions(await runtime.detect(), runtime)

        try:
            command("sh", "-c", 'printf "%s" "$1" >> /etc/asterisk/extensions_custom.conf', "fixture", seed)
            command("asterisk", "-rx", "dialplan reload")
            original = command("sha256sum", "/etc/asterisk/extensions_custom.conf")
            assert await change(ordinary, "desk") == [ordinary]
            assert await change(phone, "system:call_ava") == [ordinary, phone]
            ctx = command("asterisk", "-rx", "dialplan show ava-system-phone")
            assert "Stasis(ava-fixture,ava-system-phone)" in ctx and "Set(AI_AGENT=" not in ctx
            assert "Goto(ava-system-phone,s,1)" in command("asterisk", "-rx", "dialplan show 094@from-internal")
            assert await change(None, "desk") == [phone]
            assert await change(None, "system:call_ava") == []
            assert "no existence" in command("asterisk", "-rx", "dialplan show ava-system-phone")
            assert (await setup.undo(principal, runtime=runtime)).outcome == "applied"
            assert command("sha256sum", "/etc/asterisk/extensions_custom.conf") == original
            assert "0 active channels" in command("asterisk", "-rx", "core show channels count")
        finally:
            runtime.close()


@pytest.mark.slow
@pytest.mark.asyncio
@pytest.mark.parametrize("includes", ["yes", "no"])
async def test_freepbx_vendor_template_is_proved_by_loaded_state(tmp_path, monkeypatch, includes):
    from services import pbx_setup as setup
    from services.principal import Principal
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    actor = Principal("user", "fixture", "fixture", frozenset({"config.read"}), True)
    with fixture(includes) as command:
        runtime = FixtureRuntime(command, tmp_path, monkeypatch)
        try:
            for module, name in (("core", "extensions.conf"), ("arimanager", "ari.conf")):
                # Only Asterisk sees its vendor templates. The helper sees two dangling symlinks.
                original = "/etc/asterisk/" + name
                template = f"/var/www/html/admin/modules/{module}/etc/{name}"
                command("mv", original, template)
                command("ln", "-s", template, original)
            files = ["/etc/asterisk/" + name + "_custom.conf" for name in
                     ("extensions", "ari_additional", "ari_general", "http", "manager")]
            before = command("sha256sum", *files)
            candidate = await setup.preview(actor, runtime=runtime)
            assert all(any("FreePBX manages" in warning for warning in t.warnings) for t in candidate.plan.targets)
            result = await setup.apply(candidate.plan_id, actor, consent=True, runtime=runtime)
            if includes == "yes":
                assert result.outcome == "applied", result.message
                assert (await setup.undo(actor, runtime=runtime)).outcome == "applied"
            else:
                assert result.outcome == "rolled_back", result.message
                assert "dialplan" in result.message.lower()
            assert command("sha256sum", *files) == before
        finally:
            runtime.close()
