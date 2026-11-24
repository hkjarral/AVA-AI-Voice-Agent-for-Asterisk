"""Selection and precedence use distinct steps and never expand the folder grant."""
from datetime import date
import json
import sqlite3
from unittest.mock import Mock

import pytest
from src.knowledge.search import MATCH_THRESHOLD, search
from src.knowledge.base import Hit


def hit(path, score, *, effective=None, ordinal=0):
    return Hit(note_path=path, folder=path.split("/")[0], section="Price", text="Price: 2 credits",
               source_label=path, effective=effective, ordinal=ordinal, score=score)


def fixture(tmp_path, order, rows):
    path = tmp_path / "folders.json"
    path.write_text(json.dumps(order))
    backend = Mock()
    backend.search.return_value = rows
    return backend, path


def test_selects_five_by_score_before_ordering_by_folder_then_date(tmp_path):
    hi, lo = "Current", "Archive"
    rows = [hit(lo+"/high.md", .99, effective=date(2025, 1, 1)), hit(hi+"/undated.md", .98),
            hit(hi+"/old.md", .97, effective=date(2024, 1, 1)), hit(hi+"/new.md", .96, effective=date(2026, 1, 1)),
            hit(lo+"/low.md", .95), hit(hi+"/sixth.md", .94, effective=date(2027, 1, 1)),
            hit(hi+"/weak.md", MATCH_THRESHOLD-.01)]
    backend, order = fixture(tmp_path, [hi, lo], rows[::-1])
    result = search("current price", [lo, hi], limit=19, backend=backend, folder_order_path=order)
    backend.search.assert_called_once_with("current price", [lo, hi], limit=None)
    assert result.status == "ok" and result.reason is None
    assert [p.source_label for p in result.passages] == [rows[i].source_label for i in (3, 2, 1, 0, 4)]
    assert len(result.considered) == 7
    choices = {c.hit.note_path: (c.passed, c.reason) for c in result.considered}
    assert choices[rows[5].note_path] == (True, "result_limit")
    assert choices[rows[6].note_path] == (False, "below_threshold")


def test_inclusive_threshold_and_stable_equal_scores(tmp_path):
    backend, order = fixture(tmp_path, [], [hit("A/z.md", MATCH_THRESHOLD), hit("A/a.md", MATCH_THRESHOLD)])
    result = search("query", ["A"], limit=1, backend=backend, folder_order_path=order)
    assert [p.note_path for p in result.passages] == ["A/a.md"]
    assert [c.reason for c in result.considered] == ["selected", "result_limit"]


@pytest.mark.parametrize("query,folders,limit", [("price", [], 5), ("  ", ["A"], 5), ("price", ["A"], 0)])
def test_empty_scope_query_or_limit_does_no_io(tmp_path, query, folders, limit):
    backend = Mock()
    result = search(query, folders, limit=limit, backend=backend, folder_order_path=tmp_path/"missing")
    assert result.status == "no_match" and not result.passages and not result.considered
    backend.search.assert_not_called()


def test_subthreshold_matches_remain_explainable(tmp_path):
    backend, order = fixture(tmp_path, ["A"], [hit("A/low.md", MATCH_THRESHOLD-.01)])
    result = search("query", ["A"], backend=backend, folder_order_path=order)
    assert result.status == "no_match" and not result.passages
    assert result.considered[0].reason == "below_threshold"


@pytest.mark.parametrize("bad_order", ["truncated JSON", '{"folder": "A"}', '["A","A"]'])
def test_invalid_precedence_fails_closed(tmp_path, bad_order):
    backend, order = fixture(tmp_path, [], [hit("A/ok.md", 1)])
    order.write_text(bad_order)
    result = search("query", ["A"], backend=backend, folder_order_path=order)
    assert result.status == "unavailable" and result.reason == "folder_order_unavailable"
    assert not result.passages


def test_missing_order_is_valid_but_index_failure_returns_a_bounded_reason(tmp_path):
    backend = Mock()
    backend.search.return_value = [hit("A/a.md", 1)]
    assert search("query", ["A"], backend=backend, folder_order_path=tmp_path/"missing").status == "ok"
    backend.search.side_effect = sqlite3.DatabaseError("synthetic private detail")
    result = search("query", ["A"], backend=backend, folder_order_path=tmp_path/"missing")
    assert result.status == "unavailable" and result.reason == "index_unavailable"
    assert "private detail" not in repr(result)


def test_precedence_file_and_parent_must_be_real(tmp_path):
    backend, order = fixture(tmp_path, ["A"], [hit("A/a.md", 1)])
    link = tmp_path / "linked.json"
    link.symlink_to(order)
    result = search("query", ["A"], backend=backend, folder_order_path=link)
    assert result.status == "unavailable"
    directory = tmp_path / "outside"
    directory.symlink_to(tmp_path, target_is_directory=True)
    assert search("query", ["A"], backend=backend, folder_order_path=directory/order.name).status == "unavailable"
    backend.search.assert_not_called()


def test_real_index_disagreement_keeps_both_sources_and_an_empty_scope_hides_all(tmp_path):
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note

    backend = FTSBackend(tmp_path / "index.db")
    order = tmp_path / "folders.json"
    order.write_text('["Notices","Archive"]')
    for folder, price, effective in (("Archive", "9", date(2024, 2, 2)), ("Notices", "11", date(2026, 2, 2))):
        note = Note(path=f"{folder}/admission.md", folder=folder, title="Admission", source_label=folder+" price card",
                    effective=effective, body="# Admission\nDay admission costs "+price+" credits.", sha256=price*32)
        backend.index_note(note, split(note))
    result = search("day admission", ["Archive", "Notices"], backend=backend, folder_order_path=order)
    assert [(p.source_label, p.effective.year, p.text) for p in result.passages] == [
        ("Notices price card", 2026, "Day admission costs 11 credits."),
        ("Archive price card", 2024, "Day admission costs 9 credits."),
    ]
    assert search("cancel museum membership by telephone", ["Notices"], backend=backend,
                  folder_order_path=order).status == "no_match"
    result = search("day admission", ["Archive"], backend=backend, folder_order_path=order)
    assert {c.hit.folder for c in result.considered} == {"Archive"}


def test_calibrated_cutoff_rejects_near_matches_and_includes_its_boundary(tmp_path):
    weak = hit("Desk/similar.md", .54043)
    exact_cutoff = hit("Desk/match.md", .55)
    backend, order = fixture(tmp_path, ["Desk"], [weak])
    assert search("partial overlap", ["Desk"], backend=backend, folder_order_path=order).status == "no_match"
    backend.search.return_value = [weak, exact_cutoff]
    result = search("sufficient overlap", ["Desk"], backend=backend, folder_order_path=order)
    assert result.passages == (exact_cutoff,)


def test_call_lookup_selects_same_sources_without_loading_every_candidate(tmp_path):
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note
    from unittest.mock import patch
    index = FTSBackend(tmp_path / "index.db")
    for n in range(12):
        note = Note(f"Desk/item-{n}.md", "Desk", "Desk", "Desk guide", None,
                    f"Desk visitor permit {n}", f"{n:064x}")
        index.index_note(note, split(note))
    inputs = dict(backend=index, folder_order_path=tmp_path/"folders.json")
    review = search("visitor permit", ["Desk"], **inputs)
    with patch.object(index, "search", wraps=index.search) as lookup:
        call = search("visitor permit", ["Desk"], include_considered=False, **inputs)
    assert lookup.call_args.kwargs["limit"] == 5
    assert len(review.considered) == 12 and call.considered == ()
    assert call.passages == review.passages and call.status == review.status
