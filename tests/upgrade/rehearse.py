"""Offline Docker upgrade rehearsal. See README.md for the operator workflow."""
import argparse
from contextlib import contextmanager
import io
import json
from pathlib import Path
from uuid import UUID
import re
import sqlite3
import subprocess
import tempfile
import tarfile

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "fixtures/resolution"
CASES = ("yaml_only", "inheriting_agents", "explicit_agents", "mixed", "collisions", "compatible_provider")
REGISTRY = "ghcr.io/hkjarral/asterisk-ai-voice-agent-"
OLD_ENGINE = REGISTRY + "ai-engine@sha256:b96503afcd60030667f029132348a07e7fe88c0a00902d9573f6a173574247cf"
OLD_ADMIN = REGISTRY + "admin-ui@sha256:8abc8be470c6e48a6f5aa1c4db80adaf206fed714a7a578ea2a266fb92fdde31"
FIELDS = ("selector", "selector_value", "agent", "provider", "pipeline", "greeting", "prompt_sha256", "outcome")
PROJECT = "/app/project"
DB = PROJECT + "/data/operator/agents.db"
ENV = ("-e", "AGENTS_DB_PATH=" + DB, "-e", "OPENAI_API_KEY=synthetic-e1-offline",
       "-e", "ASTERISK_ARI_PASSWORD=synthetic-e1-offline", "-e", "ASTERISK_ARI_USERNAME=fixture")
CANARY = "e1-journal-canary-9cc3c517fdaa"


def fixture_dir(case):
    if case == "compatible_provider":
        return FIXTURES.parent / "agent_text_upgrade" / case
    return FIXTURES / case


def fixture_rows(case):
    if case not in CASES:
        raise ValueError("Unknown rehearsal fixture")
    source = fixture_dir(case) / "agents.sql"
    if not source.exists():
        return []
    # This database interprets the committed fixture only. The installed agent
    # database is populated exclusively by the v7.7.4 authenticated HTTP API.
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE agents(id,slug,display_name,provider,greeting,prompt,extra_json,"
                   "is_active,is_default,created_at,updated_at)")
        db.executescript(source.read_text())
        return [dict(r) for r in db.execute("SELECT slug,display_name,provider,greeting,prompt,extra_json,"
                                             "is_active,is_default FROM agents ORDER BY rowid")]


def project(rows):
    result = {}
    for row in rows:
        entry = {field:row[field] for field in FIELDS}
        key = (entry["selector"], entry["selector_value"])
        if key in result:
            raise ValueError(f"Duplicate selector {key}")
        result[key] = entry
    return result


def compare(before, after):
    a, b = project(before), project(after)
    changed = [key for key in dict.fromkeys((*a, *b)) if a.get(key) != b.get(key)]
    if list(a) != list(b) and not changed:
        raise ValueError("Selector order differs")
    if changed:
        raise ValueError(f"Route projection differs at {changed}")


def assert_group(fields, changes):
    targets = {"agent:" + slug for slug, states in fields.items() if "materialized" in states.values()}
    actual = {row["target"] for row in changes}
    groups = {row["group_id"] for row in changes}
    if (actual != targets or len(actual) != len(changes) or (changes and (len(groups) != 1 or None in groups))
            or any(row["state"] != "committed" for row in changes)):
        raise ValueError("Expected exactly one committed, grouped revision per materialized Agent")


class Daemon:
    def __init__(self, socket, daemon_id, run_id=None):
        if not socket.startswith("unix:///") or not socket[7:].strip("/"):
            raise ValueError("Select an explicit local Unix Docker socket")
        try:
            self.daemon_id = str(UUID(daemon_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Supply the expected Docker Engine ID of the disposable daemon") from None
        self.socket = socket
        self.run_id = run_id
        self.client_config = tempfile.TemporaryDirectory(prefix="ava-e1-client-")

    def docker(self, *args, data=None):
        result = subprocess.run(["docker", "--config", self.client_config.name, "--host", self.socket, *args],
                                input=data, capture_output=True, timeout=240)
        if result.returncode:
            # Never print container logs, request bodies or credentials. Container
            # exit errors point to the failing operation and retain its traceback.
            error = result.stderr.decode(errors="replace").strip().splitlines()
            raise RuntimeError(f"Docker {args[0]} failed: {error[-1] if error else result.returncode}")
        return result.stdout

    def check(self):
        if self.docker("info", "--format", "{{.ID}} {{.OSType}}").decode().strip() != self.daemon_id + " linux":
            raise ValueError("Connected Docker daemon does not match the dedicated local Linux engine")
        for command in (("ps","-aq"), ("volume","ls","-q")):
            all_ids = set(self.docker(*command).splitlines())
            owned = set(self.docker(*command,"--filter","label=org.ava.rehearsal=e1").splitlines())
            if all_ids - owned:
                raise ValueError("Selected daemon has containers or volumes outside the rehearsal")

    @property
    def labels(self):
        return ["--label","org.ava.rehearsal=e1", "--label","org.ava.rehearsal.run=" + self.run_id]

    def image_info(self, image):
        data = json.loads(self.docker("image", "inspect", image))[0]
        return {"id": data["Id"], "os": data["Os"], "architecture": data["Architecture"],
                "repo_digests": data.get("RepoDigests") or []}

    def volume(self, name, *, existing=False):
        names = self.docker("volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        if (name in names) != existing:
            raise ValueError(f"Unexpected pre-existing or missing fixture volume {name}")
        if not existing:
            self.docker("volume", "create", *self.labels, name)
        label = self.docker("volume", "inspect", "--format", '{{index .Labels "org.ava.rehearsal"}} {{index .Labels "org.ava.rehearsal.run"}}', name)
        if label.decode().strip() != "e1 " + self.run_id:
            raise ValueError("Fixture volume is not owned by the rehearsal")

    def run(self, image, mounts, command, *, data=None, root=False):
        user = ["--user", "0"] if root else []
        return self.docker("run", "--rm", "-i", "--platform", "linux/amd64", *self.labels, "--network", "none", "--pull=never", *user,
                           *ENV, "-e", "PYTHONPATH=/app", *mounts, "--entrypoint", command[0],
                           image, *command[1:], data=data)


def mount(name, dest, readonly=False):
    return ["--mount", f"type=volume,src={name},dst={dest}" + (",readonly" if readonly else "")]


def files_tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for name, content in files.items():
            header = tarfile.TarInfo(name)
            header.size = len(content)
            header.uid = header.gid = 1000
            header.mode = 0o600
            archive.addfile(header, io.BytesIO(content))
    return buf.getvalue()


def unpack(daemon, image, mounts, files):
    daemon.run(image, mounts, ["tar", "-xf", "-", "-C", PROJECT], root=True, data=files_tar(files))


def extract_result(raw):
    lines = [line for line in raw.splitlines() if line.startswith(b"E1_RESULT=")]
    if len(lines) != 1:
        raise ValueError("Container did not produce exactly one observation")
    return json.loads(lines[0].partition(b"=")[2])


@contextmanager
def running_admin(daemon, name, image, mounts):
    created = daemon.docker("run", "-d", "--platform", "linux/amd64", *daemon.labels, "--name", name, "--network", "none", "--restart=no", "--pull=never",
                  *ENV, "-e", "UVICORN_HOST=127.0.0.1", "-e", "PROJECT_ROOT=/app/project", "-e", "PYTHONPATH=/app:/app/project",
                  "-e", "AAVA_ADMIN_STATE_DIR=/var/lib/ava-admin", *mounts, image)
    identifier = created.decode().strip()
    if not re.fullmatch(r"[0-9a-f]{64}", identifier):
        raise ValueError("Docker did not return a container ID")
    try:
        daemon.docker("cp", str(HERE / "admin_probe.py"), identifier + ":/tmp/e1-admin.py")
        yield identifier
    finally:
        # The ID came directly from this invocation, so cleanup cannot stop a
        # different container that later reused this fixture's human-readable name.
        daemon.docker("stop", "--time", "10", identifier)
        daemon.docker("rm", identifier)


def admin_check(daemon, name, **body):
    return extract_result(daemon.docker("exec", "-i", name, "python", "/tmp/e1-admin.py",
                                       data=json.dumps(body).encode()))


def code_volume(daemon, image, name):
    daemon.volume(name)
    daemon.run(image, mount(name, "/e1-code"), ["sh","-ec","cp -a /app/src/. /e1-code/"], root=True)


def write_receipt(path, data):
    with path.open("x") as stream:
        json.dump(data, stream, indent=2)
        stream.write("\n")


def clean(daemon, prefix):
    # Only known names for this exact rehearsal, and only if labelled by this driver.
    allowed = {prefix + "-code-" + suffix for suffix in ("old","candidate")}
    for case in CASES:
        shared = prefix + "-" + case.replace("_","-")
        for suffix in ("","-private","-recovery"):
            allowed.update((shared + suffix, shared + suffix + "-baseline"))
    allowed.update(prefix + "-old-writer" + suffix for suffix in ("","-private","-recovery"))
    existing = set(daemon.docker("volume", "ls", "--format", "{{.Name}}").decode().splitlines())
    for name in sorted(allowed & existing):
        daemon.volume(name, existing=True)
        daemon.docker("volume", "rm", name)


def assert_old_edit(markers, external):
    if markers != {"visitor_desk": {"present":False, "empty":True, "matches":False},
                   "event_desk": {"present":True, "empty":False, "matches":True}}:
        raise ValueError("The old-writer clear or the independent control lost ownership semantics")
    if len(external) != 1 or (external[0]["target"], external[0]["state"]) != ("agent:visitor_desk", "committed"):
        raise ValueError("Expected one durable external revision for the old-writer edit")


def blank_agent_route(fields, routes):
    if fields.get("created_blank") != {"greeting":"inheriting", "prompt":"inheriting"}:
        raise ValueError("Blank create claimed the new agent's greeting or prompt")
    matches = [row for row in routes if row["selector"] == "AI_AGENT" and row["selector_value"] == "created_blank"]
    if len(matches) != 1:
        raise ValueError("Missing explicit selector for the new agent")
    row = matches[0]
    if (row["outcome"] != "resolved" or row["agent"] != "created_blank" or row["provider"] != "desk_voice"
            or row["greeting"] != "Welcome to the visitor desk." or not row["prompt_sha256"]):
        raise ValueError("The new agent did not use the expected provider fallback")
    return row


def old_writer_rehearsal(daemon, prefix, dest, engine, admin):
    case = "compatible_provider"
    baseline = json.loads((dest / (case + "-upgrade.json")).read_text())
    if (baseline["engine"], baseline["admin"]) != (engine, admin):
        raise ValueError("Candidate image IDs differ from the original upgrade")
    if (dest / (case + "-rollback.json")).exists():
        raise ValueError("Take the separate old-writer copy immediately after the first upgrade")
    base = prefix + "-compatible-provider"
    alternate = prefix + "-old-writer"
    for suffix in ("","-private","-recovery"):
        original, fresh = base + suffix, alternate + suffix
        daemon.volume(original, existing=True)
        daemon.volume(fresh)
        daemon.run(OLD_ENGINE, mount(original,"/original",True) + mount(fresh,"/copy"),
                   ["sh","-ec","cp -a /original/. /copy/; diff -qr /original /copy"],root=True)
    original_external = {r["rev"] for r in baseline["external"]}
    first_new = None
    old_routes = None
    for hop in ("7x-clear", "8x-release", "8x-restart"):
        old = hop == "7x-clear"
        src = prefix + "-code-" + ("old" if old else "candidate")
        shared = mount(alternate, PROJECT)
        mounts = (shared + mount(alternate+"-private","/var/lib/ava-admin") +
                  mount(alternate+"-recovery","/e1-recovery") + mount(src, PROJECT+"/src", True))
        name = alternate + "-admin"
        with running_admin(daemon, name, OLD_ADMIN if old else admin, mounts) as name:
            proof = admin_check(daemon, name, clear_test_greeting=old, check_markers=True,
                                canary=None if old else CANARY)
            command = ["python", PROJECT + "/e1-probe.py"] if old else [
                "python","-c",(HERE/"candidate_probe.py").read_text()]
            rows = extract_result(daemon.run(OLD_ENGINE if old else engine, shared, command, data=b"{}"))
            if old:
                expected = {"present":True, "empty":True, "matches":False}
                if proof["markers"]["visitor_desk"] != expected:
                    raise ValueError("7.7.4 clear did not leave the expected stale ownership marker")
                compare(baseline["routes"],rows)
                old_routes = rows
            else:
                compare(old_routes,rows)
                assert_old_edit(proof["markers"], [r for r in proof["external"] if r["rev"] not in original_external])
                if proof["migration"] != baseline["migration"]:
                    raise ValueError("First-start migration revisions changed after the old writer clear")
                if first_new is not None and first_new != proof["external"]:
                    raise ValueError("Repeated start recorded the old edit again")
                first_new = proof["external"]
            write_receipt(dest/(case+"-"+hop+".json"), dict(phase=hop,volume=alternate,routes=rows,**proof))

    # Use the already isolated old-writer copy. Never add a new Agent to the main rollback fixture.
    created = None
    for old in (False, True):
        hop = "7x-read-blank" if old else "8x-create-blank"
        source = prefix + "-code-" + ("old" if old else "candidate")
        shared = mount(alternate, PROJECT)
        mounts = (shared + mount(alternate+"-private","/var/lib/ava-admin") +
                  mount(alternate+"-recovery","/e1-recovery") + mount(source, PROJECT+"/src", True))
        with running_admin(daemon, alternate+"-admin", OLD_ADMIN if old else admin, mounts) as name:
            agents = [] if old else [{"slug":"created_blank", "display_name":"Created Blank",
                                      "provider":"desk_voice","greeting":"","prompt":"","is_active":True,"is_default":False}]
            proof = admin_check(daemon, name, create=agents, observe=True, check_blank_agent=True)
            command = ["python", PROJECT+"/e1-probe.py"] if old else ["python","-c",(HERE/"candidate_probe.py").read_text()]
            rows = extract_result(daemon.run(OLD_ENGINE if old else engine, shared, command, data=b"{}"))
            selected = blank_agent_route(proof["fields"], rows)
            if old:
                compare([created], [selected])
            else:
                created = selected
            write_receipt(dest/(case+"-"+hop+".json"),dict(phase=hop,volume=alternate,route=selected,**proof))


def checkpoint(daemon, prefix, case, dest):
    """Copy stopped volumes to distinct labelled volumes, leaving the originals for each hop."""
    base = prefix + "-" + case.replace("_", "-")
    saved = []
    for name in (base, base + "-private", base + "-recovery"):
        daemon.volume(name, existing=True)
        backup = name + "-baseline"
        daemon.volume(backup)
        daemon.run(OLD_ENGINE, mount(name, "/original", True) + mount(backup, "/copy"),
                   ["sh", "-ec", "cp -a /original/. /copy/; diff -qr /original /copy"], root=True)
        saved.append(backup)
    write_receipt(dest / (case+"-checkpoint.json"), {"fixture":case, "copies":saved})


def measure(daemon, case, platform, prefix, dest, engine, admin, code):
    base = prefix + "-" + case.replace("_","-")
    shared, private, recovery = base, base + "-private", base + "-recovery"
    if (dest / (case + "-" + platform + ".json")).exists():
        raise ValueError("Phase receipt already exists")
    new = platform == "before"
    if not new:
        before = json.loads((dest / (case + "-before.json")).read_text())
        if before["volume"] != shared:
            raise ValueError("Baseline receipt names a different fixture volume")
        prior = {"upgrade": "checkpoint", "rollback": "upgrade", "forward": "rollback"}[platform]
        if not (dest / (case + "-" + prior + ".json")).is_file():
            raise ValueError("Missing receipt from the previous release hop")
        if platform == "forward":
            original = json.loads((dest / (case + "-upgrade.json")).read_text())
            if (original["engine"], original["admin"]) != (engine, admin):
                raise ValueError("Use the same candidate image IDs for both upgrades")
    for name in (shared, private, recovery):
        daemon.volume(name, existing=not new)
    mounts = mount(shared, PROJECT)
    admin_mounts = mounts + mount(private, "/var/lib/ava-admin") + mount(code, PROJECT + "/src", True) + mount(recovery, "/e1-recovery")
    folder = fixture_dir(case)
    extras = json.loads((folder / "selectors.json").read_text()) if (folder / "selectors.json").exists() else {}
    if new:
        daemon.run(engine, admin_mounts, ["sh","-ec","mkdir -p /app/project/config /app/project/data/operator; "
                   "chown -R 1000:1000 /app/project/config /app/project/data /var/lib/ava-admin /e1-recovery; "
                   "chmod 700 /var/lib/ava-admin /e1-recovery"], root=True)
        unpack(daemon, engine, mounts, {".env": ("JWT_SECRET="+CANARY+"\n").encode(),
                                      "config/ai-agent.yaml": b"contexts: {}\n"})
    name = base + "-admin"
    with running_admin(daemon, name, admin, admin_mounts) as name:
        if new:
            admin_check(daemon, name, create=fixture_rows(case), delete=extras.get("deleted", []))
            files = {"config/"+file.name:file.read_bytes() for file in folder.glob("ai-agent*.yaml")}
            files["e1-probe.py"] = (HERE / "legacy_probe.py").read_bytes()
            unpack(daemon, engine, mounts, files)
        else:
            # The authenticated HTTP server accepts requests only after all lifespan migrations.
            admin_check(daemon, name)
        old = engine == OLD_ENGINE
        if old:
            command = ["python", PROJECT + "/e1-probe.py"]
        else:
            command = ["python", "-c", (HERE / "candidate_probe.py").read_text()]
        rows = extract_result(daemon.run(engine, mounts, command, data=json.dumps(extras).encode()))
        proof = admin_check(daemon, name, observe=True, canary=None if old else CANARY)
        if not old:
            assert_group(proof["fields"], proof["migration"])
            if case == "compatible_provider":
                expected = {"greeting":"materialized", "prompt":"inheriting"}
                if proof["fields"] != {"visitor_desk":expected, "event_desk":expected}:
                    raise ValueError("Uniform provider greetings must migrate for both fixture Agents")
            elif proof["migration"]:
                raise ValueError("A route-dependent or already explicit field unexpectedly migrated")
        if platform == "forward":
            upgrade = json.loads((dest / (case+"-upgrade.json")).read_text())
            if upgrade["migration"] != proof["migration"] or upgrade["fields"] != proof["fields"]:
                raise ValueError("Repeated upgrade changed ownership or inserted new migration revisions")
        if new:
            # Also verify the real old install populated the five intended fixture shapes.
            if case == "compatible_provider":
                if len(rows) != 9 or any(r["greeting"] != "Welcome to the visitor desk." for r in rows):
                    raise ValueError("Old provider fixture greeting changed")
            else:
                compare(json.loads((folder / "expected.json").read_text()), rows)
        else:
            original = json.loads((dest / (case+"-before.json")).read_text())
            compare(original["routes"], rows)
        write_receipt(dest / (case + "-" + platform + ".json"), dict(
            phase=platform, fixture=case, engine=engine, admin=admin, volume=shared,
            engine_info=daemon.image_info(engine), admin_info=daemon.image_info(admin), **proof, routes=rows))
        print(f"{case} {platform}: {len(rows)} selector rows, recovery login passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("before", "checkpoint", "upgrade", "rollback", "forward", "old-writer", "clean"))
    parser.add_argument("--socket", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--engine")
    parser.add_argument("--admin")
    parser.add_argument("--case", action="append", choices=CASES)
    args = parser.parse_args()
    if not re.fullmatch(r"ava-e1-[a-z0-9]{4,20}", args.prefix):
        parser.error("prefix must have form ava-e1-<unique-run-id>")
    daemon = Daemon(args.socket, args.daemon_id, args.prefix)
    daemon.check()
    if args.phase == "clean":
        clean(daemon,args.prefix)
        return
    if args.phase == "checkpoint":
        for case in args.case or CASES:
            checkpoint(daemon, args.prefix, case, args.evidence)
        return
    if args.phase in ("before","rollback"):
        engine, admin, suffix = OLD_ENGINE, OLD_ADMIN, "old"
    else:
        if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", s or "") for s in (args.engine,args.admin)):
            parser.error("candidate --engine and --admin must be locally built immutable image IDs")
        engine, admin, suffix = args.engine, args.admin, "candidate"
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.phase == "old-writer":
        old_writer_rehearsal(daemon, args.prefix, args.evidence, engine, admin)
        return
    code = args.prefix + "-code-" + suffix
    if args.phase in ("before","upgrade"):
        code_volume(daemon, engine, code)
    else:
        daemon.volume(code, existing=True)
    for case in args.case or CASES:
        measure(daemon, case, args.phase, args.prefix, args.evidence, engine, admin, code)
        if args.phase == "before":
            checkpoint(daemon, args.prefix, case, args.evidence)


if __name__ == "__main__":
    main()
