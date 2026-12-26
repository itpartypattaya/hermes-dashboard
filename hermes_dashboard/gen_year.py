"""The calendar of a year on the Cost tab: a cell is a day, its shade is how many answers the model gave on it.

Tokens and money cannot be drawn like this: Hermes books them on the day a chat began, and a chat of three weeks would be one
bright day. The times of the answers are kept by usage_history.py, also those of chats that are deleted since.
"""
from __future__ import annotations

import contextlib
from datetime import date, datetime, timedelta

from . import usage_history
from .common import connect_ro, esc, kept_columns, local_day, metrics, num, recall, today, tz
from .gen_cron import MONTHS
from .i18n import _, date_fmt, first_weekday

WEEKS = 53


def _counted() -> tuple[dict, date] | None:
    """({day: answers}, since when they are kept), counted once for all languages."""
    def count():
        db = connect_ro()
        if db is None:
            return None
        with contextlib.closing(db):
            sources, since = [usage_history.answers(db, "main")], None      # also when the history could not be written: the new days are here
            if kept_columns(db, "kept_answers"):
                sources.append("SELECT at FROM kept.kept_answers")
                since = db.execute("SELECT value FROM kept.kept_meta WHERE key = 'answers since'").fetchone()
            source = " UNION ".join(filter(None, sources))
            day = local_day("CAST(at AS INTEGER)")          # SQLite rounds the last moment of a day up to the next one
            days = {date.fromisoformat(d): n for d, n in db.execute(f"SELECT {day} d, count(*) FROM ({source}) GROUP BY d")} if source else {}
        return days, datetime.fromtimestamp(since[0], tz()).date() if since else today()
    return recall(("year",), count)


def _cuts(counts: list[int]) -> list[int]:
    """The most answers of the shades 1, 2 and 3: a quarter of the working days each. Equal steps would leave nearly all days in the
    palest shade beside one busy day. Days that are alike share a shade, so there can be fewer of them."""
    counts = sorted(counts)
    return sorted({counts[(len(counts) - 1) * q // 4] for q in (1, 2, 3)} - {counts[-1]})


def card() -> str:
    counted = _counted()
    if counted is None:
        return ""
    days, since = counted
    end = today()
    start = end - timedelta(days=(end.weekday() - first_weekday()) % 7 + 7 * (WEEKS - 1))
    seen = {d: n for d, n in days.items() if start <= d <= end}
    if not seen:
        return ""
    first, cuts = min(days), _cuts(list(seen.values()))

    # the busiest days are the brightest, however few shades there are
    names = ["a0"] + [f"a{1 + round(3 * i / len(cuts))}" for i in range(len(cuts) + 1)] if cuts else ["a0", "a4"]

    def shade(n: int) -> str:
        return names[sum(n > c for c in cuts) + 1 if n else 0]

    def told(d: date) -> str:
        return f'{date_fmt(d, "%d.%m.%Y")}: {num(seen.get(d, 0))}'
    cells, months, labelled = "", "", -9
    for i in range((end - start).days + 1):
        d = start + timedelta(days=i)
        cells += '<i class="no"></i>' if d < first else f'<i class="{shade(seen.get(d, 0))}" title="{esc(told(d))}"></i>'
        # a month is named over the week it begins in; the one the calendar opens in, only where there is room
        if d.day == 1 and i // 7 < WEEKS - 1 or i == 0 and d.day < 9:
            if i // 7 - labelled > 2:
                months += f'<b style="grid-column:{i // 7 + 1}">{esc(_(MONTHS[d.month - 1]))}</b>'
                labelled = i // 7
    week_names = [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")]
    week = "".join(f"<b>{esc(week_names[d]) if d in (0, 2, 4) else ''}</b>" for d in ((first_weekday() + i) % 7 for i in range(7)))

    top = max(seen.values())
    lows = [1] + [c + 1 for c in cuts]
    ranges = [num(a) if a == b else f"{num(a)}–{num(b)}" for a, b in zip(lows, cuts + [top])]
    legend = (f'<i><span class="dot no"></span>{esc(_("no data"))}</i>' if first > start else "") + '<i><span class="dot a0"></span>0</i>' + "".join(
        f'<i><span class="dot {name}"></span>{r}</i>' for name, r in zip(names[1:], ranges))

    per_month: dict[tuple, list] = {}
    for d in sorted(seen, reverse=True):
        per_month.setdefault((d.year, d.month), []).append(seen[d])
    table = "".join(f'<tr><td>{esc(_("{date} {year}").format(date=_(MONTHS[m - 1]), year=y))}</td><td>{num(sum(n))}</td><td>{len(n)}</td></tr>'
                    for (y, m), n in per_month.items())
    busiest = max(seen, key=lambda d: (seen[d], d))
    known = (end - max(first, start)).days + 1
    words = " ".join((
        _("Every step of the agent with a tool is a request, also in scheduled jobs and in the work of subagents. What the agent only read in groups is not counted, and neither are helper requests."),
        _("The first request here is of {d}.").format(d=date_fmt(first, "%d.%m.%Y")) if first > start else "",
        _("Chats deleted in Hermes before {d} are not counted.").format(d=date_fmt(since, "%d.%m.%Y"))))
    return (
        f'<div class="card full" id="year"><div class="uhead"><h3>{esc(_("The year by day"))}</h3><span class="pill p-avail">{esc(_("requests the model answered"))}</span></div>'
        f'<div class="yr"><div class="yrw" aria-hidden="true">{week}</div><div class="yrs"><div aria-hidden="true"><div class="yrm">{months}</div>'
        f'<div class="yrg">{cells}</div></div></div></div>'
        f'<div class="spleg">{legend}<b class="yrt">{esc(told(end))}</b></div>'
        + metrics([(_("Requests"), num(sum(seen.values()))), (_("Days with work"), _("{n} of {m}").format(n=len(seen), m=known)),
                   (_("Busiest day") + " · " + date_fmt(busiest), num(top))])
        + f'<details class="yrd"><summary>{esc(_("By month"))}</summary><table><tr><th>{esc(_("Month"))}</th><th>{esc(_("Requests"))}</th>'
        f'<th>{esc(_("Days with work"))}</th></tr>{table}</table></details>'
        f'<div class="algo">{esc(words)}</div></div>')
