"""Explicit truncation metadata shared by the tool and versioned HTTP contracts."""
from pydantic import BaseModel, Field


class BoundedResult(BaseModel):
    truncated: bool | None = Field(None, exclude_if=lambda v: v is None)
    omitted: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)



def fit_turn(turn, fits, max_bytes):
    """Return the longest nonempty text prefix that fits the encoded response."""
    text = turn["content"]
    sample = {**turn, "truncated": True, "original_length": turn.get("original_length") or len(text)}
    low, high = 1, min(len(text), max_bytes)
    best = None
    while low <= high:
        length = (low + high) // 2
        candidate = {**sample, "content": text[:length]}
        if fits(candidate):
            best, low = candidate, length + 1
        else:
            high = length - 1
    return best
