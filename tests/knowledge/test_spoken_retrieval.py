"""Independent print-conservation development cases and off-topic controls."""

import json
from pathlib import Path
from src.knowledge.vault import read_note
from src.knowledge.passages import split
from src.knowledge.fts import FTSBackend
from src.knowledge.search import search

FIXTURE = Path(__file__).parents[1] / "fixtures/knowledge/spoken_development.json"


def measure(tmp_path):
    from src.knowledge import vault

    corpus = json.loads(FIXTURE.read_bytes())
    source = tmp_path / "vault"
    folder = "Workshop"
    (source / folder).mkdir(parents=True)
    for title, section, aliases, body, queries in corpus["notes"]:
        text = (
            "---\naliases: "
            + json.dumps(aliases)
            + "\n---\n# "
            + title
            + "\n## "
            + section
            + "\n"
            + body
        )
        (source / folder / (title + ".md")).write_text(text)
    backend = FTSBackend(tmp_path / "index.db")
    with vault._directory(source) as fd:
        notes = [read_note(ref.path, root_fd=fd) for ref in vault.list_notes(root_fd=fd)]
    backend.rebuild((n, split(n)) for n in notes)

    def result(q):
        return search(
            q,
            [folder],
            backend=backend,
            folder_order_path=tmp_path / "order",
            include_considered=False,
        )

    positive = [
        (
            query,
            any(
                p.note_path == folder + "/" + title + ".md"
                and p.section.rsplit(" > ", 1)[-1] == section
                for p in result(query).passages
            ),
        )
        for title, section, aliases, body, queries in corpus["notes"]
        for query in queries
    ]
    negative = [(q, result(q).status == "no_match") for q in corpus["controls"]]
    return positive, negative


def test_spoken_phrasing_and_out_of_scope_controls(tmp_path):
    positive, negative = measure(tmp_path)
    counts = sum(v for _, v in positive), sum(v for _, v in negative)
    assert counts[0] >= 29 and counts[1] == 21, (
        counts,
        [q for q, v in positive + negative if not v],
    )
