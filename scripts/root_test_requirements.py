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


def requirements(root):
    def read(relative):
        lines = []
        for raw in (root / relative).read_text().splitlines():
            line = raw.split("#", 1)[0].strip()
            if line:
                match = re.match(r"([A-Za-z0-9_.-]+)", line)
                if not match or line.startswith("-"):
                    raise ValueError("Unsupported canonical requirement syntax")
                name = re.sub(r"[-_.]+", "-", match[1]).lower()
                lines.append((name, line))
        return lines

    core = read("requirements.txt") + read("requirements-dev.txt")
    admin = read("admin_ui/backend/requirements.txt")
    for name, (expected_core, expected_admin) in TEST_OVERRIDES.items():
        if ([line for key, line in core if key == name] != [expected_core]
                or [line for key, line in admin if key == name] != [expected_admin]):
            raise ValueError("Review cross-stack test pin precedence: " + name)
    return [line for _, line in core] + [line for name, line in admin if name not in TEST_OVERRIDES]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print("\n".join(requirements(args.root)))


if __name__ == "__main__":
    main()
