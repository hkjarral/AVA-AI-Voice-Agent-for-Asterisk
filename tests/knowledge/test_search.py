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
            hit(hi+"/weak.md", .37)]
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
    weak = hit("Desk/similar.md", .52789)
    exact_cutoff = hit("Desk/match.md", .54)
    backend, order = fixture(tmp_path, ["Desk"], [weak])
    assert search("partial overlap", ["Desk"], backend=backend, folder_order_path=order).status == "no_match"
    backend.search.return_value = [weak, exact_cutoff]
    result = search("sufficient overlap", ["Desk"], backend=backend, folder_order_path=order)
    assert result.passages == (exact_cutoff, weak)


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


def test_best_evidence_gates_companions_in_both_inspector_and_normal_modes(tmp_path):
    backend, order = fixture(tmp_path, [], [hit("A/strong.md", .54), hit("A/related.md", .38), hit("A/weak.md", .379)])
    for inspector in (True, False):
        result = search("query", ["A"], backend=backend, folder_order_path=order, include_considered=inspector)
        assert [h.note_path for h in result.passages] == ["A/strong.md", "A/related.md"]
        if inspector:
            assert [c.reason for c in result.considered] == ["selected","selected","below_threshold"]
        backend.search.return_value[0] = hit("A/strong.md", .539)
        assert search("query", ["A"], backend=backend, folder_order_path=order, include_considered=inspector).status == "no_match"
        backend.search.return_value[0] = hit("A/strong.md", .54)


@pytest.mark.parametrize("backend_name", ["fts", "fake"])
def test_explicit_note_links_choose_best_or_first_once_in_both_modes(tmp_path, backend_name):
    from src.knowledge.fts import FTSBackend
    from src.knowledge.fake import FakeBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note
    backend = FTSBackend(tmp_path/"index.db") if backend_name == "fts" else FakeBackend()
    order=tmp_path/"order.json"
    grants=["Current","Terms"]
    def add(path, body):
        folder, filename=path.split("/")
        n=Note(path=path,folder=folder,title=filename,source_label=filename,effective=None,body=body,sha256="e"*64)
        backend.index_note(n,split(n))
    add("Current/Price.md", "Coral voucher price. [[Terms/Fees]] and [[Terms/Unrelated]]")
    add("Terms/Fees.md", "# Opening\nMonday.\n# Courier\nDelivery by courier. [[Terms/Unrelated]]")
    add("Terms/Unrelated.md", "unrelated data")
    for q, section in [("coral voucher price courier","Courier"),("coral voucher price","Opening")]:
        a=search(q,grants,backend=backend,folder_order_path=order)
        b=search(q,grants,backend=backend,folder_order_path=order,include_considered=False)
        assert a.passages==b.passages and not b.considered
        assert {(h.note_path,h.section,h.linked_from) for h in a.passages if h.linked_from} == {
            ("Terms/Fees.md",section,"Price.md")}
        assert any(c.reason=="linked" and c.hit.linked_from=="Price.md" for c in a.considered)
        assert len(a.passages)==2
        limited=search(q,grants,limit=1,backend=backend,folder_order_path=order)
        assert [h.note_path for h in limited.passages]==["Current/Price.md"]
        hidden=search(q,["Current"],backend=backend,folder_order_path=order)
        assert [h.note_path for h in hidden.passages]==["Current/Price.md"]


def test_relative_markdown_links_never_expose_files_services_or_another_folder(tmp_path):
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note
    backend=FTSBackend(tmp_path/"index.db")
    for path,text in [("A/Guide.md","Saffron ticket. [route](../B/Check%20in.md)"),
                      ("B/Check in.md","Bring a pass."),("A/No.md","Indigo. [local](file:///etc/passwd)"),
                      ("A/URL.md","Violet. [web](https://example.invalid/B/Check.md)")]:
        n=Note(path=path,folder=path.split("/")[0],title=path,source_label=path,effective=None,body=text,sha256="a"*64)
        backend.index_note(n,split(n))
    def paths(q,folders):
        return [h.note_path for h in search(q,folders,backend=backend,folder_order_path=tmp_path/"order").passages]
    assert set(paths("saffron ticket",["A","B"]))=={"A/Guide.md","B/Check in.md"}
    assert paths("saffron ticket",["A"])==["A/Guide.md"]
    assert paths("indigo",["A","B"])==["A/No.md"]
    assert paths("violet",["A","B"])==["A/URL.md"]


def test_multiple_links_share_a_bounded_number_of_index_queries(tmp_path):
    from contextlib import contextmanager
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note
    index=FTSBackend(tmp_path/"index.db")
    for i in range(6):
        for leaf, text in [(f"Item{i}",f"Saffron item [[Terms{i}]]"),(f"Terms{i}","Local contract.")]:
            n=Note(f"Desk/{leaf}.md","Desk",leaf,leaf,None,text,"e"*64)
            index.index_note(n,split(n))
    queries=[]
    reader=index._read
    @contextmanager
    def traced():
        with reader() as db:
            db.set_trace_callback(queries.append)
            yield db
    index._read=traced
    hits=search("saffron item",["Desk"],backend=index,include_considered=False,folder_order_path=tmp_path/"order").passages
    assert len(hits)==5 and sum(h.linked_from is not None for h in hits)==2
    selects=[s for s in queries if s.lstrip().lower().startswith(("select","with ")) and "lookup_config" not in s]
    assert len(selects)<=3


def test_bare_wiki_name_requires_unique_permitted_target_across_other_folders(tmp_path):
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import Note
    index=FTSBackend(tmp_path/"index.db")
    for path,text in [("A/Desk.md","Cobalt voucher. [[Hours]]"),("B/Hours.md","Tuesday."),("C/Hours.md","Thursday.")]:
        n=Note(path,path[0],path,path,None,text,"d"*64)
        index.index_note(n,split(n))
    def result(folders):
        return search("cobalt voucher",folders,backend=index,folder_order_path=tmp_path/"order")
    assert {p.note_path for p in result(["A","B"]).passages}=={"A/Desk.md","B/Hours.md"}
    assert [p.note_path for p in result(["A","B","C"]).passages]==["A/Desk.md"]


def test_wiki_and_relative_markdown_do_not_open_a_target_on_disk(tmp_path):
    from src.knowledge.links import links_in
    from dataclasses import replace
    source=hit("Desk/Source.md", .8)
    assert not links_in(replace(source,text="![[Embedded note]] ![map](Images.md) [raw](../../outside.md)"), ["Desk"])
    ref,=links_in(replace(source,text="[Policies](../Policy.md)"), ["Desk","General"])
    assert ref.preferred=="Policy.md" and not ref.unqualified_wiki
    assert not links_in(replace(source,text="[Policies](../Policy.md)"), ["Desk"])
