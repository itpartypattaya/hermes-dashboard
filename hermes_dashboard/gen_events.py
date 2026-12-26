"""«Important events» — a curated feed, not a raw log.

Sources (all already exist, nothing invented):
  • cron/jobs.json — jobs that failed or whose result was not delivered (red) + the last dreaming ok (green);
  • state.db      — forced fallback sessions over 7 days (amber: primary was down);
  • git-autosync.log — last sync run (blue);
  • git (config repo) — last deploy/commit (blue).
Sorted by time, max 8 rows; without incidents the first row is a green "no incidents".
"""
from __future__ import annotations

import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone

from .common import (connect_ro, duration, esc, fallback, home, paid_label, parse_ts, primary, reserves_stated, tz, tz_label,
                     usage_from)
from .config import current
from .gen_cron import failed_status, job_problems, overdue, read_jobs, strip_name, undelivered_text
from .i18n import _, date_fmt

MAX_EVENTS = 8


def ev(epoch: float, color: str, html: str) -> dict:
    return {"t": epoch, "color": color, "html": html}


def cron_events(jobs: list[dict]) -> list[dict]:
    out: list[dict] = []
    dream_id = str(current().get("cron.dream_job_id", "") or "")
    for j in jobs:
        problems, epoch = job_problems(j), parse_ts(j.get("last_run_at"))
        if epoch is None:
            continue
        name = esc(j.get("name", j.get("id", "?")))
        if "failed" in problems:
            err = str(j.get("last_error") or "")[:120]
            out.append(ev(epoch, "var(--no)",
                          _("Cron <b>{n}</b> finished with status <b>{s}</b>").format(n=name, s=esc(failed_status(j)))
                          + ((" — " + esc(err)) if err else "")))
        elif problems.get("undelivered") in ("last", "queued"):    # "earlier" has no time of its own
            out.append(ev(epoch, "var(--no)",
                          _("Cron <b>{n}</b>: {what}").format(n=name, what=esc(undelivered_text(problems["undelivered"])))))
        elif dream_id and j.get("id") == dream_id and j.get("enabled", True) and j.get("last_status") == "ok":
            out.append(ev(epoch, "var(--ok)", _("Nightly memory consolidation (<b>dreaming</b>) — ok")))
    return out


def overdue_events(jobs: list[dict]) -> list[dict]:
    """Jobs that should have run and did not, as one row: a stopped scheduler is one event, not twenty."""
    late = sorted(((s, str(j.get("name") or j.get("id", "?"))) for j in jobs for s in [overdue(j)] if s is not None),
                  reverse=True)
    if not late:
        return []
    names = ", ".join(n for _s, n in late[:3]) + ("…" if len(late) > 3 else "")
    msg = (_("Cron <b>{n}</b> is overdue by {t}").format(n=esc(names), t=duration(late[0][0])) if len(late) == 1 else
           _("<b>{c}</b> cron jobs are overdue, the longest by {t} — is the scheduler running? {n}").format(
               c=len(late), t=duration(late[0][0]), n=esc(names)))
    return [ev(time.time(), "var(--no)", msg)]


def fallback_events() -> list[dict]:
    out: list[dict] = []
    db = connect_ro()
    if db is None:
        return out
    try:
        with db:
            rows = db.execute(
                "SELECT last_seen, billing_provider, model, base_url FROM " + usage_from(helpers=False) + " WHERE " + fallback() +
                " AND last_seen >= strftime('%s','now','-7 days') ORDER BY last_seen DESC LIMIT 4"
            ).fetchall()
    except sqlite3.Error:
        return out
    finally:
        db.close()
    prim = primary()["label"]
    # that a reserve is paid is said only by dashboard.json
    said = (_("{p} was unavailable — a session went to the paid fallback <b>{f}</b>") if reserves_stated() else
            _("{p} did not answer — a session went to the reserve model <b>{f}</b>"))
    for seen, prov, model, url in rows:
        out.append(ev(float(seen), "var(--part)",
                      said.format(p=esc(prim), f=esc(paid_label(prov, model, url=url)))))
    return out


def autosync_event() -> list[dict]:
    log = home() / "git-autosync.log"
    if not log.is_file():
        return []
    ts_re = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)Z?\s+(.*)")
    last = None
    try:
        with log.open(encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                m = ts_re.match(line)
                if m and re.search(r"push: ok|commit:|PR|no-op|memory:", m.group(2)):
                    last = m
    except OSError:
        return []
    if not last:
        return []
    try:
        epoch = datetime.strptime(last.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return []
    return [ev(epoch, "var(--avail)", _("Config autosync: <b>{m}</b>").format(m=esc(last.group(2).strip()[:110])))]


def deploy_event() -> list[dict]:
    try:
        out = subprocess.run(["git", "-C", str(home()), "log", "-1", "--format=%ct\t%s"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        epoch_s, subj = out.split("\t", 1)
        return [ev(float(epoch_s), "var(--avail)", _("Config deploy: <b>{s}</b>").format(s=esc(subj[:90])))]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def skipped_events(skipped) -> list[dict]:
    return [ev(s["at"], "var(--part)", _("Cron <b>{n}</b> skipped its run").format(n=esc(strip_name(s["name"]))) if s["name"]
               else _("<b>A one-off job never ran</b>")) for s in skipped]


def build(skipped=()) -> str:
    """`skipped`: runs that never happened (gen_cron_history.never_ran); None = nobody knows."""
    jobs = read_jobs()
    events = overdue_events(jobs or []) + cron_events(jobs or []) + skipped_events(skipped or []) + fallback_events()
    if not current().data:              # a config repository with an autosync is a habit of servers, not of Hermes
        events += autosync_event() + deploy_event()
    if not events:
        return ""
    events.sort(key=lambda e: e["t"], reverse=True)
    events = events[:MAX_EVENTS]
    # an older undelivered result has no time to stand at in the feed, but it is not "nominal" either
    calm = jobs is not None and skipped is not None and not skipped and not any(job_problems(j) for j in jobs)
    has_incident = any(e["color"] in ("var(--no)", "var(--part)") for e in events)
    rows = ""
    if calm and not has_incident:
        rows += ('<div class="evt"><span class="edot" style="background:var(--ok)"></span>'
                 f'<span class="ets">{_("now")}</span>'
                 f'<span class="etx"><b>{_("No incidents")}</b> — {_("cron, sync and providers are nominal")}</span></div>')
    for e in events:
        when = date_fmt(datetime.fromtimestamp(e["t"], tz()), "%d.%m %H:%M")
        rows += (f'<div class="evt"><span class="edot" style="background:{e["color"]}"></span>'
                 f'<span class="ets">{when}</span><span class="etx">{e["html"]}</span></div>')
    return (
        f'<div class="sec" id="events"><div class="sec-h"><h2>{_("Important events")}</h2>'
        f'<span class="ln"></span><span class="note">{_("cron · fallback · sync · time")} {esc(tz_label())}</span></div>'
        f'<div class="card full">{rows}'
        f'<div class="algo">{_("Curated feed: cron failures and forced paid fallbacks are incidents; sync and deploy are the config life-cycle. Full logs live on the server.")}</div>'
        '</div></div>'
    )
