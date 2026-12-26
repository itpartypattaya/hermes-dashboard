#!/usr/bin/env python3
"""Subscription quota of the main model: a file for the dashboard and an alert for a cron job.

  --write-cache  (default) writes cache/codex_quota.json. Fail-open: without an answer the old file is left untouched.
  --alert        prints a warning ONLY when the remainder of the "long" window is below the threshold (env
      HERMES_DASHBOARD_QUOTA_ALERT_PCT, default 15), otherwise {"wakeAgent": false} so a no_agent cron stays silent.
      Which window is guarded — see pick_guard_window: never look for 'weekly' strictly, upstream does not always return it.

The build does not need this script, it asks through provider_status itself. The path and both modes are written down in
crontabs, so they stay. Run it by file path with any Python >= 3.9; the numbers come from `hermes usage --json`.
Env: HERMES_HOME, HERMES_DASHBOARD_PROVIDER (default openai-codex), HERMES_DASHBOARD_QUOTA_CACHE,
HERMES_DASHBOARD_TZ_OFFSET_H for the human reset label (default: the time zone of dashboard.json).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if not __package__:                             # started by file path: the engine is two folders up
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from hermes_dashboard import provider_status
from hermes_dashboard.common import fill_zone
from hermes_dashboard.config import Config, load_config, set_current

HOME = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
# where the page looks for it: providers.primary.quota_cache
CACHE = HOME / os.path.expanduser(os.environ.get("HERMES_DASHBOARD_QUOTA_CACHE") or "cache/codex_quota.json")
PROVIDER = os.environ.get("HERMES_DASHBOARD_PROVIDER") or "openai-codex"


def _say(why: str) -> None:
    """Why the page keeps showing the previous snapshot. stderr: stdout belongs to --alert."""
    print(f"[codex_quota] no new quota snapshot: {why}", file=sys.stderr)


def _snapshot() -> dict | None:
    try:
        cfg = load_config()
    except SystemExit as e:                     # an alert must not die of a typo in dashboard.json
        _say(str(e))
        cfg = Config({})
    set_current(cfg)
    fill_zone(cfg)
    cli = provider_status.command(cfg)
    if not cli:
        _say("no hermes command found; name it in paths.hermes_cli")
        return None
    found, why = provider_status.ask_usage(cfg, cli, PROVIDER)
    if found and found["windows"]:
        return found
    _say(why or found["unavailable"] or "Hermes returned no limits")
    return None


def pick_guard_window(windows: list) -> dict | None:
    """The window the alert watches: the one that will NOT reset for the longest.

    The alert used to look strictly for key == 'weekly'. It turned out upstream
    returns a single 'Session' window (weekly reset) — there is no 'weekly' at
    all, so the alert silently returned "no need to wake" on EVERY run (every 6
    hours, last_status=ok). That is exactly why no warning preceded a quota
    lockout.

    Now: take weekly if present; otherwise the window with the farthest reset
    (that is the one the quota actually runs out on). With no reset_at at all —
    the window with the smallest remainder, so the alert is not lost in that case
    either.
    """
    windows = [w for w in (windows or []) if w.get("remaining_percent") is not None]
    if not windows:
        return None
    weekly = next((w for w in windows if w.get("key") == "weekly"), None)
    if weekly:
        return weekly
    dated = [w for w in windows if w.get("reset_in_h") is not None]
    if dated:
        return max(dated, key=lambda w: w["reset_in_h"])
    return min(windows, key=lambda w: w["remaining_percent"])


def _write_cache() -> int:
    data = _snapshot()
    if data is not None:                        # fail-open: a failure does not overwrite the previous file
        provider_status.write_quota(CACHE, data)
    return 0


def _alert() -> int:
    threshold = float(os.environ.get("HERMES_DASHBOARD_QUOTA_ALERT_PCT", "15"))
    data = _snapshot()
    if data is None:
        print('{"wakeAgent": false}')       # transient error — do not wake
        return 0
    guard = pick_guard_window(data["windows"])
    if guard is None or guard["remaining_percent"] > threshold:
        print('{"wakeAgent": false}')
        return 0
    reset = guard.get("reset_local") or "?"
    shift = os.environ.get("HERMES_DASHBOARD_TZ_OFFSET_H")
    if shift and guard.get("reset_at"):
        reset = datetime.fromisoformat(guard["reset_at"]).astimezone(timezone(timedelta(hours=int(shift)))).strftime("%d.%m %H:%M")
    label = guard.get("label") or guard.get("key") or "quota"
    print(
        f"⚠️ Subscription quota almost exhausted ({label}): {guard['remaining_percent']:.0f}% left. "
        f"Resets {reset}. Answers will soon go to the paid fallback — consider pausing heavy tasks."
    )
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):      # the warning starts with a sign that a Windows console code page has not
        sys.stdout.reconfigure(encoding="utf-8")
    mode = sys.argv[1] if len(sys.argv) > 1 else "--write-cache"
    if mode == "--alert":
        return _alert()
    return _write_cache()


if __name__ == "__main__":
    raise SystemExit(main())
