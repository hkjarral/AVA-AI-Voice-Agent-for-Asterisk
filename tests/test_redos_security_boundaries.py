"""Adversarial inputs must not cause repeated rescans in redaction/import guards."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('operation', ['support', 'agent_file'])
def test_large_unterminated_token_finishes_within_bounded_process(operation):
    code = '''import sys
sys.path.insert(0, "admin_ui/backend")
if sys.argv[1] == "support":
    from api.support import sanitize_text
    assert sanitize_text("%" * 100000) == "%" * 100000
else:
    from services.agent_files import _unsafe_string
    assert not _unsafe_string("${{" * 80000, [], portable=True, prose=False)
'''
    subprocess.run([sys.executable, '-c', code, operation], cwd=ROOT, check=True,
                   capture_output=True, timeout=5, env={**os.environ, 'PYTHONDONTWRITEBYTECODE':'1'})


def test_environment_reference_scanner_preserves_empty_nested_and_incomplete_behavior():
    import re
    sys.path.insert(0, str(ROOT / 'admin_ui/backend'))
    from services.agent_files import _has_environment_reference
    cases = ['', '${}', '${NAME}', '${{NAME}}', '${}${}', '${}${X}', '${}tail}', '${{', 'before ${X} after']
    for value in cases:
        assert _has_environment_reference(value) == bool(re.search(r'\$\{[^}]+\}', value))


@pytest.mark.parametrize('suffix', ['.', ',', ')', ''])
def test_email_redaction_preserves_sentence_punctuation(suffix, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / 'admin_ui/backend'))
    from api.support import sanitize_text
    result = sanitize_text('Contact person@example.com' + suffix)
    assert 'person@example.com' not in result
    assert result.endswith(suffix)
