"""SVG day timeline from cron/jobs.json + the system crontab, plus the cron
efficiency panel, the "cron by API cost" card and per-job token telemetry.

Hermes-cron matches expressions in the agent timezone (config.yaml), the system
crontab in the host TZ — assumed the same (dashboard.json timezone), so both
groups share one axis. System jobs are read from the real `crontab -l`.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing

from .common import (active, db_path, duration, esc, fmt_tok, is_free_row, jobs_path, paid, parse_ts, primary, primary_id, recorded_id, reserves, reserves_stated,
                     sec, usage_from)
from .config import current
from .i18n import _, lang, pl

LB_CLASS = {"lime": "lb", "cy": "lbc", "am": "lba", "n": "lbd"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _cats():
    return current().get("cron.categories", []) or []


def categorize(name: str) -> tuple[str, str]:
    """(key, css class) by keyword; default category otherwise."""
    n = (name or "").lower()
    for c in _cats():
        if any(k.lower() in n for k in c.get("keywords", [])):
            return str(c.get("key", "other")), str(c.get("class", "lime"))
    return "other", str(current().get("cron.default_category.class", "lime"))


def strip_name(name: str) -> str:
    s = name or ""
    for pref in current().get("cron.name_strip_prefixes", []) or []:
        if s.startswith(pref):
            s = s[len(pref):].lstrip(" :—-")
    s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
    return s or (name or "?")


def dow_label(dow: str) -> str:
    dow = (dow or "*").strip()
    if dow == "*":
        return _("daily")
    if not re.fullmatch(r"[0-7](-[0-7])?(,[0-7](-[0-7])?)*", dow):
        return dow
    days = set()
    for first, _sep, last in (part.partition("-") for part in dow.split(",")):
        days |= {d % 7 for d in range(int(first), int(last or first) + 1)}      # 0 and 7 are both Sunday
    if days == {1, 2, 3, 4, 5}:
        return _("weekdays")
    names = [_("Sun"), _("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat")]
    return ", ".join(names[d] for d in sorted(days, key=lambda d: (d - 1) % 7)) if days else dow


def sched_label(dom: str, mon: str, dow: str) -> str:
    dom = (dom or "*").strip()
    if dom != "*":
        lbl = _("day {d}").format(d=dom)
        mon = (mon or "*").strip()
        if mon != "*":
            try:
                lbl += f" · {_(MONTHS[int(mon) - 1])}"
            except (ValueError, IndexError):
                lbl += f" · {mon}"
        return lbl
    return dow_label(dow)


def parse_cron(expr: str):
    parts = (expr or "").split()
    if len(parts) < 5:
        return None
    mn, hr, dom, mon, dow = parts[:5]
    if not re.fullmatch(r"\d{1,2}", hr) or not re.fullmatch(r"\d{1,2}", mn):
        return None
    return int(mn), int(hr), dom, mon, dow


def freq_label(expr: str) -> str:
    parts = (expr or "").split()
    if len(parts) < 5:
        return expr
    mn, hr, dom, mon, dow = parts[:5]
    exact = re.fullmatch(r"\d{1,2}", mn)
    if exact and re.fullmatch(r"\d{1,2}(,\d{1,2})+", hr):
        return f"{sched_label(dom, mon, dow)} " + ", ".join(f"{int(h):02d}:{int(mn):02d}" for h in hr.split(","))
    if (dom, mon, dow) != ("*", "*", "*"):
        return expr                       # "every 15 min" for a job of the weekdays would be half the truth
    m = re.fullmatch(r"\*/(\d+)", mn)
    if m and hr == "*":
        return _("every {n} min").format(n=m.group(1))
    if mn == "*" and hr == "*":
        return _("every minute")
    if exact and hr == "*":
        return _("every hour at :{m}").format(m=f"{int(mn):02d}")
    hm = re.fullmatch(r"\*/(\d+)", hr)
    if hm and exact:
        return _("every {n} h").format(n=hm.group(1))
    return expr


def _sources() -> str:
    return "jobs.json" if current().data else "jobs.json + crontab"


def load_system_jobs():
    if current().data:          # inside Hermes the crontab is not ours to read
        return [], []
    try:
        txt = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return [], []
    cfg = current()
    labels = cfg.get("cron.system_jobs", []) or []
    sys_cls = str(cfg.get("cron.system_category.class", "n"))
    plotted, background = [], []
    for line in txt.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" in line.split()[0]:
            continue
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        expr, cmd = " ".join(parts[:5]), parts[5]
        hit = next((cfg.text(s.get("label", s.get("match")), lang()) for s in labels if s.get("match") and s["match"] in cmd), None)
        if not hit:
            continue
        pc = parse_cron(expr)
        if pc:
            mn, hr, dom, mon, dow = pc
            plotted.append({"min": mn, "hour": hr, "dow": sched_label(dom, mon, dow), "name": hit,
                            "cls": sys_cls, "no_agent": True, "precheck": False})
        else:
            background.append(f"{hit.lower()} {freq_label(expr)}")
    return plotted, background


def load_jobs():
    out, background = [], []
    for j in read_jobs() or []:
        if not j.get("enabled", True):
            continue
        sch = j.get("schedule") or {}
        kind = sch.get("kind")
        short = strip_name(j.get("name", ""))
        if kind == "interval":
            background.append(f"{short.lower()} " + _("every {n} min").format(n=sch.get("minutes", "?")))
            continue
        if kind != "cron":
            continue
        pc = parse_cron(sch.get("expr", ""))
        if not pc:
            background.append(f"{short.lower()} {freq_label(sch.get('expr', ''))}")
            continue
        mn, hr, dom, mon, dow = pc
        _k, cls = categorize(j.get("name"))
        out.append({"min": mn, "hour": hr, "dow": sched_label(dom, mon, dow), "name": short, "cls": cls,
                    "no_agent": bool(j.get("no_agent")), "precheck": bool(j.get("script"))})
    sys_jobs, sys_bg = load_system_jobs()
    return out + sys_jobs, background + sys_bg


def _field_count(f: str, lo: int, hi: int) -> int:
    f = (f or "*").strip()
    if f == "*":
        return hi - lo + 1
    m = re.fullmatch(r"\*/(\d+)", f)
    if m:
        return (hi - lo) // int(m.group(1)) + 1
    n = 0
    for tok in f.split(","):
        r = re.fullmatch(r"(\d+)-(\d+)(?:/(\d+))?", tok)
        if r:
            n += (int(r.group(2)) - int(r.group(1))) // int(r.group(3) or 1) + 1
        elif tok.isdigit():
            n += 1
    return max(n, 1)


def weekly_ticks(expr: str) -> float:
    parts = (expr or "").split()
    if len(parts) < 5:
        return 0.0
    mn, hr, dom, _mon, dow = parts[:5]
    # Hermes takes names of weekdays too; Sunday closes a range (FRI-SUN) as 7
    dow = re.sub(r"-SUN", "-7", dow, flags=re.IGNORECASE)
    for i, name in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")):
        dow = re.sub(name, str(i), dow, flags=re.IGNORECASE)
    per_day = _field_count(mn, 0, 59) * _field_count(hr, 0, 23)
    if dom != "*":
        return per_day * _field_count(dom, 1, 31) / 4.35
    days = _field_count(dow, 0, 6) if dow != "*" else 7
    return float(per_day * days)


def schedule_weekly_ticks(sch: dict) -> float:
    kind = (sch or {}).get("kind")
    if kind == "cron":
        return weekly_ticks(sch.get("expr", ""))
    if kind == "interval":
        minutes = sch.get("minutes") or 0
        return 10080.0 / minutes if minutes else 0.0
    return 0.0


# Schedulers tick once a minute and the page is rebuilt every half hour or so: a
# job an hour behind its own schedule did not just miss a tick.
OVERDUE_GRACE_S = 3600


def overdue(job: dict, now: float | None = None) -> float | None:
    """Seconds an enabled recurring job is behind its schedule, or None when it is not.

    `last_status: ok` says how the last run went, not that runs still happen: a
    scheduler that stopped a week ago leaves every job "ok" for ever.
    """
    now = time.time() if now is None else now
    sch = job.get("schedule") or {}
    if not job.get("enabled", True) or sch.get("kind") not in ("cron", "interval"):
        return None
    if (parse_ts(job.get("quota_hold_until")) or 0) > now:
        return None                       # held by Hermes until the quota is back
    due = parse_ts(job.get("next_run_at"))
    if due is not None:
        return now - due if now - due > OVERDUE_GRACE_S else None
    last, per_week = parse_ts(job.get("last_run_at")), schedule_weekly_ticks(sch)
    if last is None or not per_week:
        return None
    # No stored next run: allow three average gaps, and never less than the rest the schedule
    # itself plans — the night of "every 15 min, 9 to 18", the weekend of a weekday job. Runs
    # bound to a date have gaps too uneven for an average to say anything.
    rest = 0
    if sch.get("kind") == "cron":
        _mn, hr, dom, mon, dow = str(sch.get("expr", "")).split()[:5]
        if (dom, mon) != ("*", "*"):
            return None
        rest = 8 * 86400 if dow != "*" else 2 * 86400 if not re.fullmatch(r"\*(/\d+)?", hr) else 0
    gap = 7 * 86400 / per_week
    late = now - last
    return late - gap if late > max(OVERDUE_GRACE_S, 3 * gap, rest) else None


def read_jobs() -> list[dict] | None:
    """Jobs of cron/jobs.json, or None when the file is missing or broken: "no jobs" and
    "nobody knows" must not look the same on the page."""
    try:
        data = json.loads(jobs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    jobs = data.get("jobs") if isinstance(data, dict) else None
    return [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else None


# `last_status` values that are not a failure of the run (Hermes cron/jobs.py). A status this list
# does not know counts as a failure: better one row too many than a problem nobody sees.
NOT_A_FAILURE = ("", "ok", "delivery_queued", "delivery_failed", "cancelled")
# The core sends within minutes; what is still in the queue after an hour is stuck there.
QUEUE_GRACE_S = 3600
# A finished one-off job never runs again, so nothing would ever clear its problem.
ONE_OFF_SHOWN_S = 3 * 86400


def job_problems(job: dict, now: float | None = None) -> dict:
    """What is wrong with a job: {} when nothing is. The one rule every card, tile and list asks.

    failed      — the last run did not succeed;
    overdue     — seconds behind the schedule;
    undelivered — the run worked but its result did not reach the chat: "last" (the last run),
                  "queued" (stuck in the send queue), "earlier" (an older send failed and the
                  runs since had nothing to say, so nothing has been sent after it).
    """
    now = time.time() if now is None else now
    ran = parse_ts(job.get("last_run_at"))
    enabled = job.get("enabled", True)
    if not enabled and not (job.get("state") == "completed" and ran is not None and now - ran < ONE_OFF_SHOWN_S):
        return {}
    out: dict = {}
    status = str(job.get("last_status") or "")
    # state "error": Hermes could not compute the next run, and the last status may still say "ok"
    if status not in NOT_A_FAILURE or (enabled and job.get("state") == "error"):
        out["failed"] = True
    late = overdue(job, now)
    if late is not None:
        out["overdue"] = late
    error = bool(str(job.get("last_delivery_error") or "").strip())
    if status == "delivery_queued":
        if ran is not None and now - ran > QUEUE_GRACE_S:
            out["undelivered"] = "queued"
    elif status == "delivery_failed" or (error and not job.get("last_run_silent")):
        out["undelivered"] = "last"
    elif error:
        out["undelivered"] = "earlier"
    return out


def failed_status(job: dict) -> str:
    """The status to print for a failed job; "ok" is what an unschedulable one may still carry."""
    status = str(job.get("last_status") or "")
    status = "error" if status in NOT_A_FAILURE else status
    return {"error": _("error"), "blocked_config": _("blocked by its settings")}.get(status, status)


def undelivered_text(kind: str) -> str:
    return {"last": _("the result did not reach the chat"),
            "queued": _("the result is stuck in the send queue"),
            "earlier": _("the last send failed and nothing has been sent since")}[kind]


def cron_db_stats() -> tuple[int, int]:
    if not db_path().is_file():
        return -1, -1
    try:
        with closing(sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True)) as db:
            row = db.execute("SELECT count(DISTINCT id), coalesce(sum(input_tokens),0) FROM " + usage_from() + " "
                             "WHERE source='cron' AND " + active() + " "
                             "AND started_at >= strftime('%s','now','-7 days')").fetchone()
            return int(row[0]), int(row[1])
    except sqlite3.Error:
        return -1, -1


def um(label, value):
    return f'<div class="um"><div class="uml">{esc(label)}</div><div class="umv">{esc(str(value))}</div></div>'


def efficiency_card(skipped=()) -> str:
    """`skipped`: runs that never happened (gen_cron_history.never_ran); jobs.json itself still says "ok"."""
    raw = read_jobs()
    if raw is None:
        return ""
    enabled = [j for j in raw if j.get("enabled", True)]
    script_only = [j for j in enabled if j.get("no_agent")]
    llm = [j for j in enabled if not j.get("no_agent")]
    precheck = [j for j in llm if j.get("script")]
    noop_week = sum(schedule_weekly_ticks(j.get("schedule") or {}) for j in script_only)
    once_queue = [j for j in enabled if (j.get("schedule") or {}).get("kind") == "once"]
    broken = [(j, p) for j in raw for p in [job_problems(j)] if p]
    sess7, tok7 = cron_db_stats()
    mrow = ('<div class="umrow">' + um(_("Jobs enabled"), len(enabled)) + um(_("Script-only · no LLM"), len(script_only))
            + um(_("LLM jobs · with a model"), len(llm)) + um(_("Jobs with problems"), len(broken)) + '</div>')
    mrow2 = ('<div class="umrow">' + um(_("≈ runs/week without LLM"), f"{noop_week:.0f}")
             + um(_("LLM cron sessions · 7d"), "—" if sess7 < 0 else str(sess7))
             + um(_("Cron input · 7d"), "—" if tok7 < 0 else fmt_tok(tok7)) + um(_("Jobs with precheck"), len(precheck)) + '</div>')
    if broken:
        items = ""
        for j, p in broken:
            what = [_("overdue by {t}").format(t=duration(p["overdue"]))] if "overdue" in p else []
            if "failed" in p:
                what += [failed_status(j)] + ([str(j["last_error"])[:100]] if j.get("last_error") else [])
            if "undelivered" in p:
                what.append(undelivered_text(p["undelivered"]))
            items += f'<li><b>{esc(j.get("name", ""))}</b> — {esc(" · ".join(what))}</li>'
        status_html = f'<div class="algo" style="margin-top:14px">⚠️ {_("Look at these jobs")}:<ul style="margin-top:6px">{items}</ul></div>'
    else:
        all_ok = all(j.get("last_status") in (None, "ok") for j in enabled)
        verdict = (_("All enabled jobs report <b>ok</b>.") if all_ok else
                   _("No job is failing, overdue or without its result delivered."))
        mark = "🟢"
        if skipped:
            mark = "⚠️"
            verdict = pl(len(skipped), _("<b>{n}</b> job skipped a run, see the run history below.|<b>{n}</b> jobs skipped a run, see the run history below."))
        status_html = (f'<div class="algo" style="margin-top:14px">{mark} {verdict} '
                       + _("Economy: <b>{n}</b> runs a week (watchdogs, reminders, context logs) are executed by scripts <b>without a single LLM call</b>; precheck jobs wake the model only when there is real work. Tokens are spent by {m} analytical jobs").format(n=f"{noop_week:.0f}", m=len(llm))
                       + (("; " + _("one-off reminders queued — {n}").format(n=len(once_queue))) if once_queue else "") + '.</div>')
    return ('<div class="card full" id="cronjobs" style="margin-top:15px"><div class="uhead"><h3>' + _("Cron efficiency") + '</h3>'
            f'<span class="pill p-ok">{_("no-op without LLM")}</span></div>' + mrow + mrow2 + status_html + '</div>')


JOB_SQL = """
    SELECT job, count(DISTINCT id) sess,
           coalesce(sum(input_tokens),0) inp,
           coalesce(sum(output_tokens),0) outr,
           coalesce(sum(cache_read_tokens),0) cache,
           count(DISTINCT CASE WHEN NOT helper AND {paid} THEN id END) paid
    FROM (SELECT s.*, CASE
            -- before Hermes 0.22.1 the session id is `cron_<job id>_<timestamp>`; cut
            -- between the first and the second underscore instead of assuming a fixed id
            -- length, otherwise every job whose id is not exactly 12 characters silently
            -- renders as «deleted job»
            WHEN s.id LIKE 'cron\\_%' ESCAPE '\\' THEN substr(s.id, 6, instr(substr(s.id, 6), '_') - 1)
            ELSE {admitted} END job
          FROM {usage} s
          WHERE s.source='cron'
            -- a cron session that never called the model spent nothing: counting it
            -- here inflates «sess» and can mark an unbilled row as paid
            AND coalesce(api_call_count,0) > 0
            AND started_at >= strftime('%s','now',?))
    WHERE coalesce(job, '') != ''
    GROUP BY job
"""
# Hermes 0.22.1+ runs an LLM job in a session of its own owner, `local-<hash>`; the job is named only by the
# admission that started it, request id `cron:<job id>:<execution id>`. Read it the way Hermes does
# (hermes_state_portability.cron_run_identity): the scheduler principal's first admission of the session.
ADMITTED_JOB = """(SELECT substr(a.request_id, 6, instr(substr(a.request_id, 6), ':') - 1)
                   FROM session_admissions a
                   WHERE a.principal_id = 'cron-owner' AND a.target_session_id = s.id
                     AND a.request_id LIKE 'cron:%' ORDER BY a.seq LIMIT 1)"""


def job_telemetry_card() -> str:
    if not db_path().is_file():
        return ""
    raw = read_jobs() or []
    names = {j.get("id"): j.get("name") or j.get("id", "?") for j in raw}
    try:
        with closing(sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            # an older state.db has no admissions table: its sessions carry the job in their id
            admissions = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_admissions'"
                                    ).fetchone()
            sql = JOB_SQL.format(paid=paid(), usage=usage_from(), admitted=ADMITTED_JOB if admissions else "NULL")
            r30 = {r["job"]: dict(r) for r in db.execute(sql, ("-30 days",))}
            r7 = {r["job"]: dict(r) for r in db.execute(sql, ("-7 days",))}
    except sqlite3.Error:
        return ""
    if not r30:
        return ""
    rows = sorted(r30.values(), key=lambda r: r["inp"], reverse=True)
    tot = sum(r["inp"] for r in rows) or 1
    body = ""
    for r in rows[:12]:
        name = names.get(r["job"])
        label = esc(name[:52] + ("…" if len(name) > 52 else "")) if name else f'<span class="muted">{_("deleted job")} {esc(r["job"])}</span>'
        j7 = r7.get(r["job"], {})
        paid_mark = f' <span title="{_("sessions on paid fallback")}">💳{r["paid"]}</span>' if r["paid"] else ""
        body += (f'<tr><td>{label}{paid_mark}</td><td>{r["sess"]}</td><td>{fmt_tok(j7.get("inp", 0))}</td>'
                 f'<td><b>{fmt_tok(r["inp"])}</b> <span class="muted">{r["inp"] / tot * 100:.0f}%</span></td>'
                 f'<td>{fmt_tok(r["outr"])}</td><td class="muted">{fmt_tok(r["cache"])}</td></tr>')
    rest = rows[12:]
    if rest:
        body += (f'<tr><td class="muted">{_("…{n} more jobs").format(n=len(rest))}</td><td>{sum(r["sess"] for r in rest)}</td><td></td>'
                 f'<td>{fmt_tok(sum(r["inp"] for r in rest))}</td><td>{fmt_tok(sum(r["outr"] for r in rest))}</td>'
                 f'<td class="muted">{fmt_tok(sum(r["cache"] for r in rest))}</td></tr>')
    head = (f'<tr><th>{_("Job")}</th><th>{_("Sessions · 30d")}</th><th>{_("Input · 7d")}</th>'
            f'<th>{_("Input · 30d")}</th><th>{_("Output · 30d")}</th><th>{_("Cache · 30d")}</th></tr>')
    return ('<div class="card full" style="margin-top:15px"><div class="uhead"><h3>' + _("LLM job telemetry · who spends tokens") + '</h3>'
            f'<span class="pill p-avail">{_("state.db · by job id")}</span></div>'
            f'<table class="jtab">{head}{body}</table>'
            f'<div class="algo" style="margin-top:12px">{_("Only LLM cron sessions (script-only jobs spend no tokens and are not here). Input — fresh tokens without cache; cache — context read from the prompt cache; 💳 — sessions that went to a paid fallback. This table says which job to optimise next.")}</div></div>')


def _sched_short(sch: dict) -> str:
    kind = (sch or {}).get("kind")
    if kind == "interval":
        return _("every {n} min").format(n=sch.get("minutes", "?"))
    if kind == "once":
        return _("once")
    if kind == "cron":
        pc = parse_cron(sch.get("expr", ""))
        if pc:
            mn, hr, dom, mon, dow = pc
            return f"{sched_label(dom, mon, dow)} {hr:02d}:{mn:02d}"
        return freq_label(sch.get("expr", ""))
    return ""


def billing_card() -> str:
    cfg = current()
    raw = read_jobs()
    if raw is None:
        return ""
    enabled = [j for j in raw if j.get("enabled", True)]
    pid = primary_id(cfg)
    groups = {"primary": [], "free": [], "script": [], "paid": []}
    for j in enabled:
        prov, mod = j.get("provider") and recorded_id(str(j["provider"])), j.get("model")
        if j.get("no_agent"):
            key = "script"
        elif is_free_row(prov or "", mod or "", cfg):
            key = "free"
        elif prov in (None, "", pid):
            key = "primary"
        else:
            key = "paid"
        groups[key].append((strip_name(j.get("name", "")), _sched_short(j.get("schedule") or {})))

    def subblock(title: str, items, note: str) -> str:
        if not items:
            return ""
        chips = "".join(f'<span class="chip">{esc(nm)} <span class="muted">· {esc(sc)}</span></span>' for nm, sc in sorted(items))
        return (f'<div style="margin-top:13px"><div style="font-weight:600;font-size:13px">{esc(title)} <span class="muted">· {len(items)}</span></div>'
                f'<div class="chips" style="margin-top:5px">{chips}</div><div class="muted" style="font-size:11.5px;margin-top:5px">{esc(note)}</div></div>')

    prim, stated = primary(cfg), reserves_stated(cfg)
    is_sub = prim["billing"] == "subscription"
    sub_usd = prim["subscription_usd_month"] if is_sub else 0
    n_paid = len(groups["paid"])
    main_note = {"subscription": _("fixed subscription cost; no per-token billing. If the primary fails the job degrades to the paid fallback — then it is real money.") if any(reserves(cfg))
                 else _("fixed subscription cost; no per-token billing."),
                 "usage": _("billed per token by default."), "free": _("no charge per token."),
                 "local": _("your own server: nobody bills its tokens.")}.get(prim["billing"], _("how this model is paid for is not known."))
    closing = (_("Grouped by billing tier of each job (provider/model fields of jobs.json). Real per-token money is possible only when the primary is down and a job degrades to the paid fallback (those sessions are marked 💳 in the telemetry below).") if is_sub and stated
               else _("Grouped by the provider each job names in jobs.json; a job that names none runs on the main model. What the models cost is on the Cost tab."))
    pill = ("" if not stated else f'<span class="pill p-ok">{_("no direct paid jobs")}</span>' if not n_paid
            else f'<span class="pill p-part">{_("{n} on paid API").format(n=n_paid)}</span>')
    blocks = (
        subblock("🧠 " + _("Primary · {p}").format(p=prim["label"]) + (f" · ${sub_usd:.0f}/" + _("mo") if sub_usd else ""), groups["primary"], main_note)
        + subblock("🆓 " + _("Free tier"), groups["free"], _("free-tier key — zero per-token cost."))
        + subblock("🆓 " + _("Script-only · no LLM"), groups["script"], _("python scripts, watchdogs and prechecks; no inference — 0 tokens."))
        + (subblock("💳 " + _("Direct paid API"), groups["paid"], _("billed per token by default.")) if stated else
           subblock(_("Another model"), groups["paid"], _("the job names its own provider.")))
    )
    return ('<div class="card full" style="margin-top:15px"><div class="uhead"><h3>' + _("Cron by API cost") + '</h3>' + pill + '</div>' + blocks
            + f'<div class="algo" style="margin-top:13px">{closing}</div></div>')


def build(skipped=()) -> str:
    cfg = current()
    jobs, background = load_jobs()
    if not jobs:
        # Only interval jobs (or none the parser understands): there is no day
        # axis to draw, but the economics, billing tiers and per-job telemetry
        # are still real — returning "" here used to erase the whole view.
        rest = efficiency_card(skipped) + billing_card() + job_telemetry_card()
        if not (rest.strip() or background):
            return ""
        bg = ('<div class="blk"><h2><em>◆</em> ' + _("Background jobs") + ' <span>'
              + _("no fixed time of day") + '</span></h2><div class="body"><div class="algo">'
              + esc(" · ".join(sorted(background))) + '</div></div></div>') if background else ""
        return sec(_("Day schedule and efficiency"),
                   f'{cfg.get("timezone.name", "UTC")} · ' + _sources() + ' · ' + _("run economics"),
                   bg + rest)
    X0, X1 = 310, 790
    LBL, RIGHT, NAME_MAX, ROW_H, TOP = 0, 884, 44, 40, 52
    span = X1 - X0

    def xpos(h, m):
        return X0 + (h + m / 60.0) / 24.0 * span

    jobs.sort(key=lambda j: (j["hour"], j["min"]))
    H = TOP + len(jobs) * ROW_H + 52
    parts = [f'<svg viewBox="0 0 900 {H}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc(_("Cron schedule: one row per job on the day axis"))}">']
    parts.append(f'<text class="kd" x="{LBL}" y="26">{_("JOB")}</text>')
    parts.append(f'<text class="kd" x="{RIGHT}" y="26" text-anchor="end">{_("MODEL")}</text>')
    body_h = len(jobs) * ROW_H
    parts.append(f'<rect class="band" x="{X0}" y="{TOP-4}" width="{xpos(6,0)-X0:.0f}" height="{body_h}"/>')
    parts.append(f'<rect class="band" x="{xpos(21,0):.0f}" y="{TOP-4}" width="{X1-xpos(21,0):.0f}" height="{body_h}"/>')
    parts.append(f'<line class="grid-l" x1="{X0}" y1="44" x2="{X1}" y2="44" stroke-width="1.4"/>')
    for h in range(0, 25, 3):
        x = xpos(h, 0)
        parts.append(f'<line class="tick" x1="{x:.0f}" y1="38" x2="{x:.0f}" y2="44"/>')
        parts.append(f'<text class="kd" x="{x:.0f}" y="30" text-anchor="middle">{h:02d}</text>')
    for i, j in enumerate(jobs):
        top = TOP + i * ROW_H
        cy = top + 20
        cls = j["cls"]
        x = xpos(j["hour"], j["min"])
        name = j["name"]
        if len(name) > NAME_MAX:
            name = name[:NAME_MAX - 1].rstrip(" ,·-") + "…"
        kind = _("no model") if j.get("no_agent") else (_("by precheck") if j.get("precheck") else _("with a model"))
        parts.append(f'<g class="node-in" style="animation-delay:{.06*i:.2f}s">')
        parts.append(f'<line class="rowline" x1="0" y1="{top}" x2="{RIGHT}" y2="{top}"/>')
        parts.append(f'<line class="guide" x1="{X0}" y1="{cy}" x2="{X1}" y2="{cy}"/>')
        parts.append(f'<text class="tt" x="{LBL}" y="{cy-3}" font-size="12.5">{esc(name)}</text>')
        parts.append(f'<text class="ms" x="{LBL}" y="{cy+13}">{esc(j["dow"])}</text>')
        parts.append(f'<circle class="ring-{cls}" cx="{x:.0f}" cy="{cy}" r="9"/>')
        parts.append(f'<circle class="dot-{cls}" cx="{x:.0f}" cy="{cy}" r="4.5"/>')
        lb = LB_CLASS.get(cls, "lb")
        if x > X0 + span * 0.72:
            parts.append(f'<text class="{lb}" x="{x-15:.0f}" y="{cy+4}" text-anchor="end">{j["hour"]:02d}:{j["min"]:02d}</text>')
        else:
            parts.append(f'<text class="{lb}" x="{x+15:.0f}" y="{cy+4}">{j["hour"]:02d}:{j["min"]:02d}</text>')
        parts.append(f'<text class="ms" x="{RIGHT}" y="{cy+4}" text-anchor="end">{kind}</text>')
        parts.append('</g>')
    parts.append(f'<line class="rowline" x1="0" y1="{TOP + body_h}" x2="{RIGHT}" y2="{TOP + body_h}"/>')
    parts.append(f'<text class="ms" x="0" y="{TOP + body_h + 28}">'
                 + esc(_("Server time · {tz}. Shaded — night. «No model» means the job runs as a script and costs nothing.").format(tz=cfg.get("timezone.name", "UTC")))
                 + '</text></svg>')
    bg_note = (f'<span style="color:var(--ink3)">{_("background")}: ' + esc(" · ".join(sorted(background))) + '</span>') if background else ""
    legend_items = [(str(c.get("class", "lime")), cfg.text(c.get("legend", c.get("key", "")), lang())) for c in _cats()]
    legend_items.append((str(cfg.get("cron.default_category.class", "lime")), cfg.text(cfg.get("cron.default_category.legend", ""), lang())))
    legend_items.append((str(cfg.get("cron.system_category.class", "n")), cfg.text(cfg.get("cron.system_category.legend", ""), lang())))
    css_var = {"lime": "lime", "cy": "cyan", "am": "amber", "n": "neutral"}
    legend = ('<div class="dglg">' + "".join(f'<span><i style="background:var(--{css_var.get(c, c)})"></i>{esc(l)}</span>' for c, l in legend_items if l) + bg_note + '</div>')
    return sec(_("Day schedule and efficiency"), f'{cfg.get("timezone.name", "UTC")} · ' + _sources() + ' · ' + _("run economics"),
               f'<div class="blk"><h2><em>◆</em> {_("Day axis")} <span>{_("when what wakes up")}</span></h2>'
               '<div class="body"><div class="dg">' + "".join(parts) + '</div>' + legend + '</div></div>'
               + efficiency_card(skipped) + billing_card() + job_telemetry_card())
