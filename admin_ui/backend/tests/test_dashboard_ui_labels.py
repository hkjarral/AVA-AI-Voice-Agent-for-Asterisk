"""Operator caller labels use only the permission-appropriate caller number."""
import sqlite3
import pytest
from services.principal import Principal
from test_dashboard_contract import ADMIN, END, insert, source  # noqa: F401

READER=Principal('user','synthetic-reader','Reader',frozenset({'config.read','calls.read'}),False)

@pytest.mark.parametrize('principal,expected',[(ADMIN,'15555550123'),(READER,'Caller ending 0123')])
def test_dashboard_label_never_prefers_identity_placeholder(source,principal,expected):
    dashboard,_,history=source
    insert(history)
    with sqlite3.connect(history) as db:
        db.execute("UPDATE call_records SET caller_name='[IDENTITY_REDACTED]'")
    row=dashboard.overview(principal,now=END)['history']['recent_calls'][0]
    assert row['caller_label']==expected
    if principal is READER:
        assert '15555550123' not in str(row)
        assert row['has_transcript'] is None

@pytest.mark.parametrize('number',[None,'','[IDENTITY_REDACTED]','[PHONE_REDACTED]'])
@pytest.mark.parametrize('principal',[ADMIN,READER])
def test_empty_or_placeholder_number_has_plain_unknown_label(source,number,principal):
    dashboard,_,history=source
    insert(history)
    with sqlite3.connect(history) as db:
        db.execute('UPDATE call_records SET caller_number=?,caller_name=?',(number,'[IDENTITY_REDACTED]'))
    assert dashboard.overview(principal,now=END)['history']['recent_calls'][0]['caller_label']=='Unknown caller'
