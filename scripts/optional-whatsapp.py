#!/usr/bin/env python3
"""Manage the project's optional local Evolution deployment using private host-owned state."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("evolution-api", "whatsapp-db", "whatsapp-cache")
# The one in-project state directory: Admin (uid 1000) reads the instance key from it.
STATE = ROOT / "data" / "whatsapp"
ADMIN_UID = 1000

# The global key stays inside Evolution. The operator passes only the instance key to AVA.
CREATE_INSTANCE = """
const fs = require('node:fs');
const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
const origin = 'http://127.0.0.1:8080';
(async () => {
  const matching = await fetch(origin + '/instance/fetchInstances?instanceName=' + encodeURIComponent(spec.instanceName),
    {headers:{apikey:spec.token}, signal:AbortSignal.timeout(10000)});
  if (matching.ok) {
    const rows = await matching.json();
    if (Array.isArray(rows) && rows.length === 1 && rows[0].name === spec.instanceName &&
        rows[0].integration === spec.integration) {
      // Existing instances also receive the group membership events.
      const events = await fetch(origin + '/websocket/set/' + encodeURIComponent(spec.instanceName), {method:'POST',
        headers:{apikey:spec.token,'content-type':'application/json'},
        body:JSON.stringify({websocket:spec.websocket}),signal:AbortSignal.timeout(10000)});
      if (!events.ok) process.exitCode = 1;
      return;
    }
  }
  const response = await fetch(origin + '/instance/create', {method:'POST',
    headers:{apikey:process.env.AUTHENTICATION_API_KEY,'content-type':'application/json'},
    body:JSON.stringify(spec),signal:AbortSignal.timeout(30000)});
  if (!response.ok) process.exitCode = 1;
})().catch(() => { process.exitCode = 1; });
"""


def owners(directory):
    return {os.getuid(), ADMIN_UID} if directory == STATE else {os.getuid()}


def give_to_admin(directory, *paths):
    # Only root can hand files to the Admin user; a uid-1000 operator already owns them.
    if directory == STATE and os.getuid() == 0:
        for path in paths:
            os.chown(path, ADMIN_UID, ADMIN_UID, follow_symlinks=False)


def require_private(path, directory=False, allowed=None):
    item = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if not check(item.st_mode) or item.st_uid not in (allowed or {os.getuid()}) or item.st_mode & 0o077:
        raise ValueError(
            "Use an operator-owned directory and private credential files."
        )
    if not directory and item.st_nlink != 1:
        raise ValueError("Credential files must be private regular files.")


def write_private(path, text):
    require_private(path.parent, directory=True)
    parent_before = path.parent.stat()
    raw = text.encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    created = os.fstat(fd)
    try:
        remaining = memoryview(raw)
        while remaining:
            written = os.write(fd, remaining)
            if written <= 0:
                raise OSError("Credential write did not complete.")
            remaining = remaining[written:]
        os.fsync(fd)
        require_private(path.parent, directory=True)
        parent_after = path.parent.stat()
        if (parent_before.st_dev, parent_before.st_ino) != (parent_after.st_dev, parent_after.st_ino):
            raise ValueError("Credential directory changed during creation.")
    except BaseException:
        # Remove only our incomplete new file; never unlink a replacement.
        try:
            current = path.lstat()
            if (current.st_dev, current.st_ino) == (created.st_dev, created.st_ino):
                path.unlink()
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(fd)


def init(directory):
    allowed = owners(directory)
    if directory.exists():
        require_private(directory, True, allowed)
        if any(directory.iterdir()):
            for name in ("evolution.env", "postgres.env"):
                require_private(directory / name, allowed=allowed)
            return
    # Publish both generated credentials together; an incomplete initialization never becomes active.
    with tempfile.TemporaryDirectory(
        dir=directory.parent, prefix=".ava-whatsapp-"
    ) as tmp:
        stage = Path(tmp)
        password = secrets.token_hex(32)
        write_private(stage / "postgres.env", "POSTGRES_PASSWORD=" + password + "\n")
        uri = f"postgresql://ava_whatsapp:{password}@whatsapp-db:5432/ava_whatsapp"
        write_private(
            stage / "evolution.env",
            f"AUTHENTICATION_API_KEY={secrets.token_hex(32)}\nDATABASE_CONNECTION_URI={uri}\n",
        )
        give_to_admin(directory, stage / "postgres.env", stage / "evolution.env", stage)
        try:
            stage.rename(directory)
        except OSError:
            # Another init may have published the complete directory.
            require_private(directory, True, allowed)
            for name in ("evolution.env", "postgres.env"):
                require_private(directory / name, allowed=allowed)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state-dir",
        required=True,
        type=Path,
        help="Dedicated private directory outside the project, or the project's data/whatsapp",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("init", "start", "stop"):
        commands.add_parser(action)
    commands.add_parser("create-instance").add_argument("instance")
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.state_dir.expanduser().absolute()
    if directory.resolve() != directory or (directory.is_relative_to(ROOT) and directory != STATE):
        raise ValueError(
            "Choose a private state directory outside the project without symbolic links."
        )
    allowed = owners(directory)
    if args.action == "init":
        init(directory)
        print("Private Evolution configuration is ready.")
        return
    require_private(directory, True, allowed)
    for name in ("evolution.env", "postgres.env"):
        require_private(directory / name, allowed=allowed)
    compose = [
        "docker",
        "compose",
        "-f",
        str(ROOT / "docker-compose.yml"),
        "-f",
        str(ROOT / "docker-compose.whatsapp.yml"),
        "--profile",
        "whatsapp",
    ]
    environment = {**os.environ, "AVA_WHATSAPP_STATE_DIR": str(directory)}
    if args.action == "start":
        subprocess.run(
            [*compose, "up", "-d", *SERVICES], cwd=ROOT, env=environment, check=True
        )
    elif args.action == "stop":
        subprocess.run(
            [*compose, "stop", *SERVICES], cwd=ROOT, env=environment, check=True
        )
    else:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", args.instance):
            raise ValueError("Enter a valid Evolution instance name.")
        path = directory / (args.instance + ".key")
        try:
            write_private(path, secrets.token_hex(32) + "\n")
            give_to_admin(directory, path)
        except FileExistsError:
            pass
        require_private(path, allowed=allowed)
        token = path.read_text().strip()
        if not re.fullmatch("[a-f0-9]{64}", token):
            raise ValueError("The existing instance key is invalid.")
        spec = {
            "instanceName": args.instance,
            "token": token,
            "integration": "WHATSAPP-BAILEYS",
            "qrcode": False,
            "groupsIgnore": False,
            "websocket": {
                "enabled": True,
                "events": [
                    "CONNECTION_UPDATE",
                    "QRCODE_UPDATED",
                    "MESSAGES_UPSERT",
                    "GROUPS_UPSERT",
                    "GROUP_PARTICIPANTS_UPDATE",
                ],
            },
        }
        result = subprocess.run(
            [*compose, "exec", "-T", "evolution-api", "node", "-e", CREATE_INSTANCE],
            input=json.dumps(spec),
            text=True,
            cwd=ROOT,
            env=environment,
            capture_output=True,
        )
        if result.returncode:
            raise ValueError(
                "Could not create or verify the instance. Check that Evolution is ready and the instance name is available."
            )
        print(f"Instance configured. Its private API key is in {path}.")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
