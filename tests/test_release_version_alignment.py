"""Release source, ordinary CLI builds and recovery examples agree on the target."""
import ast
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RELEASE = '8.0.0'


def test_source_and_default_cli_report_the_release_version():
    source = ast.parse((ROOT / 'src/__init__.py').read_text())
    values = [ast.literal_eval(n.value) for n in source.body if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets)]
    assert values == [RELEASE]
    cli = (ROOT / 'cli/cmd/agent/main.go').read_text()
    assert re.findall(r'^\s*version\s*=\s*"([^"]+)"', cli, re.MULTILINE) == [RELEASE + '-dev']
    makefile = (ROOT / 'Makefile').read_text()
    assert f'echo "{RELEASE}-dev"' in makefile


def test_packaged_identity_reader_observes_the_new_source_release():
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/build_prepare8_identity.py'),
                             '--print-source-release'], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == RELEASE


def test_recovery_help_pins_target_release_and_keeps_first_hop_floor():
    source = (ROOT / 'scripts/update-recover.sh').read_text()
    help_text = source.split("cat <<'USAGE'\n", 1)[1].split('\nUSAGE', 1)[0]
    assert re.findall(r'^\s*AAVA_RECOVERY_REF=([^\s]+)\s*$', help_text, re.MULTILINE) == ['v' + RELEASE]
    assert 'Choose 7.7.7 for the first hop' in help_text


def test_release_heading_is_dated_and_unreleased_is_empty():
    from scripts.check_release_docs import unreleased_has_content
    changelog = (ROOT / 'CHANGELOG.md').read_text()
    assert not unreleased_has_content(changelog)
    assert re.findall(r'^## \[([0-9.]+)\] - (.*)$', changelog, re.MULTILINE)[0] == (RELEASE, '2026-12-06')
