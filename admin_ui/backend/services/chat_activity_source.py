"""Private projections of ordinary call history, never a completeness producer.

Stored finished calls establish positive lower bounds only. CoverageProof is an
internal producer contract; no production producer exists yet and settings/UI
must not manufacture one from retained rows, file times or sequence numbers.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import math
from pathlib import Path
import re
import sqlite3
import time
from zoneinfo import ZoneInfo

from services import chat_alert_conditions as rules

UTC = timezone.utc
MAX_ROWS = 10000
MAX_PARTIES = 500


def _ref(key, kind, value):
    digest = hmac.new(key, (kind + "\0" + value).encode(), hashlib.sha256).digest()
    return "".join(chr(97 + (byte >> 4)) + chr(97 + (byte & 15)) for byte in digest)


@dataclass(frozen=True)
class HistorySnapshot:
    observed_at: float
    available: bool = False
    complete: bool = False  # bounded retained-row read, NOT historical coverage
    parties_complete: bool = False
    dataset: str = ""
    token: str = ""
    calls: tuple[rules.Call, ...] = ()


@dataclass(frozen=True)
class CoverageProof:
    """Trusted producer attestation bound to this exact read, not public input."""

    dataset: str
    snapshot_token: str
    observed_at: float
    intervals: tuple[tuple[float, float], ...]

    def __post_init__(self):
        if not math.isfinite(self.observed_at) or not 0 <= self.observed_at:
            raise ValueError("invalid coverage time")
        if len(self.intervals) > 128:
            raise ValueError("too many intervals")
        for start, end in self.intervals:
            if (
                not all(math.isfinite(x) and x >= 0 for x in (start, end))
                or start > end
            ):
                raise ValueError("invalid coverage interval")


def _identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9() .-]{3,64}", value):
        return None
    digits = re.sub(r"[^0-9]", "", value)
    return digits if 3 <= len(digits) <= 15 and set(digits) != {"0"} else None


def _stamp(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None or dt.utcoffset() is None:
            return None
        result = dt.timestamp()
        return result if math.isfinite(result) and result >= 0 else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _fingerprint(path):
    """Stat regular files only, including the WAL; never read arbitrary files."""
    state = []
    for item in (path, Path(str(path) + "-wal")):
        if item.is_symlink():
            raise OSError("symlink")
        try:
            stat = item.stat()
        except FileNotFoundError:
            state.append(None)
            continue
        import stat as stat_module

        if not stat_module.S_ISREG(stat.st_mode):
            raise OSError("nonregular source")
        state.append(
            (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        )
    return tuple(state)


def read_history(path, *, now, key, max_rows=MAX_ROWS):
    """Read only bounded metadata; no identity, transcript or event payload survives."""
    empty = HistorySnapshot(observed_at=now)
    path = Path(path)
    if not isinstance(max_rows, int) or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError("invalid read limit")
    if not math.isfinite(now) or now < 0 or len(key) < 32:
        raise ValueError("invalid private projection context")
    try:
        before = _fingerprint(path)
        if before[0] is None:
            return empty
        dataset = _ref(key, "dataset", repr(before[0][:2]))[:32]
        db = sqlite3.connect(
            path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15
        )
        try:
            db.execute("PRAGMA query_only=ON")
            deadline = time.monotonic() + 0.3
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            db.execute("BEGIN")
            from src.core.call_history import ordinary_call_predicate

            predicate = ordinary_call_predicate(db)
            # CASE bounds values before crossing the SQLite/Python boundary.
            rows = db.execute(
                f"""SELECT
                CASE WHEN typeof(call_id)='text' AND length(call_id) BETWEEN 1 AND 256 THEN call_id END,
                CASE WHEN typeof(start_time)='text' AND length(start_time)<=64 THEN start_time END,
                CASE WHEN typeof(caller_number)='text' AND length(caller_number)<=64 THEN caller_number END
                FROM call_records WHERE {predicate}
                ORDER BY start_time DESC,id LIMIT ?""",
                (max_rows + 1,),
            ).fetchall()
        finally:
            db.close()
        after = _fingerprint(path)
        if before[0][:2] != after[0][:2]:
            return empty
        complete = len(rows) <= max_rows and before == after
        parties_complete = True
        retained = {}
        conflicts = set()
        token = hmac.new(
            key, repr((dataset, before, after, rows)).encode(), hashlib.sha256
        ).hexdigest()
        for native_id, raw_at, caller in rows[:max_rows]:
            at = _stamp(raw_at)
            if native_id is None or at is None or at > now:
                complete = False
                continue
            ident = "call:" + dataset + ":" + _ref(key, "call", native_id)
            normalized = _identity(caller)
            party = (
                "party:" + dataset + ":" + _ref(key, "party", normalized)
                if normalized
                else None
            )
            parties_complete &= party is not None
            signature = at, party
            if ident in retained and retained[ident] != signature:
                conflicts.add(ident)
                complete = False
            retained[ident] = signature
        calls = tuple(
            rules.Call(
                id=ident,
                at=at,
                party=party,
                stage="recorded_call",
                outcome="unknown",
                verified=True,
            )
            for ident, (at, party) in sorted(retained.items())
            if ident not in conflicts
        )
        return HistorySnapshot(
            now, True, complete, parties_complete, dataset, token, calls
        )
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return empty


def _covered(snapshot, proof, intervals, now, thresholds):
    if (
        not snapshot.available
        or not snapshot.complete
        or proof is None
        or proof.dataset != snapshot.dataset
        or proof.snapshot_token != snapshot.token
        or not 0 <= now - snapshot.observed_at <= thresholds.freshness
        or not 0 <= now - proof.observed_at <= thresholds.freshness
    ):
        return False
    merged = []
    for start, end in sorted(proof.intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return all(
        any(a <= start and end <= b for a, b in merged) for start, end in intervals
    )


def repeat_evidence(
    snapshot, *, now, thresholds=None, coverage=None, previous_parties=()
):
    thresholds = thresholds or rules.Thresholds()
    if (
        not snapshot.available
        or not 0 <= now - snapshot.observed_at <= thresholds.freshness
    ):
        return ()
    start = now - thresholds.repeat_window
    complete = snapshot.parties_complete and _covered(
        snapshot, coverage, [(start, now)], now, thresholds
    )
    grouped = {}
    for call in snapshot.calls:
        if call.party is not None and start <= call.at <= now:
            grouped.setdefault(call.party, []).append(call)
    if complete:
        prefix = "party:" + snapshot.dataset + ":"
        for party in previous_parties:
            if (
                isinstance(party, str)
                and party.startswith(prefix)
                and re.fullmatch(r"[a-p]{64}", party[len(prefix) :])
            ):
                grouped.setdefault(party, [])
    if len(grouped) > MAX_PARTIES:
        return ()
    return tuple(
        rules.Activity(
            subject=party,
            observed_at=snapshot.observed_at,
            known=True,
            mode="repeat",
            calls=tuple(calls),
            period_start=start,
            counts_complete=complete,
        )
        for party, calls in sorted(grouped.items())
        if complete or len(calls) >= thresholds.repeat_count
    )


def _civil(naive, zone):
    candidates = set()
    for fold in (0, 1):
        aware = naive.replace(tzinfo=zone, fold=fold)
        stamp = aware.timestamp()
        if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == naive:
            candidates.add(stamp)
    if len(candidates) != 1:
        return None
    return next(iter(candidates))


def comparable_hours(now, zone, samples=7):
    """Last closed local hour and preceding civil-day peers; no DST substitution."""
    if not 3 <= samples <= 30:
        return None
    zone = zone or ZoneInfo("UTC")
    try:
        current = datetime.fromtimestamp(now, zone).replace(
            tzinfo=None, minute=0, second=0, microsecond=0
        ) - timedelta(hours=1)
        windows = []
        offsets = set()
        for day in range(samples + 1):
            civil = current - timedelta(days=day)
            start, end = _civil(civil, zone), _civil(civil + timedelta(hours=1), zone)
            if start is None or end is None or end - start != 3600:
                return None
            offsets.update(
                (
                    datetime.fromtimestamp(start, zone).utcoffset(),
                    datetime.fromtimestamp(end, zone).utcoffset(),
                )
            )
            windows.append((start, end))
        if len(offsets) != 1:
            return None
        return windows[0], tuple(windows[1:])
    except (OverflowError, ValueError, OSError):
        return None


def volume_evidence(snapshot, *, now, zone=None, thresholds=None, coverage=None):
    thresholds = thresholds or rules.Thresholds()
    if zone is None:
        from api.calls import _get_server_timezone

        zone = _get_server_timezone()
    windows = comparable_hours(now, zone, thresholds.baseline_samples)
    if windows is None:
        return None
    current, baseline = windows
    if not _covered(snapshot, coverage, [current, *baseline], now, thresholds):
        return None

    def rows(window):
        return tuple(
            call for call in snapshot.calls if window[0] <= call.at < window[1]
        )

    return rules.Activity(
        subject="volume:"
        + snapshot.dataset
        + ":"
        + _ref(snapshot.dataset.encode(), "zone", str(zone))[:32],
        observed_at=snapshot.observed_at,
        known=True,
        mode="volume",
        calls=rows(current),
        baseline=tuple(len(rows(window)) for window in baseline),
        comparable=True,
        counts_complete=True,
        period_start=current[0],
    )


def saved_volume_evidence(path, *, now, key, zone=None, thresholds=None):
    """Prospective SAVE-receipt aggregate, never event-time completeness proof."""
    from src.core import activity_history

    if zone is None:
        from api.calls import _get_server_timezone

        zone = _get_server_timezone()
    thresholds = thresholds or rules.Thresholds()
    windows = comparable_hours(now, zone, thresholds.baseline_samples)
    if windows is None:
        return None
    snapshot = activity_history.read(path, now=now)
    if not snapshot.known:
        return None
    current, baseline = windows
    counts = [
        activity_history.count(snapshot, *window) for window in (current, *baseline)
    ]
    if any(count is None for count in counts):
        return None
    subject = (
        "volume:"
        + _ref(key, "saved-dataset", snapshot.dataset)[:32]
        + ":"
        + _ref(key, "zone", str(zone))[:32]
    )
    return rules.Activity(
        subject=subject,
        observed_at=now,
        known=True,
        mode="volume",
        basis="save_receipt",
        saved_count=counts[0],
        calls=(),
        baseline=tuple(counts[1:]),
        comparable=True,
        counts_complete=True,
        period_start=current[0],
    )
