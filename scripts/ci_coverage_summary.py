"""Report full root coverage alongside the proposed floor. Pytest owns enforcement."""

import json
import os
from configparser import ConfigParser
from pathlib import Path


def summary(percent, target):
    state = "meets" if percent >= target else "below"
    return (
        f"Root source coverage **{percent:.2f}%** (enforced floor 26.5%).\n\n"
        f"Reporting only — {state} the local coverage target of {target:g}%.\n"
    )


if __name__ == "__main__":
    source = Path("coverage.json")
    if source.exists():
        config = ConfigParser(interpolation=None)
        config.read(".coveragerc")
        report = summary(
            json.loads(source.read_text())["totals"]["percent_covered"],
            config.getfloat("report", "fail_under"),
        )
    else:
        report = "Root coverage unavailable. Check the test step.\n"
    if destination := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(destination, "a", encoding="utf-8") as stream:
            stream.write(report)
    else:
        print(report)
