import sqlite3
from dataclasses import replace
from threading import Event, Thread

import pytest

from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split
from test_backend_contract import note


def test_queries_treat_operators_quotes_and_controls_as_data(tmp_path):
    backend = FTSBackend(tmp_path / "index.db")
    a = note("Desk", "Office", "Pine Café. Road rules.")
    b = note("Desk", "Hours", "Birch road.")
    c = note("Desk", "Rates", "Pineapple yellow.")
    backend.rebuild((n, split(n)) for n in (a, b, c))
    for q in [
        '"pine" OR "birch"',
        "NOT pine* (birch)",
        "NEAR(pine,birch)",
        "pine\x00birch",
        "pine -birch",
    ]:
        assert {h.note_path for h in backend.search(q, ["Desk"], None)} == {
            a.path,
            b.path,
        }
    assert [h.note_path for h in backend.search("cafe", ["Desk"], 3)] == [a.path]
    assert backend.search('NOT OR " \x02 * - ', ["Desk"], 5) == []
    assert backend.search("pine", ["Desk' OR 1=1 --"], 5) == []


def test_exact_combined_score_order_includes_all_authorized_candidates(tmp_path):
    backend = FTSBackend(tmp_path / "index.db")
    items = [note("A", str(i), "spruce spruce") for i in range(50)] + [
        note("A", "sparse", "spruce olive" + " verbose" * 300)
    ]
    backend.rebuild((n, split(n)) for n in items)
    hits = backend.search("spruce olive", ["A"], None)
    assert hits[0].note_path == items[-1].path
    # Long prose may generate additional nonmatching sections.
    assert len(hits) == len(items) and 0.9 <= hits[0].score <= 1
    assert all(0 < h.score < 0.25 for h in hits[1:])
    assert backend.search("spruce olive", ["A"], 1) == hits[:1]


def test_read_only_missing_empty_scope_and_schema_properties(tmp_path):
    path = tmp_path / "uncreated" / "index.db"
    backend = FTSBackend(path)
    assert backend.search("zircon", [], 5) == []
    assert backend.search("zircon", ["A"], 0) == []
    with pytest.raises(sqlite3.Error):
        backend.search("zircon", ["A"], 5)
    assert not path.parent.exists()
    path.parent.mkdir()
    backend.rebuild([])
    assert backend.stats() == {"notes": 0, "passages": 0}
    with sqlite3.connect(path) as db:
        schema = " ".join(
            row[0]
            for row in db.execute("select sql from sqlite_master where sql is not null")
        ).lower()
        assert db.execute("pragma journal_mode").fetchone()[0] == "wal"
        assert all(
            word in schema
            for word in ("fts5", "unicode61", "remove_diacritics 2", "prefix")
        )


def test_failed_rebuild_and_failed_note_update_leave_previous_snapshot_intact(tmp_path):
    backend = FTSBackend(tmp_path / "index.db")
    a = note("A", "One", "previous body")
    b = note("A", "Two", "next body")
    backend.index_note(a, split(a))

    def interrupted():
        yield b, split(b)
        raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError):
        backend.rebuild(interrupted())
    with pytest.raises(ValueError):
        backend.update(
            [(b, [replace(split(b)[0], folder="elsewhere")])], remove=[a.path]
        )
    assert [h.note_path for h in backend.search("previous", ["A"], 5)] == [a.path]
    assert backend.indexed_notes() == {a.path: a.sha256}
    assert not backend.search("next", ["A"], 5)


def test_concurrent_reader_sees_complete_old_then_new_rebuild(tmp_path):
    path = tmp_path / "index.db"
    b = FTSBackend(path)
    reader = FTSBackend(path)
    old = note("A", "One", "stable")
    new = [
        note("A", "Two", "stable"),
        note("A", "Three", "stable"),
        note("A", "Empty", ""),
    ]
    b.index_note(old, split(old))
    paused, release = Event(), Event()

    def entries():
        yield new[0], split(new[0])
        paused.set()
        assert release.wait(3)
        for n in new[1:]:
            yield n, split(n)

    t = Thread(target=b.rebuild, args=(entries(),))
    t.start()
    try:
        assert paused.wait(3)
        assert [h.note_path for h in reader.search("stable", ["A"], 5)] == [old.path]
    finally:
        release.set()
        t.join(4)
    assert not t.is_alive()
    assert {h.note_path for h in reader.search("stable", ["A"], None)} == {
        new[0].path,
        new[1].path,
    }
    assert reader.stats() == {"notes": 3, "passages": 2}
    assert reader.indexed_notes() == {n.path: n.sha256 for n in new}


def test_concurrent_first_writers_preserve_every_committed_note(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    with ThreadPoolExecutor(max_workers=4) as pool:
        for iteration in range(24):
            backend = FTSBackend(tmp_path / str(iteration) / "index.db")
            start = Barrier(4)

            def store(i):
                n = note("Desk", str(i), "Fresh entry")
                start.wait(3)
                backend.index_note(n, split(n))

            list(pool.map(store, range(4)))
            assert backend.stats() == {"notes": 4, "passages": 4}


@pytest.mark.parametrize(
    "name", ["index.db", "index.db-wal", "index.db-shm", "index.db-journal", "parent"]
)
def test_fixed_index_and_sidecars_refuse_symbolic_links(tmp_path, name):
    root = tmp_path / "knowledge"
    outside = tmp_path / "outside"
    outside.mkdir()
    if name == "parent":
        root.symlink_to(outside, target_is_directory=True)
    else:
        root.mkdir()
        (root / name).symlink_to(outside / "unrelated")
    backend = FTSBackend(root / "index.db")
    with pytest.raises((OSError, sqlite3.DatabaseError)):
        backend.rebuild([])
    assert not list(outside.iterdir())


def test_real_note_reopened_read_only_with_200ms_busy_timeout(tmp_path):
    from src.knowledge.vault import layout, read_note

    paths = layout(data_dir=tmp_path)
    folder = paths.vault / "Desk"
    folder.mkdir(parents=True)
    (folder / "Rates.md").write_text(
        "---\nsource: Summer menu\neffective: 2026-07-01\n---\n# Menu\nCafé tea"
    )
    n = read_note("Desk/Rates.md", data_dir=tmp_path)
    FTSBackend(paths.index).index_note(n, split(n))
    reader = FTSBackend(paths.index)
    with reader._read() as db:
        assert db.execute("pragma busy_timeout").fetchone()[0] == 200
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM notes")
    [hit] = reader.search("cafe", ["Desk"], 5)
    assert (
        hit.source_label == "Summer menu" and hit.effective.isoformat() == "2026-07-01"
    )


def test_question_fillers_do_not_hide_product_names_or_real_negations(tmp_path):
    from src.knowledge.fts import query_terms

    assert query_terms("How much would these Jade Pine tins be?") == (
        "jade",
        "pine",
        "tin",
    )
    assert query_terms("Meter One or Meter Two in May") == (
        "m",
        "1",
        "2",
        "may",
    )
    for negation in ("no", "not", "never", "without"):
        assert negation in query_terms(f"Ask about {negation} cedar")
    b = FTSBackend(tmp_path / "index.db")
    a = note("Desk", "A", "Jade Pine tins are not returnable.")
    c = note("Desk", "B", "Jade Plains tins are returnable.")
    b.rebuild([(a, split(a)), (c, split(c))])
    hits = b.search("Which Jade Pine tins are not returnable?", ["Desk"], None)
    assert hits[0].note_path == a.path
    assert hits[0].score > hits[1].score


@pytest.mark.parametrize(
    "field,value",
    [
        ("effective", "not a date"),
        ("warnings", "invalid-json"),
        ("warnings", "{}"),
        ("text", b"invalid passage"),
    ],
)
def test_corrupt_stored_passage_raises_the_backend_unavailable_error(tmp_path, field, value):
    path = tmp_path / "index.db"
    b = FTSBackend(path)
    n = note("Desk", "Menu", "Oolong")
    b.index_note(n, split(n))
    with sqlite3.connect(path) as db:
        db.execute(f"UPDATE passages SET {field}=?", (value,))
    with pytest.raises(sqlite3.DatabaseError, match="passage"):
        b.search("oolong", ["Desk"], 3)


def test_rarity_and_tie_scores_use_only_permitted_notes(tmp_path):
    b = FTSBackend(tmp_path / "index.db")
    current = [note("Desk", "One", "Garnet crank spindle."), note("Desk", "Two", "Crank spindle.")]
    b.rebuild((n, split(n)) for n in current)

    def scores():
        return [(h.note_path, h.score) for h in b.search("garnet crank", ["Desk"], None)]

    before = scores()
    hidden = [note("Elsewhere", str(i), "Garnet ".strip()) for i in range(35)]
    b.update((n, split(n)) for n in hidden)
    assert scores() == before


def test_updated_token_index_requires_vault_rebuild_and_rolls_back_failures(tmp_path):
    b = FTSBackend(tmp_path / "index.db")
    n = note("Desk", "Prints", "Linen sheets.")
    b.rebuild([(n, split(n))])
    with sqlite3.connect(b.path) as db:
        db.executescript(
            "DROP TABLE note_terms; DROP INDEX notes_by_folder; PRAGMA user_version=1;"
        )
    with pytest.raises(sqlite3.DatabaseError):
        b.search("linen", ["Desk"], 5)
    with pytest.raises(sqlite3.DatabaseError):
        b.index_note(n, split(n))

    def interrupted():
        yield n, split(n)
        raise RuntimeError("simulated interruption")

    with pytest.raises(RuntimeError):
        b.rebuild(interrupted())
    with sqlite3.connect(b.path) as db:
        assert db.execute("pragma user_version").fetchone()[0] == 1
        assert db.execute("select count(*) from notes").fetchone()[0] == 1
    b.rebuild([(n, split(n))])
    assert b.search("sheet", ["Desk"], 5)[0].note_path == n.path


def test_spoken_quantities_hyphens_and_negation():
    from src.knowledge.terms import query_terms, words

    assert query_terms("Twenty-five pounds") == query_terms("25 lbs")
    assert query_terms("two hundred and fifteen millimetres") == query_terms("215mm")
    assert query_terms("running and walking") == query_terms("runs walks")
    assert set(words("water-jacketed", joins=True)) >= set(query_terms("waterjacketed"))
    assert query_terms("café 東京") == query_terms("cafe 東京")
    assert {"no", "not", "never", "without"} == set(query_terms("no not never without"))


@pytest.mark.parametrize(
    "stored,spoken",
    [
        ("water-jacketed vat", "waterjacketed"),
        ("waterjacketed vat", "water-jacketed"),
        ("flatfile cabinet", "flat file"),
        ("3.5 cm", "three point five centimetres"),
    ],
)
def test_compound_and_quantity_variants_retrieve_the_actual_passage(tmp_path, stored, spoken):
    b = FTSBackend(tmp_path / "index.db")
    n = note("Desk", "Fixture", stored)
    b.rebuild([(n, split(n))])
    assert b.search(spoken, ["Desk"], 1)[0].score >= 0.9


def test_alphanumeric_identifiers_keep_their_identity_beside_spoken_quantities(tmp_path):
    from src.knowledge.terms import query_terms

    assert query_terms("zircon0052") == ("zircon0052",)
    assert query_terms("16mm") == query_terms("sixteen millimeters")
    b = FTSBackend(tmp_path / "index")
    notes = [
        note("Desk", "North", "Locker zircon0052."),
        note("Desk", "South", "Locker zircon0053."),
    ]
    b.rebuild((n, split(n)) for n in notes)
    assert [h.note_path for h in b.search("zircon0052", ["Desk"], None)] == ["Desk/North.md"]


def test_relative_time_direction_and_unambiguous_unit_abbreviations():
    from src.knowledge.terms import query_terms
    assert query_terms("before curing") != query_terms("after curing")
    assert query_terms("six inches") == query_terms("6 in")
    assert query_terms("twenty degrees Celsius") == query_terms("20 °C")
    assert query_terms("six in the morning") == query_terms("six morning")
    assert query_terms("in the linen shelf") == query_terms("linen shelf")
