"""Only a validated version string may accompany a fixed helper refusal."""
import io
import json
from types import SimpleNamespace

import pytest
from pbx_helper import __main__ as entry
from pbx_helper.ops import OperationError


@pytest.mark.parametrize('version,shown', [('20.21.0',True),('22.0.0',True),('20.21.0\nPRIVATE',False)])
def test_refusal_version_is_bounded_data_not_arbitrary_cli_text(monkeypatch,capsys,version,shown):
    def refused(request):
        error=OperationError('operation_shape_unverified')
        error.observed_version=version
        raise error
    monkeypatch.setattr(entry,'dispatch',refused)
    monkeypatch.setattr(entry.sys,'stdin',SimpleNamespace(buffer=io.BytesIO(b'{}')))
    assert entry.main()==0
    result=json.loads(capsys.readouterr().out)
    assert result['ok'] is False
    assert ('observed_version' in result) is shown
    assert 'PRIVATE' not in json.dumps(result)
    if shown:assert result['checked_on']=='20.20.1'
