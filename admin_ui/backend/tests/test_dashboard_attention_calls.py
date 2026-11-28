"""Whole-window attention is independent of the five recent calls."""
from datetime import timedelta
import sqlite3
from test_dashboard_contract import source, END, ADMIN, insert


def test_attention_uses_same_window_and_ordinary_scope_with_newest_ten(source):
    dashboard, _, history = source
    for i in range(13):
        insert(history, outcome='abandoned' if i % 2 else 'error', at=END-timedelta(hours=2, minutes=i))
    for i in range(6):
        insert(history, at=END-timedelta(minutes=i+1))
    insert(history, outcome='failed', at=END-timedelta(hours=25))
    insert(history, outcome='failed', method='system_phone', at=END-timedelta(minutes=1))
    result = dashboard.overview(ADMIN, now=END)['history']
    assert all(row['outcome']=='completed' for row in result['recent_calls'])
    assert result['attention_total']==13
    assert len(result['attention_calls'])==10
    assert [row['start_time'] for row in result['attention_calls']]==sorted((row['start_time'] for row in result['attention_calls']), reverse=True)
    assert all(row['outcome'] in {'failed','abandoned'} for row in result['attention_calls'])
    assert len({row['record_id'] for row in result['attention_calls']})==10


def test_attention_does_not_bypass_call_content_redaction(source):
    from services.principal import Principal
    dashboard, _, history = source
    insert(history, outcome='failed')
    reader=Principal('user','reader','Reader',frozenset({'config.read','calls.read'}),False)
    row=dashboard.overview(reader,now=END)['history']['attention_calls'][0]
    assert row['caller_label']=='Caller ending 0123'
    assert row['has_transcript'] is None
    assert '15555550123' not in str(row)
    no_calls=Principal('user','config','Reader',frozenset({'config.read'}),False)
    result=dashboard.overview(no_calls,now=END)['history']
    assert result['state']=='forbidden'
    assert result['attention_calls']==[] and result['attention_total'] is None
