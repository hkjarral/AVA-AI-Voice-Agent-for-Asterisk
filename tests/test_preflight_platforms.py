"""Exercise host detection without installing packages or using the host OS."""

from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("release, sangoma, expected", [
    ("ID=debian\nVERSION_ID=12", False, "debian 12 debian false"),
    ("ID=ubuntu\nVERSION_ID=24.04", False, "ubuntu 24.04 debian false"),
    ("ID=rhel\nVERSION_ID=9.5", False, "rhel 9.5 rhel false"),
    ("ID=centos\nVERSION_ID=7", True, "sangoma 7 rhel true"),
    ("ID=centos\nVERSION_ID=7", False, "centos 7 rhel false"),
])
def test_detect_os_with_freepbx_config(tmp_path, release, sangoma, expected):
    # FreePBX config alone must never turn a Debian host into Sangoma Linux.
    (tmp_path / "os-release").write_text(release + "\n")
    (tmp_path / "freepbx.conf").touch()
    if sangoma:
        (tmp_path / "sangoma").mkdir()
        (tmp_path / "sangoma/pbx").touch()

    source = (Path(__file__).resolve().parents[1] / "preflight.sh").read_text()
    start = source.index("detect_os() {")
    function = source[start:source.index("\n}", start) + 2]
    function = function.replace("/etc/", "./").replace("/proc/cpuinfo", "./cpuinfo")
    script = """
set -eu
OS_FAMILY=unknown
APPLY_FIXES=false
FORCE_MODE=false
uname() { echo x86_64; }
log_info() { :; }
log_warn() { :; }
log_ok() { :; }
log_fail() { echo "$*" >&2; exit 1; }
""" + function + """
detect_os
echo "$OS_ID $OS_VERSION $OS_FAMILY $IS_SANGOMA"
"""
    result = subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True,
                            capture_output=True, text=True)
    assert result.stdout.strip() == expected
