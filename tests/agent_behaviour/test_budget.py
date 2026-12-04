from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import pytest
from .budget import BudgetLedger, BudgetError


def test_persistent_and_idempotent(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    ledger = BudgetLedger(path, global_cap='1')
    ledger.reserve('a', 'run', '.8', {'model': 'fake'})
    ledger.settle('a', '.3', {'prompt_tokens': 1})
    ledger.settle('a', '.3', {'prompt_tokens': 1})
    assert BudgetLedger(path, global_cap='1').total() == Decimal('.3')
    with pytest.raises(BudgetError):
        ledger.reserve('a', 'run', '.1', {})
    with pytest.raises(BudgetError):
        ledger.settle('a', '.2', {})
    with pytest.raises(BudgetError):
        BudgetLedger(path, global_cap='20')


def test_concurrent_and_unknown(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    ledger = BudgetLedger(path, global_cap='1')
    def reserve(i):
        try:
            BudgetLedger(path, global_cap='1').reserve(str(i), 'r', '.3', {})
            return True
        except BudgetError:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(20))) == 3
    assert ledger.total() == Decimal('.9')
    with pytest.raises(BudgetError):
        ledger.reserve('next', 'r', '.2', {})


def test_run_cap_and_overage(tmp_path):
    ledger = BudgetLedger(tmp_path / 'l', global_cap='1', run_cap='.5')
    ledger.reserve('a', 'r', '.4', {})
    with pytest.raises(BudgetError):
        ledger.reserve('b', 'r', '.2', {})
    ledger.settle('a', '1.1', {})
    assert ledger.total() == Decimal('1.1')
    with pytest.raises(BudgetError):
        ledger.reserve('c', 'other', '.01', {})
