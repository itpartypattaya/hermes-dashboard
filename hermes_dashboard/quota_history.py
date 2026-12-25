"""History of the subscription quota, and the question it answers: will it last until the reset.

The quota collector keeps only the latest reading. record() copies every new one to
cache/dashboard-quota-history.csv, forecast() draws a straight line through the
readings of the current window. It is the pace so far carried on, nothing more, so it
stays silent until the readings cover enough time to speak of a pace.
Stdlib only.
"""
from __future__ import annotations

import csv
import io
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import provider_status
from .common import atomic_write, cache_dir, parse_ts, primary_id, read_json
from .config import current

COLS = ["at", "key", "used", "reset_at"]
KEEP_S = 35 * 86400

# The build refreshes the quota on every run. A snapshot older than this was not
# refreshed by several builds in a row, so it no longer says anything about "now".
QUOTA_FRESH_S = 3 * 3600

# The provider's reset time shifts by seconds to minutes between readings of one window.
# The limit stays below the half hour between builds: a window nobody has used yet moves
# its reset along with the clock, and such readings must not add up to one window.
RESET_JITTER_S = 10 * 60

MIN_POINTS = 3


def _path() -> Path:
    return cache_dir() / "dashboard-quota-history.csv"


def _latest() -> tuple[str, dict | None]:
    """(the file it came from, the latest quota of the main provider): what Hermes told the build, or the file that
    providers.primary.quota_cache names, which a script of the owner may refresh more often."""
    cfg = current()
    pid, rel = primary_id(cfg), str(cfg.get("providers.primary.quota_cache") or "")
    found = [("cache/" + provider_status.FILE, e.get("snapshot")) for p, e in provider_status.known(cfg) if p == pid]
    found += [(rel, read_json(cfg.path_in_home(rel)))] if rel else []
    found = [(f, d) for f, d in found if isinstance(d, dict) and d.get("windows") and d.get("provider") in (None, pid)]
    return max(found, key=lambda x: parse_ts(x[1].get("fetched_at")) or 0, default=("", None))


def cached() -> dict | None:
    """The latest quota of the main provider, None when there is none or it is of another provider."""
    return _latest()[1]


def source() -> str:
    return _latest()[0]


def _snapshot() -> tuple[int | None, list[dict]] | None:
    """(when it was taken, its windows) as the collector left them, or None."""
    data = cached()
    if data is None:
        return None
    fetched = parse_ts(data.get("fetched_at"))
    keys = [str(w.get("key", "")) for w in data["windows"]]
    windows = []
    for key, w in zip(keys, data["windows"]):
        windows.append({
            "key": key, "label": str(w.get("label", "")),
            # Anthropic has a week for all models and one per model family; the collector calls each "weekly"
            "series": key if keys.count(key) == 1 else f"{key}:{w.get('upstream_label', '')}",
            "left": float(w.get("remaining_percent", 0)), "reset": parse_ts(w.get("reset_at"))})
    return (None if fetched is None else int(fetched)), windows


def _parse(line: str) -> tuple[int, str, float, int | None] | None:
    try:
        at, key, used, reset = next(csv.reader([line]))
        return int(parse_ts(at)), key, float(used), int(parse_ts(reset)) if reset else None
    except (csv.Error, StopIteration, TypeError, ValueError):   # TypeError: parse_ts() gave None
        return None


def _load() -> list[tuple] | None:
    """Rows (at, series, used, reset), oldest first; None = the file is there but cannot be read."""
    try:
        content = _path().read_text(encoding="utf-8-sig", errors="replace")
    except FileNotFoundError:
        return []
    except OSError:
        return None
    rows = sorted((r for r in map(_parse, content.splitlines()) if r), key=lambda r: r[0])
    # not one line is ours: saved by a spreadsheet with other separators or in another encoding
    if not rows and content.strip() and not content.startswith(",".join(COLS)):
        return None
    return rows


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def record() -> None:
    """Add the current snapshot to the history. Called once per build, after the collectors."""
    snap = _snapshot()
    if snap is None or snap[0] is None:
        return
    fetched, windows = snap
    old = _load()
    if old is None:
        print("[quota] the history of readings cannot be read and is left as it is", file=sys.stderr)
        return
    known = {(r[0], r[1]) for r in old}
    rows = old + [(fetched, w["series"], round(100 - w["left"], 1), w["reset"]) for w in windows
                  if (fetched, w["series"]) not in known]
    rows = [r for r in rows if r[0] >= time.time() - KEEP_S]
    if rows == old:
        return
    buf = io.StringIO()
    out = csv.writer(buf, lineterminator="\n")
    out.writerow(COLS)
    out.writerows((_iso(at), series, used, "" if reset is None else _iso(reset)) for at, series, used, reset in rows)
    try:
        atomic_write(_path(), buf.getvalue())
    except OSError as e:
        print(f"[quota] the history of readings was not saved ({type(e).__name__})", file=sys.stderr)


def _current_window(rows: list[tuple], w: dict, fetched: int) -> list[tuple[int, float]]:
    """(at, used) of the window the snapshot describes, the snapshot itself last."""
    points = [(at, used) for at, series, used, reset in rows
              if series == w["series"] and at < fetched
              and reset is not None and abs(reset - w["reset"]) <= RESET_JITTER_S]
    points.append((fetched, round(100 - w["left"], 1)))
    # the quota was given back before its time: what was used earlier no longer counts
    start = max((i for i in range(1, len(points)) if points[i][1] < points[i - 1][1]), default=0)
    return points[start:]


def forecast(now: float | None = None) -> list[dict] | None:
    """One item per window of the current snapshot, in its order. None = there is no snapshot.

    {"key", "label", "left": percent, "reset": epoch|None,
     "runs_out": epoch|None   when the quota ends if the pace holds, only if that is before the reset;
                              up to QUOTA_FRESH_S in the past when the snapshot is that old
     "enough": bool|None      lasts until the reset; None = no answer
     "since": epoch|None}     first reading of the current window; None = not looked at or not readable
    """
    now = time.time() if now is None else now
    snap = _snapshot()
    if snap is None:
        return None
    fetched, windows = snap
    fresh = fetched is not None and now - fetched <= QUOTA_FRESH_S
    rows = _load() if fresh else None
    items = []
    for w in windows:
        left, reset = w["left"], w["reset"]
        item = {"key": w["key"], "label": w["label"], "left": left, "reset": reset,
                "runs_out": None, "enough": None, "since": None}
        items.append(item)
        if not fresh or (reset is not None and reset <= now):
            continue
        if left <= 0:
            item["enough"] = False
            continue
        if reset is None or rows is None:
            continue
        points = _current_window(rows, w, fetched)
        (first_at, first_used), (last_at, last_used) = points[0], points[-1]
        item["since"] = first_at
        span = last_at - first_at
        if len(points) < MIN_POINTS or span < min(24 * 3600, max(3600, (reset - now) / 4)):
            continue
        grown = last_used - first_used
        end = last_at + left * span / grown if grown > 0 else None
        item["enough"] = end is None or end >= reset - RESET_JITTER_S
        if not item["enough"]:
            item["runs_out"] = end
    return items
