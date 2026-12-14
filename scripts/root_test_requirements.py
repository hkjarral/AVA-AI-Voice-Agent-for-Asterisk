"""Resolve the complete cross-stack ROOT test environment, not a runtime image."""
import argparse
from pathlib import Path
import re

# ROOT runtime pins remain authoritative only for these incompatible Admin pins.
# Every other canonical constraint participates in the same pip resolution.
TEST_OVERRIDES = {
    "aiohttp": ("aiohttp==3.14.4", "aiohttp==3.14.5"),
    "structlog": ("structlog==26.1.0", "structlog==25.5.0"),
    "prometheus-client": ("prometheus-client==0.24.1", "prometheus_client==0.26.0"),
}


MANIFESTS = ("requirements.txt", "requirements-dev.txt", "admin_ui/backend/requirements.txt")


def entries(text):
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            match = re.match(r"([A-Za-z0-9_.-]+)", line)
            if not match or line.startswith("-"):
                raise ValueError("Unsupported canonical requirement syntax")
            yield re.sub(r"[-_.]+", "-", match[1]).lower(), line


def pin_conflicts(manifests):
    """Catch unconditional numeric pins before pip. Leave markers and ranges to pip."""
    pins = {}
    for path, source in manifests.items():
        for name, line in entries(source):
            match = re.fullmatch(r"[\w.-]+(?:\[[^]]+\])?\s*==\s*(\d+(?:\.\d+)*)", line)
            if not match:
                continue
            version = tuple(map(int, match[1].split(".")))
            while len(version) > 1 and version[-1] == 0:
                version = version[:-1]
            pins.setdefault(name, {}).setdefault(version, []).append(f"{path} ({match[1]})")
    return [
        name + ": " + ", ".join(item for group in versions.values() for item in group)
        for name, versions in sorted(pins.items()) if len(versions) > 1
    ]


def union(manifests):
    root, dev, backend = MANIFESTS
    core = list(entries(manifests[root])) + list(entries(manifests[dev]))
    admin = list(entries(manifests[backend]))
    for name, (expected_core, expected_admin) in TEST_OVERRIDES.items():
        if ([line for key, line in core if key == name] != [expected_core]
                or [line for key, line in admin if key == name] != [expected_admin]):
            raise ValueError("Review cross-stack test pin precedence: " + name)
    kept = [line for name, line in admin if name not in TEST_OVERRIDES]
    conflicts = pin_conflicts({**manifests, backend: "\n".join(kept)})
    if conflicts:
        raise ValueError("Conflicting root test pins: " + " | ".join(conflicts))
    return [line for _, line in core] + kept


def requirements(root):
    return union({path: (root / path).read_text() for path in MANIFESTS})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print("\n".join(requirements(args.root)))


if __name__ == "__main__":
    main()
