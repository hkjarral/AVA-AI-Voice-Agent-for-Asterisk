"""Typed call-facing references, with provider wire limits applied to whole passages."""

import json
from typing import TypedDict, NotRequired

from src.knowledge.base import Hit

NO_MATCH = {
    "status": "no_match",
    "retry": "Try different key words before answering, up to three lookups for this question.",
    "say": "That information is not available.",
}


class ModelPassage(TypedDict):
    text: str
    source: str
    note: str
    section: str
    effective: str | None
    linked_from: NotRequired[str]


def model_passage(hit: Hit) -> ModelPassage:
    passage: ModelPassage = {
        "text": hit.text,
        "source": hit.source_label,
        "note": hit.note_path,
        "section": hit.section,
        "effective": hit.effective.isoformat() if hit.effective else None,
    }
    if hit.linked_from is not None:
        passage["linked_from"] = hit.linked_from
    return passage


def model_payload(result, max_bytes=12000):
    """Keep whole JSON-quoted references and their provenance within provider wire limits."""
    if (
        not isinstance(result, dict)
        or result.get("status") != "ok"
        or not isinstance(result.get("passages"), list)
    ):
        return dict(NO_MATCH)
    passages = []
    for row in result["passages"][:5]:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) for k in ("text", "note", "source", "section")
        ):
            continue
        selected = {k: row[k] for k in ("text", "source", "note", "section")}
        selected["effective"] = (
            row.get("effective") if isinstance(row.get("effective"), str) else None
        )
        if isinstance(row.get("linked_from"), str):
            selected["linked_from"] = row["linked_from"]
        next_payload = {"status": "ok", "passages": [*passages, selected]}
        if len(json.dumps(next_payload)) > max_bytes:
            break
        passages.append(selected)
    return {"status": "ok", "passages": passages} if passages else dict(NO_MATCH)
