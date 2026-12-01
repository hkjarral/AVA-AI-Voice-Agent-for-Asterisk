#!/usr/bin/env python3
"""Capture immutable optional-service rollback inputs; no Docker mutations.

The installer supplies the *preceding* resolved Compose JSON and inspected image
IDs (or repository digests). Capture before replacing definitions. Materialization
is a standalone Compose file, never merged over the new package definition.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import tempfile

_DIGEST = re.compile(r"(?:[^\s@]+@)?sha256:[0-9a-f]{64}\Z")
_SERVICES = ("ava_bot", "ava_agent")


def _validate(manifest):
    if not isinstance(manifest, dict) or manifest.get("manifest_version") != 1:
        raise ValueError("unsupported rollback manifest")
    services = manifest.get("compose", {}).get("services", {})
    if not services or set(services) - set(_SERVICES):
        raise ValueError("missing preceding optional services")
    for service in services.values():
        if not isinstance(service, dict) or not _DIGEST.fullmatch(service.get("image", "")) or "build" in service:
            raise ValueError("rollback requires immutable images and no build")
    return manifest


def capture(compose, images):
    services = {}
    for name in _SERVICES:
        if name not in compose.get("services", {}):
            continue
        service = copy.deepcopy(compose["services"][name])
        service.pop("build", None)
        service["image"] = images.get(name, "")
        # Resolved preceding fields are retained, including profiles, environment,
        # security settings, mount permissions and network addresses.
        services[name] = service
    return _validate({"manifest_version": 1, "compose": {
        "services": services,
        "volumes": copy.deepcopy(compose.get("volumes", {})),
        "networks": copy.deepcopy(compose.get("networks", {})),
    }})


def write_manifest(path, manifest):
    """Publish once, durably; retries must consume the retained original."""
    _validate(manifest)
    path = Path(path)
    descriptor, staged = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(manifest, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # link is an atomic no-clobber publication on the same filesystem.
        os.link(staged, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        os.unlink(staged)


def read_manifest(path):
    return _validate(json.loads(Path(path).read_text()))


def materialize(manifest, *, legacy_volume=None, services=None):
    """Return standalone Compose JSON, optionally binding a copied-back volume.

    ``services`` selects the captured running-intent matrix; orchestration and
    journal ownership belong to the installer. No build or image-tag operation is
    ever emitted. The caller invokes Compose with this file alone.
    """
    result = copy.deepcopy(_validate(manifest)["compose"])
    if services is not None:
        if set(services) - set(result["services"]):
            raise ValueError("service was not captured")
        result["services"] = {name: result["services"][name] for name in services}
    if legacy_volume is not None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", legacy_volume):
            raise ValueError("invalid rollback volume")
        agent = result["services"].get("ava_agent")
        if agent is None:
            raise ValueError("legacy agent was not captured")
        found = 0
        for mount in agent.get("volumes", []):
            if not isinstance(mount, dict):
                raise ValueError("capture requires resolved Compose volume objects")
            if mount.get("target") == "/var/lib/ava-agent":
                if mount.get("type") != "volume" or mount.get("read_only", False):
                    raise ValueError("legacy state must be an RW named volume")
                mount["source"] = "agent_private_rollback"
                found += 1
        if found != 1:
            raise ValueError("legacy state mount missing or ambiguous")
        result.setdefault("volumes", {})["agent_private_rollback"] = {"external": True, "name": legacy_volume}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    save = sub.add_parser("capture")
    save.add_argument("--compose", required=True, type=Path)
    save.add_argument("--images", required=True, type=Path)
    save.add_argument("--manifest", required=True, type=Path)
    restore = sub.add_parser("materialize")
    restore.add_argument("--manifest", required=True, type=Path)
    restore.add_argument("--legacy-volume")
    restore.add_argument("--service", action="append", choices=_SERVICES)
    args = parser.parse_args()
    try:
        if args.command == "capture":
            write_manifest(args.manifest, capture(json.loads(args.compose.read_text()), json.loads(args.images.read_text())))
        else:
            print(json.dumps(materialize(read_manifest(args.manifest), legacy_volume=args.legacy_volume,
                                         services=args.service), indent=2))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"Rollback inputs refused: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
