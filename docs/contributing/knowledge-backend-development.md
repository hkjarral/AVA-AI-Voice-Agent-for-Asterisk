# Add a knowledge search backend

A knowledge backend indexes accepted note passages and returns candidates from an explicit folder grant. The engine and the Admin inspector share the selection rules in `src/knowledge/search.py`. A backend owns storage, scoring and exact note-link lookups. Its inputs are already split into passages.

## Implement the synchronous interface

Create a module under `src/knowledge/` with a class satisfying the runtime-checkable `KnowledgeBackend` protocol. Set `name` to a unique stable string. Constructors receive keyword options from the registry. For example, the SQLite backend accepts `path=`. A memory-only backend can use a no-argument constructor.

| Method | Required behavior |
| --- | --- |
| `index_note(note, passages)` | Replace the entire entry keyed by `note.path`. Repeated writes of the same note yield the same result. Track a note even when its passage list is empty. |
| `remove_note(note_path)` | Remove that note and every former passage. Removing a missing note succeeds. |
| `search(query, folders, limit)` | Return a list of `Hit`. An empty grant, an empty query after tokenization or a nonpositive limit returns an empty list. Apply the exact, case-sensitive folder grant before selecting candidates. `limit=None` returns every matching candidate for the inspector. |
| `linked_passages(query, folders, links)` | Return a dictionary keyed by the supplied typed `NoteLink` instances. Restrict candidate note identities and their passages to the same grant. Resolve targets using the exact indexed note keys. Omit missing or ambiguous links. |
| `stats()` | Return integer counts under `notes` and `passages`. |

Construct hits from the existing frozen `Passage` fields: `note_path`, `folder`, `ordinal`, `section`, `text`, `source_label`, `effective` and `warnings`. Preserve their types and values. Set `score` between zero and one. The selection layer sets `linked_from`. Return lexical hits ordered by descending score, then ascending note path and ordinal. Applying limit after that ordering must give exactly the same leading hits as an unlimited search. The packaged SQLite scorer weights normalized content terms by their inverse document frequency within the caller’s granted folders. The deterministic test fake uses unweighted coverage. Both index an optional note’s aliases for lookup and preserve the original passage text for callers.

Each link provides `link.candidates(folders)` and `link.resolve(allowed_matches)`. Intersect candidate keys with entries in the caller's allowed folders **before** resolution, including when choosing among same-named notes. A resolved partner supplies its highest-scoring passage on the query, with the earliest ordinal winning ties. When none of its passages match lexically, return its first passage with score zero. Look up only indexed keys. A link never requests a filesystem read, external URL or recursive traversal. The caller batches a single hop. The implementations and fixtures are in [the protocol](../../src/knowledge/base.py), [typed references](../../src/knowledge/links.py), [the SQLite backend](../../src/knowledge/fts.py) and [the test fake](../../src/knowledge/fake.py).

## Register and run the contract

1. Add the class or a factory to `BACKENDS` in `src/knowledge/registry.py` under its stable name. `registry.get(name, **options)` returns a fresh instance. An unrecognized name raises `ValueError`. For a test backend, register it only inside the test using `monkeypatch.setitem(registry.BACKENDS, "demo", DemoBackend)`.
2. Add your backend name to the `backend` fixture's `params` in `tests/knowledge/test_backend_contract.py` and return a fresh instance for that parameter. A disk backend should use `tmp_path`. Retain the existing SQLite and fake parameters.
3. Run the checks from the repository root with the project test interpreter:

   ```sh
   python -m pytest -q tests/knowledge/test_backend_contract.py
   python -m pytest -q tests/knowledge
   ```

For a retrieval integration test, pass the instance directly to `search(question, ["Desk"], backend=instance, folder_order_path=temporary_path)`. Supply a temporary precedence file containing a JSON array of folder names, or a missing file in a temporary directory to use default ordering. Seed notes with the shared `split(note)` function and `index_note`. Read the fixture helper in [the contract tests](../../tests/knowledge/test_backend_contract.py) for the concrete note shape. Call the shared search function with `include_considered=False` for fast mode and `include_considered=True` for inspector mode. Compare the returned passages, including link attribution, on the same query and folder grant. The selection layer owns thresholds, precedence by folder, effective date and display of skipped candidates.

The shipped runtime selects `fts`. Adding a factory makes it available to explicit callers. A replacement for the Admin scanner's SQLite persistence would additionally need its atomic full rebuild, incremental batch update, indexed manifest, concurrent reads and durable mount safeguards. Registration alone does not switch production storage. Keep the in-memory fake test-only.
