"""The period the reader chooses on the Cost tab: 7 days, 30 days, all time.

The build draws every card for each of them and the page shows one: it is a file, there is nobody to ask for another. So a card
is made by a function of `days` (0 = all time), and per() puts the three results side by side.
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime

from .common import active, esc, recall, scalar, sessions_from, tz, usage_from
from .i18n import _, date_fmt

PERIODS = (7, 30, 0)
CHOSEN = 30             # until the reader chooses


def ago(days: int) -> str:
    """The modifier of strftime() a window begins with."""
    return f"-{days or 36500} days"


def first_day() -> date | None:
    """Since when there is anything to count. None: nobody has asked a model anything yet."""
    at = _first()
    return None if at is None else datetime.fromtimestamp(at, tz()).date()


def _first() -> float | None:
    return recall(("first",), lambda: scalar(
        f"SELECT min(t) FROM (SELECT min(started_at) t FROM {usage_from()} WHERE {active()} AND started_at > 0 "
        f"UNION ALL SELECT min(started_at) FROM {sessions_from()} WHERE {active()} AND started_at > 0)"))


def _since(days: int) -> str:
    """The date the data of this period begins with, where that is not what its name says."""
    at = _first()
    if at is None or days and at <= time.time() - days * 86400:
        return ""
    return date_fmt(first_day(), "%d.%m" if days else "%d.%m.%Y")


def name(days: int) -> str:
    """For a heading: "30 days", "all time, since 18.03.2026"."""
    if days:
        return _("7 days") if days == 7 else _("30 days")
    since = _since(0)
    return _("all time, since {d}").format(d=since) if since else _("all time")


def over(days: int) -> str:
    """For the middle of a sentence: "of 20 requests over 30 days"."""
    if days:
        return _("over 7 days") if days == 7 else _("over 30 days")
    since = _since(0)
    return _("since {t}").format(t=since) if since else _("over all time")


def each(section: str, make) -> dict:
    """{days: make(days)}. What fails for one period costs that period, None, and a line in the log: all time meets records of every
    age. When all of them fail the section has failed, and the build says so as it does for any other."""
    out, last = {}, None
    for days in PERIODS:
        try:
            out[days] = make(days)
        except Exception as e:                  # noqa: BLE001 — as broad as build._safe(), for the same reason
            out[days], last = None, e
            print(f"[section] {section}, period {days or 'all time'} failed: {type(e).__name__}: {e}", file=sys.stderr)
    if last is not None and not any(v is not None for v in out.values()):
        raise last
    return out


def failed(days: int) -> str:
    return (f'<div class="card full"><div class="cxpt">{esc(name(days))}</div><div class="algo">'
            + esc(_("This period could not be counted; the log of the build says why.")) + "</div></div>")


def per(card) -> str:
    """`card(days)` for every period; the comment closes the wrapper for whoever has to find its end."""
    first = [CHOSEN] + [d for d in PERIODS if d != CHOSEN]
    return "".join(f'<div class="per" data-p="{d}">{card(d)}</div><!--per-->' for d in first)


def switch() -> str:
    """The choice itself. A period with less data than its name promises says so here, for all the cards under it."""
    words = {7: _("7 days"), 30: _("30 days"), 0: _("All time")}
    buttons = ""
    for d in PERIODS:
        since = _since(d)
        buttons += (f'<button type="button" data-period="{d}" aria-pressed="{"true" if d == CHOSEN else "false"}">{esc(words[d])}'
                    + (f' <small>{esc(_("since {t}").format(t=since))}</small>' if since else "") + "</button>")
    return f'<div class="pers" role="group" aria-label="{esc(_("Period"))}">{buttons}</div>'
