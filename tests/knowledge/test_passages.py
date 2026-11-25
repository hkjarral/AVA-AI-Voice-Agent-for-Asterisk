from datetime import date
from types import SimpleNamespace

import pytest

from src.knowledge.passages import split


def note(body):
    return SimpleNamespace(path="Desk/Reference.md", folder="Desk", title="Reference",
                           source_label="Spring handbook", effective=date(2026, 3, 1),
                           sha256="fixture-digest", body=body)


def test_sections_preserve_nested_trails_preamble_and_metadata():
    rows = split(note("Introduction.\n\n# Menu\nWelcome.\n### Lunch\nMidday.\n## Dinner\nEvening.\n# Drinks\nTea."))
    assert [(r.section, r.text) for r in rows] == [
        ("", "Introduction."), ("Menu", "Welcome."), ("Menu > Lunch", "Midday."),
        ("Menu > Dinner", "Evening."), ("Drinks", "Tea.")]
    assert [r.ordinal for r in rows] == list(range(len(rows)))
    assert all((r.note_path, r.folder, r.source_label, r.effective) ==
               ("Desk/Reference.md", "Desk", "Spring handbook", date(2026, 3, 1)) for r in rows)


def test_splits_oversized_sections_at_paragraph_boundaries_with_hard_limit():
    a, b, c = "a" * 610, "b" * 680, "c" * 2500
    rows = split(note("# Prices\n" + "\n\n".join([a,b,c])))
    assert [r.text for r in rows[:2]] == [a,b]
    assert "".join(r.text for r in rows[2:]) == c
    assert all(0 < len(r.text) <= 1200 for r in rows)


def test_front_matter_only_has_an_empty_body_and_no_passages():
    assert split(note("")) == []


def test_rows_remain_separate_preserve_empty_and_escaped_pipe_and_section():
    rows = split(note("# Fees\nList.\n\nArea | Fee | Notes\n:--- | ---: | :---:\n"
                     "First | | North\\|South\nSecond | 5 | desk\n\nSee schedule."))
    assert [r.text for r in rows] == [
        "List.", "Area: First; Fee: ; Notes: North|South", "Area: Second; Fee: 5; Notes: desk", "See schedule."]
    assert all(r.section == "Fees" and not r.warnings for r in rows)


@pytest.mark.parametrize("body", ["| adult | 10 |\n| youth | 5 |",
                                  "| Name | Fee |\n| --- | --- |\n| incomplete |",
                                  "| | |\n| --- | --- |\n| 12 | 200 |"])
def test_headerless_or_ambiguous_tables_are_preserved_with_a_warning(body):
    rows = split(note(body))
    assert [r.text for r in rows] == [body]
    assert rows[0].warnings == ("table_without_header",)


def test_fenced_heading_and_table_are_literal_text():
    body = "# Examples\n```md\n## literal\n| a | b |\n| --- | --- |\n| x | y |\n```"
    row, = split(note(body))
    assert row.section == "Examples" and row.text == body.split("\n", 1)[1] and not row.warnings


def test_e9_table_cells_stay_bound_to_their_named_record():
    # Converted E9 development fixtures. The eight strict_rows.py cases bind
    # the record keys and the named column within ONE passage.
    tables = {
        "menu": "| Item | Size | Price |\n| --- | --- | --- |\n| Flint cake | petite | $3.40 |\n| Flint cake | grand | $6.20 |\n| Quartz pie | duo | $9.10 |\n| Lumen bar | large | $8.45 |",
        "products": "| Packing supply prices | Unnamed: 1 | Unnamed: 2 | Unnamed: 3 |\n| --- | --- | --- | --- |\n| Product | Base price | Tax rate | Price with tax |\n| Opal tin | 12 | 0.08 | 12.96 |\n| Basalt wrap | 7.5 | 0.08 | 8.1 |",
        "area": "| Area | Delivery fee |\n| --- | --- |\n| Fernreach | 6.75 |",
        "staff": "| | |\n| --- | --- |\n| Day | Staff desk hours |\n| Monday | 08:10 to 14:50 |\n| Thursday | 09:40 to 17:25 |",
    }
    for section, expected in [
        ("menu", {"Item":"Flint cake", "Size":"grand", "Price":"$6.20"}),
        ("menu", {"Item":"Quartz pie","Size":"duo","Price":"$9.10"}),
        ("menu", {"Item":"Lumen bar","Size":"large","Price":"$8.45"}),
        ("products", {"Product":"Opal tin","Base price":"12"}),
        ("area", {"Area":"Fernreach","Delivery fee":"6.75"}),
        ("products", {"Product":"Basalt wrap","Price with tax":"8.1"}),
        ("staff", {"Day":"Monday", "Staff desk hours":"08:10 to 14:50"}),
        ("staff", {"Day":"Thursday", "Staff desk hours":"09:40 to 17:25"}),
    ]:
        cells = [dict(field.split(": ", 1) for field in r.text.split("; "))
                 for r in split(note(tables[section]))]
        assert sum(all(row.get(k) == v for k,v in expected.items()) for row in cells) == 1
        if section == "products":
            assert not any(row["Product"] == "Basalt wrap" and row["Price with tax"] == "12.96" for row in cells)
