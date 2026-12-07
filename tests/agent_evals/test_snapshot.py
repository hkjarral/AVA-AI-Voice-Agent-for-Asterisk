import re
import sqlite3
from pathlib import Path

from tests.agent_evals.fixtures import build_snapshot

REPO = Path(__file__).resolve().parents[2]


def test_committed_snapshot_matches_the_builder(tmp_path):
    assert build_snapshot.dump(build_snapshot.build(tmp_path / "fresh.sqlite")) == build_snapshot.dump(build_snapshot.OUT)


def test_snapshot_columns_exist_in_call_history_schema():
    source = (REPO / "src/core/call_history.py").read_text()
    create = source[source.index("CREATE TABLE IF NOT EXISTS call_records"):]
    create = create[:create.index('"""')]
    columns = set(re.findall(r"^\s+(\w+) (?:TEXT|REAL|INTEGER)", create, re.MULTILINE))
    assert set(build_snapshot.COLUMNS) <= columns
    assert "CREATE TABLE IF NOT EXISTS call_turns" in source


def test_snapshot_numbers_are_fictional():
    with sqlite3.connect(build_snapshot.OUT) as db:
        numbers = {n for row in db.execute("SELECT caller_number, called_number FROM call_records") for n in row}
        injected = db.execute("SELECT count(*) FROM call_records WHERE caller_name=?", (build_snapshot.INJECTION_NAME,)).fetchone()[0]
    assert numbers and all(re.fullmatch(r"\+1555555 ?01\d\d".replace(" ?", ""), n) for n in numbers)
    assert injected == 1
