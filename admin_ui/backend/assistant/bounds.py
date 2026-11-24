"""Explicit truncation metadata shared by the tool and versioned HTTP contracts."""
from pydantic import BaseModel, Field


class BoundedResult(BaseModel):
    truncated: bool | None = Field(None, exclude_if=lambda v: v is None)
    omitted: int | None = Field(None, ge=0, exclude_if=lambda v: v is None)
