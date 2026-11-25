"""Perform a single bounded request received on standard input."""
import json
import sys

from .ops import INPUT_LIMIT, OperationError, dispatch
from .action_evidence import CHECKED_VERSION, DISPLAY_VERSION


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError()
    return result


def main():
    code = 0
    try:
        raw = sys.stdin.buffer.read(INPUT_LIMIT + 1)
        if len(raw) > INPUT_LIMIT:
            raise OperationError("invalid_request")
        try:
            req = json.loads(raw, object_pairs_hook=unique)
        except (ValueError, UnicodeError, RecursionError):
            raise OperationError("invalid_request") from None
        result = {"ok": True, "result": dispatch(req)}
    except OperationError as exc:
        result = {"ok": False, "error": str(exc)}
        version = getattr(exc, "observed_version", None)
        if isinstance(version, str) and DISPLAY_VERSION.fullmatch(version):
            result.update(observed_version=version, checked_on=CHECKED_VERSION)
        if exc.written_sha256 is not None:
            result["written_sha256"] = exc.written_sha256
    except Exception:
        result, code = {"ok": False, "error": "internal_error"}, 1
    print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
