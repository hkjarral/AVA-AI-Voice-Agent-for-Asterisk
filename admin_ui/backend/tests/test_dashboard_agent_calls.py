"""Overview agent rows carry calls for the chosen window, with the Overview's predicate and window; synthetic SQLite only."""
from datetime import timedelta

import pytest

from test_dashboard_contract import ADMIN, COUNTS, END, insert, source  # noqa: F401


def seed(history):
    insert(history, at=END-timedelta(minutes=1))
    insert(history, at=END-timedelta(days=3))
    insert(history, at=END-timedelta(days=10))
    insert(history, at=END-timedelta(days=40))
    insert(history, at=END-timedelta(minutes=2), agent='Legacy Name')  # unique display name joins
    insert(history, at=END-timedelta(minutes=3), method='system_phone')  # never an ordinary call
    insert(history, at=END-timedelta(minutes=4), agent='removed')  # unmatched calls count nowhere


def calls(result):
    return {row['slug']: row['calls'] for row in result['agents']['rows']}


@pytest.mark.parametrize('window,sales', [('24h', 1), ('7d', 2), ('30d', 3), ('all', 4)])
def test_agent_rows_count_calls_for_the_window(source, window, sales):
    dashboard, _, history = source
    seed(history)
    for section in ('agents', 'all'):
        assert calls(dashboard.overview(ADMIN, now=END, section=section, window=window)) == {'sales': sales, 'legacy': 1}


def test_window_edges_match_the_overview(source):
    dashboard, _, history = source
    insert(history, at=END-timedelta(hours=24))
    insert(history, at=END-timedelta(hours=24, seconds=1))
    insert(history, at=END)
    result = dashboard.overview(ADMIN, now=END, section='all')
    assert calls(result)['sales'] == result['history']['total'] == 1


def test_counts_need_history_access_and_tolerate_missing_history(source, monkeypatch):
    dashboard, _, history = source
    seed(history)
    assert calls(dashboard.overview(COUNTS, now=END, section='agents')) == {'sales': None, 'legacy': None}
    monkeypatch.setenv('CALL_HISTORY_DB_PATH', str(history.with_name('missing.db')))
    assert calls(dashboard.overview(ADMIN, now=END, section='agents')) == {'sales': None, 'legacy': None}
