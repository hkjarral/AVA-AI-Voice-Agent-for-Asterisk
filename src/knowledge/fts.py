"""SQLite FTS5 index for accepted notes. Reads never create a missing database.

Passage, heading and operator alias tokens share the same normalization as spoken queries.
Coverage is weighted by inverse document frequency within the authorized folders.
The best hit gates the request; SQLite applies the limit only after ranking all candidates.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing, contextmanager
from datetime import date
import json
from pathlib import Path
import math
import sqlite3
import stat
import tempfile
import time
from urllib.parse import quote
from typing import TYPE_CHECKING

from .base import Hit
from .passages import Passage
from .terms import words, query_terms, query_compounds, matched_terms

if TYPE_CHECKING:
    from .vault import Note

_SCHEMA_VERSION = 2


def passage_words(passage, aliases=()):
    return words(
        " ".join((passage.section, passage.source_label, passage.text, *aliases)), joins=True
    )


def _schema(db: sqlite3.Connection, *, rebuild=False):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == _SCHEMA_VERSION:
        return
    # Rebuild this derived index from the pinned vault, preserving the entire old
    # snapshot if parsing, publication or the vault identity check fails.
    if version == 1 and rebuild:
        db.execute("DROP TRIGGER passages_remove")
        for table in ("lookup", "passages", "notes"):
            db.execute(f"DROP TABLE {table}")
        version = 0
    if version:
        raise sqlite3.DatabaseError("Unsupported knowledge index version")
    db.execute(
        """CREATE TABLE notes(path TEXT PRIMARY KEY, folder TEXT NOT NULL, sha256 TEXT NOT NULL)"""
    )
    db.execute(
        "CREATE TABLE note_terms(path TEXT REFERENCES notes(path) ON DELETE CASCADE, term TEXT NOT NULL, PRIMARY KEY(path,term)) WITHOUT ROWID"
    )
    db.execute("CREATE INDEX term_notes ON note_terms(term,path)")
    db.execute("CREATE INDEX notes_by_folder ON notes(folder,path)")
    db.execute("""CREATE TABLE passages(id INTEGER PRIMARY KEY,
        note_path TEXT NOT NULL REFERENCES notes(path) ON DELETE CASCADE, ordinal INTEGER NOT NULL,
        section TEXT NOT NULL, text TEXT NOT NULL, source_label TEXT NOT NULL, effective TEXT, warnings TEXT NOT NULL,
        UNIQUE(note_path, ordinal))""")
    db.execute("""CREATE VIRTUAL TABLE lookup USING fts5(tokens,
        tokenize='unicode61 remove_diacritics 2', prefix='2 3 4')""")
    db.execute("""CREATE TRIGGER passages_remove AFTER DELETE ON passages BEGIN
        DELETE FROM lookup WHERE rowid=old.id;
        END""")
    db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")


def _insert(db: sqlite3.Connection, note: Note, passages: Iterable[Passage]):
    db.execute("INSERT INTO notes VALUES(?,?,?)", (note.path, note.folder, note.sha256))
    vocabulary = set()
    for ordinal, p in enumerate(passages):
        if (p.note_path, p.folder, p.ordinal, p.source_label, p.effective) != (
            note.path,
            note.folder,
            ordinal,
            note.source_label,
            note.effective,
        ):
            raise ValueError("Passages do not belong to this note")
        record = db.execute(
            """INSERT INTO passages(note_path,ordinal,section,text,source_label,effective,warnings)
            VALUES(?,?,?,?,?,?,?)""",
            (
                p.note_path,
                ordinal,
                p.section,
                p.text,
                p.source_label,
                p.effective.isoformat() if p.effective else None,
                json.dumps(p.warnings),
            ),
        )
        tokens = passage_words(p, getattr(note, "aliases", ()))
        vocabulary.update(tokens)
        db.execute(
            "INSERT INTO lookup(rowid,tokens) VALUES(?,?)", (record.lastrowid, " ".join(tokens))
        )
    db.executemany(
        "INSERT INTO note_terms(path,term) VALUES(?,?)", ((note.path, t) for t in vocabulary)
    )


def _hit(row: sqlite3.Row) -> Hit:
    try:
        for key in ("note_path", "folder", "section", "text", "source_label"):
            if not isinstance(row[key], str):
                raise ValueError
        if type(row["ordinal"]) is not int or row["ordinal"] < 0:
            raise ValueError
        flags = json.loads(row["warnings"])
        if not isinstance(flags, list) or not all(
            isinstance(flag, str) for flag in flags
        ):
            raise ValueError
        effective = row["effective"]
        return Hit(
            note_path=row["note_path"],
            folder=row["folder"],
            ordinal=row["ordinal"],
            section=row["section"],
            text=row["text"],
            source_label=row["source_label"],
            effective=date.fromisoformat(effective) if effective is not None else None,
            warnings=tuple(flags),
            score=row["score"],
        )
    except (ValueError, TypeError, RecursionError):
        raise sqlite3.DatabaseError("Invalid knowledge passage") from None


_WEIGHTS = """WITH granted AS MATERIALIZED (SELECT value AS folder FROM json_each(:grant)),
    frequencies AS MATERIALIZED (
        SELECT t.term, count(*) AS docs FROM note_terms t JOIN notes n ON n.path=t.path
        WHERE t.term IN (SELECT value FROM json_each(:terms)) AND n.folder IN granted GROUP BY t.term
    ), corpus AS MATERIALIZED (
        SELECT (SELECT count(*) FROM notes WHERE folder IN granted) AS population,
               (SELECT json_group_object(term,docs) FROM frequencies) AS counts
    ) """


def _scorer(db, terms, compounds):
    weights = {}
    total = 0.0

    def score(tokens, population, counts):
        nonlocal total
        if not weights:
            df = json.loads(counts)
            weights.update(
                (term, 1 + math.log((population + 1) / (df.get(term, 0) + 1))) for term in terms
            )
            total = math.fsum(weights.values())
        matched = matched_terms(set(tokens.split()), terms, compounds)
        coverage = math.fsum(weights[t] for t in matched) / total
        strength = math.fsum(weights[t] - 1 for t in matched)
        return 0.9 * coverage + 0.1 * strength / (1.0 + strength)

    db.create_function("passage_score", 3, score, deterministic=True)


class FTSBackend:
    name = "fts"

    def __init__(self, path: str | Path | None = None):
        if path is None:
            from .vault import layout

            path = layout().index
        self.path = Path(path)

    def _check_paths(self):
        # The writer accepts no filenames from a note. Reject substituted links
        # or non-regular files at the fixed index and its SQLite sidecars.
        for directory in (self.path.parent.parent, self.path.parent):
            if directory.is_symlink():
                raise OSError("Invalid knowledge index directory")
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = self.path.with_name(self.path.name + suffix)
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode):
                raise OSError("Invalid knowledge index file")

    @contextmanager
    def _write(self, *, rebuild=False):
        self._check_paths()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.exists():
            connection = sqlite3.connect(self.path, timeout=5)
        else:
            # Let SQLite open the database inode: closing a separate fd for it
            # could release another thread's POSIX locks. The template is 0600.
            with tempfile.NamedTemporaryFile(dir=self.path.parent) as template:
                uri = (
                    self.path.absolute().as_uri()
                    + "?mode=rwc&modeof="
                    + quote(template.name, safe="")
                )
                connection = sqlite3.connect(uri, uri=True, timeout=5)
        with closing(connection) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            # Two first-time opens can both take a read lock on a fresh journal.
            # SQLite may immediately return BUSY while upgrading to WAL even
            # with a busy handler. Retry contention only, within the writer budget.
            deadline = time.monotonic() + 5
            while True:
                try:
                    if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                        raise sqlite3.DatabaseError(
                            "Unable to enable WAL for knowledge index"
                        )
                    break
                except sqlite3.OperationalError as exc:
                    code = getattr(exc, "sqlite_errorcode", 0) & 255
                    if (
                        code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(0.02)
            db.execute("BEGIN IMMEDIATE")
            _schema(db, rebuild=rebuild)
            yield db

    @contextmanager
    def _read(self):
        self._check_paths()
        uri = self.path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
            db.execute("PRAGMA query_only=ON")
            if db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
                raise sqlite3.DatabaseError("Knowledge index is unavailable")
            db.row_factory = sqlite3.Row
            yield db

    def index_note(self, note: Note, passages: list[Passage]) -> None:
        self.update([(note, passages)])

    def remove_note(self, note_path: str) -> None:
        self.update([], remove=[note_path])

    def update(
        self,
        entries: Iterable[tuple[Note, list[Passage]]],
        *,
        remove: Iterable[str] = (),
    ) -> None:
        """Replace notes and remove obsolete paths atomically, including renames."""
        with self._write() as db:
            db.executemany("DELETE FROM notes WHERE path=?", ((p,) for p in remove))
            for note, passages in entries:
                db.execute("DELETE FROM notes WHERE path=?", (note.path,))
                _insert(db, note, passages)

    def rebuild(self, entries: Iterable[tuple[Note, list[Passage]]]) -> None:
        """WAL readers keep the prior committed generation until the replacement commits."""
        with self._write(rebuild=True) as db:
            db.execute("DELETE FROM notes")
            for note, passages in entries:
                _insert(db, note, passages)

    def indexed_notes(self) -> dict[str, str]:
        with self._read() as db:
            return dict(db.execute("SELECT path,sha256 FROM notes"))

    def stats(self) -> dict[str, int]:
        with self._read() as db:
            row = db.execute(
                "SELECT (SELECT count(*) FROM notes),(SELECT count(*) FROM passages)"
            ).fetchone()
            return {"notes": row[0], "passages": row[1]}

    def search(self, query: str, folders: list[str], limit: int | None) -> list[Hit]:
        if not folders or (limit is not None and limit <= 0):
            return []
        terms = frozenset(query_terms(query))
        if not terms:
            return []
        compounds = query_compounds(query, terms)
        expression = " OR ".join(f'"{term}"' for term in sorted(terms | compounds.keys()))
        with self._read() as db:
            _scorer(db, terms, compounds)
            rows = db.execute(
                _WEIGHTS + """
                SELECT p.*,n.folder, passage_score(lookup.tokens,corpus.population,corpus.counts) AS score
                FROM lookup JOIN passages p ON p.id=lookup.rowid JOIN notes n ON n.path=p.note_path CROSS JOIN corpus
                WHERE lookup MATCH :expression AND n.folder IN granted
                ORDER BY score DESC,p.note_path,p.ordinal LIMIT :result_limit""",
                {
                    "grant": json.dumps(folders),
                    "terms": json.dumps(sorted(terms)),
                    "expression": expression,
                    "result_limit": -1 if limit is None else limit,
                },
            )
            return [_hit(row) for row in rows]

    def linked_passages(self, query, folders, links):
        if not links or not folders:
            return {}
        terms = frozenset(query_terms(query))
        if not terms:
            return {}
        lookups = {link: link.candidates(folders) for link in links}
        paths = sorted({key for keys in lookups.values() for key in keys})
        compounds = query_compounds(query, terms)
        expression = " OR ".join(f'"{term}"' for term in sorted(terms | compounds.keys()))
        with self._read() as db:
            db.execute("BEGIN")
            # Exact index keys only. A bare wiki name is eligible across folders
            # only when unambiguous, and SQL independently enforces the grant.
            allowed = {
                r[0]
                for r in db.execute(
                    """SELECT path FROM notes WHERE path IN (SELECT value FROM json_each(?))
                    AND folder IN (SELECT value FROM json_each(?))""",
                    (json.dumps(paths), json.dumps(folders)),
                )
            }
            targets = {
                link: link.resolve(allowed.intersection(keys)) for link, keys in lookups.items()
            }
            _scorer(db, terms, compounds)
            wanted = sorted({p for p in targets.values() if p})
            if not wanted:
                return {}
            # Rank only passages owned by the resolved in-scope notes. Ordinal
            # zero supplies the fallback even when FTS found no matching terms.
            rows = db.execute(
                _WEIGHTS + """, target AS MATERIALIZED (
                    SELECT path FROM notes WHERE path IN (SELECT value FROM json_each(:wanted)) AND folder IN granted
                ), candidates AS (
                    SELECT p.id,p.note_path,p.ordinal,passage_score(lookup.tokens,corpus.population,corpus.counts) AS score
                    FROM target t CROSS JOIN passages p CROSS JOIN lookup CROSS JOIN corpus
                    WHERE p.note_path=t.path AND lookup.rowid=p.id AND lookup MATCH :expression
                    UNION ALL
                    SELECT p.id,p.note_path,p.ordinal,0.0 FROM target t JOIN passages p ON p.note_path=t.path
                    WHERE p.ordinal=0
                ), ranked AS (
                    SELECT id,score,row_number() OVER (
                        PARTITION BY note_path ORDER BY score DESC,ordinal
                    ) AS pos FROM candidates
                )
                SELECT p.*,n.folder,r.score FROM ranked r JOIN passages p ON p.id=r.id
                JOIN notes n ON n.path=p.note_path WHERE r.pos=1
                """,
                {
                    "grant": json.dumps(folders),
                    "terms": json.dumps(sorted(terms)),
                    "wanted": json.dumps(wanted),
                    "expression": expression,
                },
            )
            best = {row["note_path"]: _hit(row) for row in rows}
        return {link: best[path] for link, path in targets.items() if path in best}
