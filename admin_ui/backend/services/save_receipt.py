"""Report only journal entries committed by the current settings request."""
from contextlib import contextmanager
from contextvars import ContextVar

_current = ContextVar("settings_save_receipt", default=None)


@contextmanager
def collect_receipt():
    receipt = {}
    token = _current.set(receipt)
    try:
        yield receipt
    finally:
        _current.reset(token)


def report_committed(revisions, entries, pending, group):
    receipt = _current.get()
    if receipt is None:
        return
    for entry in entries:
        target = entry["target"]
        revision = revisions[target]
        if revision in pending:
            receipt.setdefault("revisions", []).append({
                "rev": revision, "target": target, "group_id": group,
                "apply_plan": entry.get("apply_plan"),
            })


def report_unavailable():
    receipt = _current.get()
    if receipt is not None:
        receipt["history"] = "unavailable"


def attach_receipt(body, receipt):
    return {**body, "save_receipt": receipt} if receipt else body
