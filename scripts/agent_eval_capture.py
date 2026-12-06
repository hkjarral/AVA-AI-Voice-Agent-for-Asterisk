#!/usr/bin/env python3
"""Turn Core's evaluation capture into replay recordings for `tests/agent_evals/`.

Source rows come from Core's `agent_eval_capture` table joined to `agent_audit` on `audit_id`
(written only while an administrator has "capture for evaluation" on; rows expire after 7 days).
Either read them straight from a copy of the Admin database (`--db`) or from an export
(`--export`, JSON lines or a JSON array) with one object per row:

    {"id": 7, "at": 1764500000.0, "audit_id": 41, "turn_id": "t1", "name": "query_calls",
     "result_redacted_json": "{...}", "expires_at": 1765104800.0,
     "kind": "tool", "args_redacted_json": "{\\"period\\": \\"today\\"}", "decision": "allow", "latency_ms": 12}

The first seven keys are `agent_eval_capture` columns; `kind`, `args_redacted_json`, `decision`
and `latency_ms` are the joined `agent_audit` columns (optional: without arguments a recording
matches any arguments). Core already redacted for the capturing actor; this script redacts again
(secret-named keys, emails, every phone number mapped to a stable 555-01xx stand-in) and then
refuses to write anything that still holds a number outside 555-01xx.

    python3 scripts/agent_eval_capture.py --db accounts.db --turn t1 --out tests/agent_evals/scenarios/<id>/recordings/captured.jsonl
    python3 scripts/agent_eval_capture.py --check tests/agent_evals/scenarios
"""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

EXPORT_COLUMNS = ("id", "at", "audit_id", "turn_id", "name", "result_redacted_json", "expires_at")
AUDIT_COLUMNS = ("kind", "args_redacted_json", "decision", "latency_ms")
QUERY = """SELECT c.id, c.at, c.audit_id, c.turn_id, c.name, c.result_redacted_json, c.expires_at,
                  a.kind, a.args_redacted_json, a.decision, a.latency_ms
           FROM agent_eval_capture c LEFT JOIN agent_audit a ON a.id = c.audit_id
           WHERE c.expires_at > CAST(strftime('%s','now') AS REAL) ORDER BY c.id"""
SECRET_KEY = re.compile(r"(secret|token|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)", re.I)
PHONE_KEY = re.compile(r"(number|phone|caller_id|callerid|callback|^cid$|^did$|^ani$|^dnis$|^from$|^to$)", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
FREE_PHONE = re.compile(r"(?<![\w.:/-])(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?![\w])|(?<![\w.:/-])\+\d{10,15}(?!\d)")
DIGITS = re.compile(r"\D")


def allowed(raw):
    digits = DIGITS.sub("", raw)
    return len(digits) in (7, 10, 11) and re.fullmatch(r"(?:1?\d{3})?55501\d\d", digits) is not None


def stand_in(raw):
    if allowed(raw):
        return raw
    digits = DIGITS.sub("", raw)
    return f"+1555555{100 + int(hashlib.sha256(digits.encode()).hexdigest(), 16) % 100:04d}"


def _phone_like(value):
    return len(DIGITS.sub("", value)) >= 7 and re.fullmatch(r"[\d+(). -]+", value.strip() or "x") is not None


def redact(value, key=""):
    if isinstance(value, dict):
        return {k: ("[redacted]" if SECRET_KEY.search(str(k)) and v not in (None, "", False) else redact(v, str(k)))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if isinstance(value, str):
        if PHONE_KEY.search(key) and _phone_like(value):
            return stand_in(value)
        value = EMAIL.sub("caller@example.com", value)
        return FREE_PHONE.sub(lambda m: stand_in(m.group(0)), value)
    return value


def numbers(value, key="", path="$"):
    """Every phone number outside 555-01xx, as (json path, value)."""
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            found += numbers(v, str(k), f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            found += numbers(v, key, f"{path}[{i}]")
    elif isinstance(value, str):
        candidates = [value] if PHONE_KEY.search(key) and _phone_like(value) else FREE_PHONE.findall(value)
        found += [(path, c) for c in candidates if not allowed(c)]
    return found


def _loads(text, default):
    if text in (None, ""):
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def recording(row):
    """One capture row -> one recording line (tests/agent_evals/recordings.py format)."""
    result = redact(_loads(row.get("result_redacted_json"), {}))
    args = row.get("args_redacted_json")
    args = redact(_loads(args, {})) if args not in (None, "") else "*"
    if isinstance(args, dict):
        args.pop("_unparsed", None)
    kind = row.get("kind") or "tool"
    decision = row.get("decision") or "allow"
    if kind == "action":
        response = {"card": result} if isinstance(result, dict) and "error" not in result else {"error": (result or {}).get("error", decision)}
        return {"action": row["name"], "inputs": args, "response": response}
    if isinstance(result, dict) and isinstance(result.get("error"), str) and set(result) <= {"error", "detail"}:
        response = {"error": result["error"]}
    elif decision.startswith("deny"):
        response = {"error": decision}
    else:
        response = {"result": result, "sensitive": False, "taint_added": False}
    return {"tool": row["name"], "args": args, "response": response}


def read_db(path, turn=None):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute(QUERY)]
    return [r for r in rows if turn is None or r["turn_id"] == turn]


def read_export(path, turn=None):
    text = Path(path).read_text()
    rows = json.loads(text) if text.lstrip().startswith("[") else [json.loads(l) for l in text.splitlines() if l.strip()]
    for row in rows:
        missing = [c for c in ("name", "result_redacted_json") if c not in row]
        if missing:
            raise ValueError(f"export row {row.get('id')} lacks {missing}")
    return [r for r in rows if turn is None or r.get("turn_id") == turn]


def convert(rows):
    lines = [recording(r) for r in rows if r.get("kind") in (None, "tool", "action")]
    bad = [(i, p, v) for i, line in enumerate(lines) for p, v in numbers(line)]
    if bad:
        raise ValueError("numbers outside 555-01xx remain: " + ", ".join(f"line {i + 1} {p}" for i, p, _ in bad[:5]))
    return lines


def check_tree(root):
    """Scan scenario YAML and recordings for numbers outside 555-01xx. Returns [(file, path, value)]."""
    import yaml  # noqa: PLC0415 - only the check mode reads YAML

    problems = []
    for file in sorted(Path(root).rglob("*")):
        if file.suffix == ".jsonl":
            for n, line in enumerate(file.read_text().splitlines(), 1):
                if line.strip():
                    problems += [(f"{file}:{n}", p, v) for p, v in numbers(json.loads(line))]
        elif file.suffix in (".yaml", ".yml"):
            problems += [(str(file), p, v) for p, v in numbers(yaml.safe_load(file.read_text()))]
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--db", help="copy of the Admin database holding agent_eval_capture and agent_audit")
    source.add_argument("--export", help="JSON lines or JSON array of capture rows")
    source.add_argument("--check", help="scan a scenarios folder for numbers outside 555-01xx")
    parser.add_argument("--turn", help="only rows for this turn id")
    parser.add_argument("--out", help="recordings file to write (JSON lines)")
    args = parser.parse_args(argv)
    if args.check:
        problems = check_tree(args.check)
        for file, path, value in problems:
            print(f"{file} {path}: number outside 555-01xx")
        return 1 if problems else 0
    rows = read_db(args.db, args.turn) if args.db else read_export(args.export, args.turn)
    try:
        lines = convert(rows)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    body = "".join(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n" for line in lines)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(body)
        print(f"wrote {len(lines)} recordings to {args.out}")
    else:
        sys.stdout.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
