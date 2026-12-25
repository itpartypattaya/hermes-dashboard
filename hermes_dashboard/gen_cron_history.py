"""Run history of cron: what cron/executions.db knows and jobs.json does not.

jobs.json keeps only the last run of a job. The ledger keeps every attempt, including the runs
that never started, but no more than the last 1000 finished ones for all jobs together: with a
job every minute that is a day or two, so the page prints the real start of the period and never
"over N days". Failures grouped by Hermes (cron_incidents, same file) live longer than the runs.

Error texts are not printed: for a refused delivery the text holds the address of the chat.
"""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timedelta

from .common import esc, home, metrics, parse_ts, tz
from .gen_cron import read_jobs, strip_name
from .gen_memory_map import pl
from .i18n import _, date_fmt
from .strip import day_strip

LEDGER_LIMIT = 1000          # MAX_TERMINAL_EXECUTIONS in the core's cron/executions.py
INCIDENT_DAYS = 30
ROWS = 8
STRIP_DAYS = 7

_MISSED_RE = re.compile(r"missed ×(\d+)")
# This gap was made up for by one later run (cron/missed_runs.py); the other kinds never ran.
_CAUGHT_UP = "collapsed into one catch-up run"
_ONE_OFF = "one-shot"        # and Hermes deletes the job itself, so jobs.json has no name for it


def when(epoch: float) -> str:
    return date_fmt(datetime.fromtimestamp(epoch, tz()), "%d.%m %H:%M")


def read_ledger() -> dict | None:
    """{"runs": [...], "incidents": [...]}, or None when there is no ledger to read."""
    path = home() / "cron" / "executions.db"
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        db.row_factory = sqlite3.Row
        have = {r[1] for r in db.execute("PRAGMA table_info(executions)")}
        extra = [c if c in have else f"NULL {c}" for c in ("delivery_outcome", "scheduled_instant")]
        runs = []
        for r in db.execute("SELECT job_id, status, claimed_at, CASE WHEN status='missed' THEN error END gap, "
                            + ", ".join(extra) + " FROM executions"):
            at = parse_ts(r["claimed_at"])
            if at is None:
                continue
            row = {"job": str(r["job_id"]), "status": r["status"], "at": at, "delivery": r["delivery_outcome"]}
            if r["status"] == "missed":
                gap = str(r["gap"] or "")
                n = _MISSED_RE.search(gap)
                row.update(count=int(n.group(1)) if n else 1, caught_up=_CAUGHT_UP in gap,
                           one_off=_ONE_OFF in gap, due=parse_ts(r["scheduled_instant"]))
            runs.append(row)
        incidents = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cron_incidents'").fetchone():
            for r in db.execute("SELECT job_id, state, failure_type, first_seen_at, last_seen_at FROM cron_incidents"):
                last = parse_ts(r["last_seen_at"])
                if last is not None:
                    incidents.append({"job": str(r["job_id"]), "state": r["state"], "type": r["failure_type"],
                                      "first": parse_ts(r["first_seen_at"]) or last, "last": last})
    except sqlite3.Error:
        return None
    finally:
        db.close()
    return {"runs": sorted(runs, key=lambda r: r["at"]), "incidents": sorted(incidents, key=lambda i: -i["last"])}


def _type_label(kind: str) -> str:
    return {"rate_limit": _("request limit or quota"), "timeout": _("ran out of time"), "auth": _("sign-in rejected"),
            "delivery": _("delivery"), "delivery_failed": _("the result did not reach the chat"),
            "config": _("settings"), "script": _("script"), "agent": _("model or provider")}.get(kind, _("other error"))


def _state(state: str) -> str:
    # "closed" is a person asking not to be told again; the job may be failing to this day
    text, cls = {"resolved": (_("over"), "p-ok"), "closed": (_("muted by hand"), "p-avail")}.get(
        state, (_("still going on"), "p-part"))
    return f'<span class="pill {cls}">{esc(text)}</span>'


def _strips(runs: list[dict], name, now: float) -> str:
    """The last days job by job: the ones with trouble first, then the busiest.

    A day before the first run of the ledger is unknown, not quiet: Hermes has already dropped its runs."""
    today = datetime.fromtimestamp(now, tz()).date()
    dates = [today - timedelta(days=back) for back in range(STRIP_DAYS - 1, -1, -1)]
    known_from = datetime.fromtimestamp(runs[0]["at"], tz()).date()
    per: dict[str, dict] = {}
    for r in runs:
        # a missed run is written down when the scheduler wakes up, not when it was due
        day = datetime.fromtimestamp(r.get("due") or r["at"], tz()).date()
        if day < dates[0] or r["status"] not in ("completed", "failed", "unknown", "missed") or r.get("caught_up"):
            continue
        cell = per.setdefault(r["job"], {}).setdefault(day, [0, 0])
        n = r.get("count", 1)
        cell[0] += n
        cell[1] += n if r["status"] != "completed" or r["delivery"] == "failed" else 0
    rows = []
    for jid, days in per.items():
        total, bad = (sum(c[k] for c in days.values()) for k in (0, 1))
        rows.append((-bad / total, -total, jid, days, total, bad))
    if not rows:
        return ""
    out, words, amber = "", _("runs {n}, with trouble {b}"), ' style="color:var(--amber)"'
    for _share, _busy, jid, days, total, bad in sorted(rows)[:ROWS]:
        cells = [None if day < known_from else
                 {"n": days.get(day, (0, 0))[0], "bad": days.get(day, (0, 0))[1],
                  "title": f'{date_fmt(day)}: ' + (words.format(n=days[day][0], b=days[day][1]) if day in days else _("no runs"))}
                 for day in dates]
        # never 100% beside a failure, never 0% beside a success
        pct = 100 if not bad else 0 if bad == total else min(99, max(1, round((total - bad) * 100 / total)))
        out += (f'<tr><td>{name(jid)}</td><td style="text-align:left">{day_strip(cells, words.format(n=total, b=bad))}</td>'
                f'<td>{total}</td><td><b{amber if bad else ""}>{pct}%</b></td></tr>')
    if len(rows) > ROWS:
        out += f'<tr><td class="muted" colspan="4">{_("…and {n} more").format(n=len(rows) - ROWS)}</td></tr>'
    return (f'<div class="tw" style="margin-top:14px"><table class="jtab"><tr><th>{_("Job")}</th>'
            f'<th style="text-align:left">{_("By day")}</th><th>{_("Runs")}</th>'
            f'<th>{_("In order")}</th></tr>{out}</table></div>')


def card(ledger: dict | None, now: float | None = None, skipped=()) -> str:
    """`skipped` (never_ran): a run the gateway refused is only there, the ledger has no row for it."""
    now = time.time() if now is None else now
    head = f'<div class="card full" id="cronruns" style="margin-top:15px"><div class="uhead"><h3>{_("Run history")}</h3>'
    if ledger is None:
        return (head + f'<span class="pill p-part">{_("no data")}</span></div><div class="algo">'
                + _("Skipped runs and past failures cannot be checked: cron/executions.db is missing or unreadable. "
                    "Hermes creates it with the first run; older versions do not have it.") + '</div></div>')
    names = {str(j.get("id")): strip_name(str(j.get("name") or j.get("id") or "?")) for j in read_jobs() or []}

    def name(jid: str) -> str:
        return esc(names[jid]) if jid in names else f'<span class="muted">{_("deleted job")} {esc(jid)}</span>'

    runs = ledger["runs"]
    if not runs:
        return head + f'<span class="pill p-avail">{_("empty")}</span></div><div class="algo">{_("Nothing has run yet.")}</div></div>'

    per: dict[str, dict] = {}
    total = dict.fromkeys(("done", "failed", "cut", "stopped", "skipped", "caught_up", "lost", "nowhere"), 0)

    def add(key: str, r: dict, n: int = 1) -> None:
        total[key] += n
        if key in ("failed", "cut", "skipped", "lost"):
            row = per.setdefault(r["job"], dict.fromkeys(("failed", "cut", "skipped", "lost"), 0))
            row[key] += n
            row["last"] = r["at"]            # runs are sorted by time

    for r in runs:
        if r["status"] == "missed":
            add("caught_up" if r["caught_up"] else "skipped", r, r["count"])
            continue
        key = {"completed": "done", "failed": "failed", "unknown": "cut", "cancelled": "stopped"}.get(r["status"])
        if key:
            add(key, r)
        if r["delivery"] == "failed":
            add("lost", r)
        elif r["delivery"] == "not_configured":
            total["nowhere"] += 1

    # one "missed" row stands for many runs, and none of them happened: those are counted apart below
    period = pl(sum(1 for r in runs if r["status"] != "missed"), _("{n} run|{n} runs")) + " · " + _("since {t}").format(t=when(runs[0]["at"]))
    out = (head + f'<span class="pill p-avail">{esc(period)}</span></div>'
           + metrics([(_("Completed"), total["done"]), (_("Failed or cut short"), total["failed"] + total["cut"]),
                      (_("Never ran"), total["skipped"]), (_("Not delivered"), total["lost"])]))
    out += _strips(runs, name, now)
    if per:
        rows = sorted(per.items(), key=lambda kv: -kv[1]["last"])
        out += f'<div class="cxpt" style="margin-top:16px">{_("Jobs with trouble in this period")}</div>'
        for jid, r in rows[:ROWS]:
            what = [f"{label}: {r[key]}" for key, label in (("failed", _("failed")), ("cut", _("cut short")),
                                                           ("skipped", _("never ran")), ("lost", _("not delivered"))) if r[key]]
            out += (f'<div class="evt"><span class="ets">{when(r["last"])}</span><span class="etx"><b>{name(jid)}</b> — '
                    f'{esc(", ".join(what))}</span></div>')
        if len(rows) > ROWS:
            out += f'<div class="evt"><span class="etx">{_("…and {n} more").format(n=len(rows) - ROWS)}</span></div>'
    old = [i for i in ledger["incidents"] if now - i["last"] < INCIDENT_DAYS * 86400]
    if old:
        out += (f'<div class="cxpt" style="margin-top:16px">{_("Failures over {n} days, grouped by Hermes").format(n=INCIDENT_DAYS)}</div>'
                + "".join(f'<div class="evt"><span class="ets">{when(i["last"])}</span><span class="etx"><b>{name(i["job"])}</b> — '
                          f'{esc(_type_label(i["type"]))} {_state(i["state"])}</span></div>' for i in old[:ROWS]))
        if len(old) > ROWS:
            out += f'<div class="evt"><span class="etx">{_("…and {n} more").format(n=len(old) - ROWS)}</span></div>'
    notes = []
    if not per and skipped:
        notes.append(_("Skipped and not in this history: {n}.").format(
            n=", ".join(esc(strip_name(s["name"])) for s in skipped if s["name"])))
    elif not per and total["done"]:
        notes.append(_("Every run of this period finished, and nothing was lost on the way to the chat."))
    if total["caught_up"]:
        notes.append(_("Late but made up for by one later run: {n}.").format(n=total["caught_up"]))
    if total["stopped"]:
        notes.append(_("Stopped on request: {n}; that is not a failure.").format(n=total["stopped"]))
    if total["nowhere"]:
        notes.append(_("Finished with no chat to send the result to: {n}.").format(n=total["nowhere"]))
    finished = sum(1 for r in runs if r["status"] not in ("claimed", "running"))
    if finished >= LEDGER_LIMIT:
        notes.append(_("Hermes keeps only the last {n} finished runs of all jobs, so with frequent jobs the period is short.").format(n=LEDGER_LIMIT))
    return out + (f'<div class="algo" style="margin-top:12px">{" ".join(notes)}</div>' if notes else "") + '</div>'


def never_ran(ledger: dict | None, jobs: list[dict] | None, since: float) -> list[dict]:
    """Skipped runs nothing has made up for: [{"name": None for a deleted one-off, "at", "due"}].

    A regular job that is not in the list was deleted by a person, or the list could not be read
    (the block says so itself): either way there is nothing to report about it."""
    jobs = jobs or []
    by_id = {str(j.get("id")): j for j in jobs}
    out: dict[str, dict] = {}
    for r in (ledger or {}).get("runs", []):
        if r["status"] != "missed" or r["caught_up"] or r["at"] < since:
            continue
        job = by_id.get(r["job"])
        if job is None and not r["one_off"]:
            continue
        if job is not None and (not job.get("enabled", True) or (parse_ts(job.get("last_run_at")) or 0) > r["at"]):
            continue
        out[r["job"]] = {"name": str(job.get("name") or r["job"]) if job else None, "at": r["at"], "due": r["due"]}
    for j in jobs:          # the scheduler fired, but the gateway did not take the run: no ledger row at all
        stamp = j.get("last_fire_error")
        at = parse_ts(stamp.get("at")) if isinstance(stamp, dict) else None
        if j.get("enabled", True) and at is not None and at >= since:
            out[str(j.get("id"))] = {"name": str(j.get("name") or j.get("id")), "at": at, "due": None}
    return sorted(out.values(), key=lambda x: -x["at"])
