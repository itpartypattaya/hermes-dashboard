"""«Holographic at work» and «Dreaming at work»: whether the two memory plugins do their job.

Only counts, dates and ages: nothing here ever takes the text of a fact out of a file or a table. Facts
themselves are the memory map's business (gen_memory_map, off by default).

What follows from the plugins (holographic 0.60, hermes-dreaming 3.17):
  * The store writes its times in UTC without a zone; `memory_attempts.created_at` alone is epoch seconds.
  * The recall journal (`memory_attempts`) is off unless `experience: on`, and keeps 30 days or 1000 rows:
    an empty one says nothing about how the memory is used. `facts.retrieval_count` is always kept.
  * `cache/dream.json` is written by a night that worked, also by one that found nothing. A night that failed
    leaves the file of the night before, and the cron job still says "ok": the gate always exits with 0 and
    hands the agent `{"dream_error": …}` instead. So the job's status alone proves nothing. `--dry-run`
    leaves nothing; the forget sweep rewrites the file, but `generated_at` in it stays.
  * The dates of the diary and of the judge are days in the time zone of dreaming.json, UTC by default.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .common import connect_ro, duration, esc, fmt_age, home, metrics, num, parse_ts, read_json, read_text_safe, tz, yaml_get
from .config import current
from .gen_cron import job_problems, read_jobs
from .gen_cron_history import never_ran, read_ledger, when
from .gen_memory import (NAMES, STORE, dream_role, dreaming_home, has_dreaming, holo_stores, is_on, open_store, store_name,
                         provider, provider_name)
from .i18n import _, date_fmt, pl
from .strip import day_strip

DAY = 86400
STRIP_DAYS = 14
JOURNAL_LIMIT = 1000                # MAX_ATTEMPTS in the plugin's experience.py
STALE_S = 48 * 3600                 # two nights in a row
# A pass takes minutes and the agent's answer after it an hour at most; the file of the night before is a day old.
NIGHT_LEN_S = 6 * 3600
WAITING_S = 7 * DAY
RED, AMBER = "var(--no)", "var(--part)"
CHANGES = ("learnt", "changed", "confirmed", "merged", "forgotten")
# Tools of the providers that left the core for the catalog; any other is taken by its own name.
TOOL_PREFIX = {"openviking": ("viking_", "mcp__openviking__"), "byterover": ("brv_",)}


# ── holographic ───────────────────────────────────────────────────────

def _version(folder: Path | None, name: str) -> str:
    if folder and name.endswith(".json"):
        return str(_dict(read_json(folder / name)).get("version") or "")
    m = re.search(r"^version:\s*[\"']?([0-9][\w.+-]*)", read_text_safe(folder / name), re.M) if folder else None
    return m[1] if m else ""


def _messages(sql: str, args: tuple) -> list | None:
    """Rows of state.db; None when it is not there, is closed or is busy: the store and the night have files of their own."""
    db = None
    try:
        db = connect_ro()
        return db and db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return None
    finally:
        if db:
            db.close()


def _tool_calls(names: tuple[str, ...], since: float) -> list[tuple[str, float]] | None:
    """(tool, time) of every call; a name ending in "_" is a prefix. After compaction a call lives in several
    copies with the time of the original, hence DISTINCT."""
    cond = " OR ".join("substr(tool_name, 1, %d) = ?" % len(n) if n.endswith("_") else "tool_name = ?" for n in names)
    found = _messages(f"SELECT DISTINCT tool_name, timestamp FROM messages WHERE role='tool' AND timestamp >= ? AND ({cond})", (since, *names))
    return None if found is None else [(r[0], float(r[1])) for r in found]


def _read_store(path: Path) -> dict:
    """What one store tells. Tables an older plugin does not have give None, not zero."""
    db = open_store(path)
    try:
        cols = {t: {r[1] for r in db.execute(f"PRAGMA table_info({t})")} for t in (
            "facts", "fact_versions", "forgotten", "fact_merges", "fact_confirmations", "fact_embeddings", "memory_attempts",
            "bridge_receipts", "bridge_batches", "bridge_approvals")}

        def times(sql: str) -> list[float]:
            return [float(r[0]) for r in db.execute(sql) if r[0] is not None]

        def utc(column: str) -> str:
            return f"CAST(strftime('%s', {column}) AS INTEGER)"

        def one(sql: str):
            return db.execute(sql).fetchone()[0]

        out = {"facts": one("SELECT count(*) FROM facts"), "bridge": None}
        versions = {"seq", "recorded_at", "status", "closed_at"} <= cols["fact_versions"]
        born = "created_at" in cols["facts"]
        if versions:
            # A fact older than the history gets its first version when the plugin first opens the store, dated by the
            # fact's last edit; an ended one has no row in `facts`: the earlier of the two is when it was learnt.
            out["learnt"] = times(f"SELECT min(t) FROM (SELECT fact_id, {utc('recorded_at')} t FROM fact_versions" + (
                f" UNION ALL SELECT fact_id, {utc('created_at')} FROM facts" if born else "") + ") GROUP BY fact_id")
            out["changed"] = times(f"SELECT {utc('recorded_at')} FROM fact_versions WHERE seq > 1 UNION ALL "
                                   f"SELECT {utc('closed_at')} FROM fact_versions WHERE status = 'ended'")
        else:
            out["learnt"], out["changed"] = times(f"SELECT {utc('created_at')} FROM facts") if born else None, None
        for key, table, column in (("confirmed", "fact_confirmations", "confirmed_at"), ("merged", "fact_merges", "merged_at"),
                                   ("forgotten", "forgotten", "forgotten_at")):
            out[key] = times(f"SELECT {utc(column)} FROM {table}") if cols[table] else None
        out["never"] = one("SELECT count(*) FROM facts WHERE coalesce(retrieval_count, 0) = 0") if "retrieval_count" in cols["facts"] else None
        # an empty vector marks a text the endpoint refused; rows of another model wait to be made again
        out["vectors"] = one("SELECT count(*) FROM fact_embeddings e JOIN facts f USING (fact_id) WHERE length(e.vector) > 0 AND e.model = "
                             "(SELECT model FROM fact_embeddings ORDER BY created_at DESC LIMIT 1)") if cols["fact_embeddings"] else 0
        out["recalls"] = ([(k == "prefetch", float(t)) for k, t in db.execute("SELECT kind, created_at FROM memory_attempts")]
                          if cols["memory_attempts"] else [])
        if cols["bridge_receipts"]:
            shown = db.execute(f"SELECT items, {utc('shown_at')} FROM bridge_batches WHERE state = 'open'"
                               + (" AND purpose = 'send'" if "purpose" in cols["bridge_batches"] else "")).fetchall()
            out["bridge"] = {
                "last": one(f"SELECT max({utc('at')}) FROM bridge_receipts"),
                "sent": one("SELECT count(DISTINCT fact_id) FROM bridge_approvals WHERE decision = 'send'"),
                "decided": one(f"SELECT max({utc('decided_at')}) FROM bridge_approvals"),
                "asked": sum(len(json.loads(items)) for items, _at in shown), "since": min((at for _i, at in shown if at), default=None)}
        return out
    finally:
        db.close()


def _window(times: list[float] | None, now: float, days: int) -> int | None:
    return None if times is None else sum(1 for t in times if t >= now - days * DAY)


def _days(times: list[float], since: float, now: float) -> list[dict | None]:
    """The last two weeks by the owner's calendar: {"n", "day"}; None before `since`, when nothing was recorded yet."""
    last = datetime.fromtimestamp(now, tz()).date()
    days = [last - timedelta(days=i) for i in range(STRIP_DAYS - 1, -1, -1)]
    first, count = datetime.fromtimestamp(since, tz()).date(), dict.fromkeys(days, 0)
    for t in times:
        day = datetime.fromtimestamp(t, tz()).date()
        if day in count:
            count[day] += 1
    return [None if d < first else {"n": count[d], "day": d} for d in days]


def _holographic(cfg, now: float) -> dict:
    scope, files = holo_stores(cfg)
    out = {"state": "ok", "scope": scope, "files": len(files), "file": store_name(cfg),
           "version": _version(home() / "plugins" / "holographic", "plugin.yaml"), "journal_on": is_on(STORE + "experience", False),
           "meaning": is_on(STORE + "embeddings", False)}
    stores, broken, busy = [], 0, 0
    for path in files:
        if not path.is_file():
            continue
        try:
            stores.append(_read_store(path))
        except (sqlite3.Error, ValueError, OverflowError) as exc:
            locked = "locked" in str(exc) or "busy" in str(exc)
            broken, busy = broken + (not locked), busy + locked
    out["broken"], out["busy"] = broken, busy
    if not stores:
        out["state"] = "broken" if broken else "busy" if busy else "missing" if scope == "profile" else "empty"
        return out

    def joined(key: str) -> list | None:
        """Several stores add up; one that cannot tell makes the sum untrue."""
        parts = [st[key] for st in stores]
        return None if None in parts else [t for part in parts for t in part]

    times = {key: joined(key) for key in CHANGES}
    out["facts"] = sum(st["facts"] for st in stores)
    out["changes"] = {key: (_window(t, now, 7), _window(t, now, 30)) for key, t in times.items()}
    out["learnt_days"] = _days(times["learnt"], min(times["learnt"]), now) if times["learnt"] else None
    never = [st["never"] for st in stores]
    out["never"] = None if None in never else sum(never)
    out["vectors"] = sum(st["vectors"] for st in stores)

    recalls = joined("recalls")
    calls = _tool_calls(("fact_store", "fact_feedback"), now - 30 * DAY)
    out["calls"] = None if calls is None else {
        "store": sum(1 for n, _t in calls if n == "fact_store"), "rated": sum(1 for n, _t in calls if n == "fact_feedback")}
    if recalls and out["journal_on"]:       # switched off, it keeps its last rows for a month
        at = [t for _auto, t in recalls]
        # the journal is cut by its length too: before its first row nobody knows
        out["used"] = {"source": "journal", "n7": _window(at, now, 7), "n30": _window(at, now, 30), "all": len(at),
                       "auto": sum(1 for auto, _t in recalls if auto),
                       "last": max(at), "since": min(at), "cut": any(len(st["recalls"]) >= JOURNAL_LIMIT for st in stores), "days": _days(at, min(at), now)}
    elif calls is not None:
        at = [t for _n, t in calls]
        out["used"] = {"source": "tools", "n7": _window(at, now, 7), "n30": len(at), "last": max(at, default=None),
                       "days": _days(at, now - STRIP_DAYS * DAY, now)}
    else:
        out["used"] = None
    out["bridge"] = _bridge(stores)
    return out


def _bridge(stores: list[dict]) -> dict | None:
    """The exchange of facts with another memory. What came in lies in files of its own (holographic-bridge/)."""
    received, last, unread = 0, [], 0
    files = sorted((home() / "holographic-bridge").glob("*.db"))
    for path in files:
        try:
            st = _read_store(path)
        except (sqlite3.Error, ValueError):
            unread += 1
            continue
        received += st["facts"]
        last.append((st["bridge"] or {}).get("last"))
    own = [st["bridge"] for st in stores if st["bridge"]]
    if not files and not own:
        return None
    last += [b["last"] for b in own]
    return {"received": received if files and not unread else None, "sent": sum(b["sent"] for b in own),
            "last": max((t for t in last if t), default=None), "decided": max((b["decided"] for b in own if b["decided"]), default=None), "asked": sum(b["asked"] for b in own),
            "since": min((b["since"] for b in own if b["since"]), default=None)}


# ── dreaming ──────────────────────────────────────────────────────────

def _zone(name: str):
    if name.upper() in ("", "UTC"):
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except (ImportError, KeyError, ValueError, OSError):        # no time zone data on this machine
        return tz()


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _errors(job_id: str, since: float) -> list[float]:
    """When this job handed the agent an error instead of a night: the only trace a failed pass leaves. The text of
    the prompt is searched inside the database and never leaves it."""
    like = "cron\\_" + job_id.replace("_", "\\_").replace("%", "\\%") + "\\_%"
    admitted = _messages("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_admissions'", ())
    return [float(r[0]) for r in _messages(
        "SELECT timestamp FROM messages WHERE role='user' AND timestamp >= ? AND instr(content, '{\"dream_error\": \"') > 0 "
        "AND (session_id LIKE ? ESCAPE '\\'" + (
            # Hermes 0.22.1+ names the job only in the admission, see gen_cron.ADMITTED_JOB
            " OR session_id IN (SELECT target_session_id FROM session_admissions WHERE principal_id = 'cron-owner' "
            "AND substr(request_id, 1, ?) = ?)" if admitted else "") + ") ORDER BY timestamp",
        (since, like) + ((len(job_id) + 6, f"cron:{job_id}:") if admitted else ())) or []]


def _nights(job_ids: set[str], ledger: dict | None, errors: list[float], proved: set[str], zone, now: float) -> list[tuple]:
    """[(date, "ran" | "quiet" | "failed" | "missed" | None)] for two weeks; None = nothing proves anything."""
    def day(t: float) -> str:
        return datetime.fromtimestamp(t, zone).date().isoformat()

    seen: dict[str, str] = {}
    for r in (ledger or {}).get("runs", []):                    # sorted by time: the last run of a date wins
        if r["job"] not in job_ids:
            continue
        if r["status"] == "missed":
            if not r["caught_up"]:
                seen.setdefault(day(r["due"] or r["at"]), "missed")
        elif r["status"] == "completed":
            seen[day(r["at"])] = "quiet" if r["delivery"] == "suppressed" else "ran"
        elif r["status"] in ("failed", "unknown"):
            seen[day(r["at"])] = "failed"
    for t in errors:
        if day(t) not in proved:                                # a second run, by hand, may have gone well
            seen[day(t)] = "failed"
    for d in proved:                                            # older than the ledger, or run by hand after a miss
        if seen.get(d, "missed") == "missed":
            seen[d] = "ran"
    last = datetime.fromtimestamp(now, zone).date()
    dates = [last - timedelta(days=i) for i in range(STRIP_DAYS - 1, -1, -1)]
    return [(d, seen.get(d.isoformat())) for d in dates]


def _dreaming(now: float) -> dict:
    root = home()
    conf_path = root / "dreaming.json"
    conf = read_json(conf_path)
    out = {"conf_ok": not conf_path.is_file() or isinstance(conf, dict), "version": _version(dreaming_home(), "plugin.json")}
    conf = _dict(conf)
    zone, paths = _zone(str(conf.get("timezone") or "")), _dict(conf.get("state"))
    out["source"] = str(conf.get("fact_source") or "holographic")

    def state_file(key: str, name: str) -> Path:
        path = Path(str(paths.get(key) or f"cache/{name}")).expanduser()
        return path if path.is_absolute() else root / path

    jobs = read_jobs()
    out["jobs_ok"] = jobs is not None or not (root / "cron" / "jobs.json").exists()
    mine = {role: [j for j in jobs or [] if dream_role(j) == role] for role in ("night", "extract")}
    # several night jobs: the one that is on speaks for them
    job = min(mine["night"], key=lambda j: not j.get("enabled", True), default=None)
    ledger = read_ledger()
    since = now - (STRIP_DAYS + 1) * DAY
    errors = {str(j.get("id")): _errors(str(j.get("id")), since) for j in mine["night"]}

    report_path = root / "cache" / "dream.json"
    report = read_json(report_path)
    report = _dict(report)
    made = parse_ts(report.get("generated_at"))
    out["report"] = "ok" if made is not None else "broken" if report_path.is_file() else "missing"
    out["made"], stats = made, _dict(report.get("stats"))
    out["stats"] = {k: _count(stats.get(k)) for k in (
        "facts", "messages_window", "new_facts_reviewed", "promotions", "conflicts", "expired_events", "rejected_suppressed",
        "md_decays", "confirm_ask", "duplicate_pairs_published", "bridge_waiting")}
    out["alerts"] = {str(a.get("kind")) for a in report.get("alerts") or [] if isinstance(a, dict)}

    out["job"] = None
    if job:
        ran, nxt = parse_ts(job.get("last_run_at")), parse_ts(job.get("next_run_at"))
        paused = not job.get("enabled", True) or job.get("state") == "paused" or bool(job.get("paused_at"))
        failed = [t for t in errors[str(job.get("id"))] if t > (made or 0)]
        found = job_problems(job, now)
        trouble = "failed" in found or "overdue" in found
        expr = str(_dict(job.get("schedule")).get("expr") or "").split()
        skipped = any(x["name"] == str(job.get("name") or job.get("id")) for x in never_ran(ledger, jobs, now - 3 * DAY))
        # the job says "ok", yet no night came out of it
        broke = not trouble and not paused and job.get("last_status") != "cancelled" and bool(failed or (ran is not None and ran - (made or 0) > NIGHT_LEN_S))
        late = (not paused and not trouble and not skipped and not broke and ran is not None and now - ran > STALE_S
                and (nxt is None or len(expr) == 5 and expr[2:] == ["*", "*", "*"]))
        out["job"] = {"ran": ran, "next": nxt, "paused": paused,
                      "trouble": bool(found), "broke": broke, "late": late}

    health = _dict(read_json(state_file("judge_health", "dream-judge-health.json")))
    judged = [n for n in health.get("nights") or [] if isinstance(n, dict) and isinstance(n.get("date"), str)]
    out["judge"] = {"mode": str(_dict(conf.get("judge")).get("mode") or "off"), "nights": len(judged),
                    "weak": sum(1 for n in judged if n.get("degraded"))}
    diary = _dict(conf.get("diary"))
    heading = re.escape(str(diary.get("heading") or "## Dream").strip())
    proved = set(re.findall(rf"^{heading} (\d{{4}}-\d\d-\d\d)", read_text_safe(root / str(diary.get("path") or "memories/DREAMS.md")), re.M))
    proved |= {n["date"] for n in judged}
    if made is not None:
        proved.add(datetime.fromtimestamp(made, zone).date().isoformat())
    out["nights"] = _nights(set(errors), ledger, sorted(t for own in errors.values() for t in own), proved, zone, now)

    proposals = _dict(_dict(read_json(state_file("proposals", "dream-proposals.json"))).get("proposals"))
    asked = [parse_ts(p.get("created")) for p in proposals.values() if isinstance(p, dict) and p.get("status") == "open"]
    out["open"], out["open_since"] = len(asked), min((t for t in asked if t), default=None)

    out["extract"] = None
    if mine["extract"]:
        ex = min(mine["extract"], key=lambda j: not j.get("enabled", True))
        st, ex_ran = _dict(read_json(root / "cache" / "dream-extract-state.json")), parse_ts(ex.get("last_run_at"))
        # the plugin commits a piece at the next run, when it has seen the agent's answer; with a weekly job
        # `since_ts` alone would look a week late
        cursor = _dict(st.get("pending")).get("since_ts") or st.get("since_ts")
        out["extract"] = {"on": bool(ex.get("enabled", True)) and ex.get("state") != "paused", "ran": ex_ran,
                          "read_to": float(cursor) if isinstance(cursor, (int, float)) and cursor > 0 else None,
                          "unanswered": _count(st.get("attempts")),
                          "broke": ex_ran is not None and any(t > ex_ran - NIGHT_LEN_S for t in _errors(str(ex.get("id") or ""), since))}

    places = {report_path, root / "cache" / "dream-extract-state.json", *(state_file(key, name) for key, name in (
        ("asked", "dream-asked.json"), ("rejected", "dream-rejected.json"), ("seen", "dream-seen.json"), ("snapshot", "dream-snapshot.json"),
        ("forget_sweep", "dream-forget-sweep.json"), ("diary_index", "dream-diary-index.json"), ("proposals", "dream-proposals.json"),
        ("judge_cache", "dream-judge.json"), ("judge_health", "dream-judge-health.json")))}
    aside = {}
    for path in places:
        for copy in path.parent.glob(path.name + ".corrupt-*"):
            stamp = re.fullmatch(r"(\d{8}T\d{6})Z", copy.name.rpartition(".corrupt-")[2])
            if stamp:
                at = datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp()
                aside[path.name] = max(at, aside.get(path.name, 0))
    out["aside"] = sorted(aside.items(), key=lambda x: -x[1])
    return out


# ── the module's interface ────────────────────────────────────────────

def collect(cfg) -> dict:
    """{"holo", "dream", "other", "leftover", "map"}: None for what is not installed, which is no trouble."""
    now, name = time.time(), provider()
    other = None
    if name and name != "holographic":
        calls = _tool_calls(TOOL_PREFIX.get(name, (re.sub(r"\W", "_", name) + "_",)), now - 30 * DAY)
        # of a provider nobody described here only a found call is certain
        other = {"name": provider_name(name), "calls": len(calls) if calls is not None and (calls or name in NAMES) else None,
                 "last": max((t for _n, t in calls or ()), default=None)}
    return {"holo": _holographic(cfg, now) if name == "holographic" else None, "dream": _dreaming(now) if has_dreaming() else None,
            "other": other, "leftover": name != "holographic" and (home() / "memory_store.db").is_file(),
            "map": bool(cfg.get("views.memory_map", False))}


def _pill(cls: str, words: str) -> str:
    return f'<span class="pill {cls}">{esc(words)}</span>'


def _card(ident: str, head: str, pill: str, body: str) -> str:
    return (f'<div class="card full" id="{ident}" style="margin-top:15px"><div class="uhead"><h3>{esc(head)}</h3>{pill}</div>{body}</div>')


def _strip(title: str, days: list, note: str) -> str:
    return (f'<div style="display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;margin-top:12px"><span class="ubp" style="margin:0;min-width:170px">{esc(title)}</span>'
            f'{day_strip(days, title + ": " + note)}<span class="ubp" style="margin:0">{esc(note)}</span></div>')


def _titled(days: list[dict | None], words: str) -> list[dict | None]:
    return [d and {"n": d["n"], "title": f'{date_fmt(d["day"])}: ' + pl(d["n"], words)} for d in days]


def _date(t: float) -> str:
    return date_fmt(datetime.fromtimestamp(t, tz()), "%d.%m.%Y")


def _holo_card(d: dict, see_map: bool, dream: dict | None) -> str:
    head = _("Holographic at work")
    if d["state"] != "ok":
        words = {"missing": _("Holographic is chosen as the agent's memory, but its store {f} is not there: the agent keeps no facts. "
                              "On a new installation the file appears with the first conversation; otherwise run hermes memory status on the server and check db_path in config.yaml."),
                 "broken": _("The store {f} cannot be read: the file is damaged, empty or closed to the dashboard. Run hermes memory status on the server; "
                             "a damaged file is restored from a backup."),
                 "busy": _("The store {f} was busy while the page was built; the next build tries again."),
                 "empty": _("Every person or chat gets a store of its own here, and there is none yet: the first appears with a conversation.")}[d["state"]]
        pill = _pill("p-no", _("not working")) if d["state"] in ("missing", "broken") else _pill("p-avail", _("no data"))
        return _card("holowork", head, pill, f'<div class="algo">{esc(words.format(f=d["file"]))}</div>')

    def two(pair) -> str:
        return "—" if pair[1] is None else f"{num(pair[0])} / {num(pair[1])}"

    used, ch = d["used"], d["changes"]
    title = _("The agent's calls to it") if used and used["source"] == "tools" else _("Memory used")
    where = [_("the agent's active memory")] + ([_("version {v}").format(v=d["version"])] if d["version"] else [])
    if d["scope"] == "profile":
        where.append(d["file"])
    else:
        where.append(pl(d["files"], {"user": _("{n} separate store, one per person|{n} separate stores, one per person"),
                                     "chat": _("{n} separate store, one per chat|{n} separate stores, one per chat"),
                                     "thread": _("{n} separate store, one per topic|{n} separate stores, one per topic")}[d["scope"]])
                     + " — " + _("the numbers below are their sum"))
    body = f'<div style="font-size:12.5px">{esc(" · ".join(where))}</div>'
    body += metrics([(_("Facts now"), num(d["facts"])), (_("Learnt"), two(ch["learnt"])), (_("Changed or ended"), two(ch["changed"])),
                     (_("Confirmed by people"), two(ch["confirmed"])), (_("Merged as repeats"), two(ch["merged"])), (_("Forgotten"), two(ch["forgotten"])),
                     (title, "—" if used is None else two((used["n7"], used["n30"]))),
                     (_("Never came in useful"), "—" if d["never"] is None else num(d["never"]))])
    body += f'<div class="ubp">{esc(_("Two numbers: the last 7 days / the last 30 days."))}' + (
        " " + esc(_("A dash: this version of the plugin does not record it.")) if any(p[1] is None for p in ch.values()) else "") + '</div>'
    if d["learnt_days"]:
        body += _strip(_("Learnt, by day"), _titled(d["learnt_days"], _("{n} new fact|{n} new facts")),
                       pl(sum(x["n"] for x in d["learnt_days"] if x), _("{n} new fact in two weeks|{n} new facts in two weeks")))
    if used:
        body += _strip(title, _titled(used["days"], _("used {n} time|used {n} times")),
                       pl(sum(x["n"] for x in used["days"] if x), _("used {n} time in two weeks|used {n} times in two weeks")))
    notes = []
    if used and used["last"]:
        notes.append(_("Last used {t}, {ago}.").format(t=when(used["last"]), ago=fmt_age(time.time() - used["last"])))
    if used and used["source"] == "journal":
        notes.append(_("By the plugin's journal since {d}: {a} by itself before a reply, {b} by a search of the agent.").format(
            d=_date(used["since"]), a=num(used["auto"]), b=num(used["all"] - used["auto"])))
        if used["cut"]:
            notes.append(_("The journal keeps only the last 1000 uses."))
    elif used:
        notes.append(_("Only the agent's own calls to the memory are counted. What the plugin recalls by itself before a reply is not recorded:")
                     + " " + (_("the journal is on but still empty.") if d["journal_on"] else
                              _("to see it, set experience: on under plugins.hermes-memory-store in config.yaml.")))
    if d["calls"] and (d["calls"]["store"] or d["calls"]["rated"]):
        notes.append(_("Calls of the agent in 30 days: {a} to look up or write, {b} to rate a fact.").format(a=num(d["calls"]["store"]), b=num(d["calls"]["rated"])))
    if d["meaning"]:
        rest = d["facts"] - d["vectors"]
        notes.append(_("Search by meaning covers all facts.") if rest <= 0 else
                     _("Search by meaning covers {a} of {b} facts; the others are found by their words only.").format(a=num(d["vectors"]), b=num(d["facts"])))
    unread = d["broken"] + d["busy"]
    if unread:
        notes.append(pl(unread, _("{n} store could not be read and is not in the numbers.|{n} stores could not be read and are not in the numbers.")))
    b = d["bridge"]
    if b:
        line = [_("Exchange of facts with another memory")]
        if b["last"]:
            line.append(_("last on {t}").format(t=when(b["last"])))
        elif b["decided"]:
            line.append(_("your last decision: {t}").format(t=when(b["decided"])))
        if b["received"] is not None:
            line.append(_("received: {n}").format(n=num(b["received"])))
        line.append(_("approved for sending: {n}").format(n=num(b["sent"])))
        waiting = max(b["asked"], dream["stats"]["bridge_waiting"] if dream else 0)
        if waiting:
            line.append(_("waiting for your approval: {n}").format(n=num(waiting)))
        notes.append(" · ".join(line) + ".")
    text = "".join(f"<div>{esc(n)}</div>" for n in notes if n)
    if see_map:
        text += f'<div><a href="#mmap">{esc(_("The facts themselves are on the memory map"))} →</a></div>'
    elif not current().data:            # the plugin inside Hermes has no such view to switch on
        text += f'<div>{_("To read the facts themselves here, switch on <code>views.memory_map</code> in the dashboard settings.")}</div>'
    return _card("holowork", head, _pill("p-part", _("not all stores were read")) if unread else _pill("p-ok", _("works")),
                 body + f'<div class="algo">{text}</div>')


def _verdict(d: dict) -> tuple[str, str, str]:
    """(pill class, pill, what to do about it)."""
    job = d["job"]
    if not d["conf_ok"]:
        return "p-no", _("does not run"), _("dreaming.json is damaged: until it is repaired the night does not run.")
    if not d["jobs_ok"]:
        return "p-avail", _("no data"), _("cron/jobs.json cannot be read, so nobody knows whether the night is scheduled.")
    if job is None:
        return "p-part", _("not scheduled"), _("No cron job runs the night. Create it with install_cron.py of the plugin, see step 4 of its README.")
    if job["paused"]:
        return "p-avail", _("paused"), _("The night job is paused. To switch it on: hermes cron resume.")
    if job["trouble"] and not job["broke"]:
        return "p-no", _("needs attention"), _("The night job has a problem, see Automation.")
    if job["broke"]:
        return "p-no", _("the last night broke off"), _("Cron reports the job as done, but no review came out of it. The reason is in the agent's report of that night; "
                                                      "to check on the server: install.py --check of the plugin.")
    if job["late"]:
        return "p-part", _("has not run lately"), _("Check on the server that the gateway runs: hermes gateway status.")
    if job["ran"] is None and d["made"] is None:
        return "p-avail", _("waits for its first night"), ""
    return "p-ok", _("works"), ""


def _dream_card(d: dict, see_map: bool) -> str:
    cls, pill, advice = _verdict(d)
    now, st, job = time.time(), d["stats"], d["job"]
    line = [_("version {v}").format(v=d["version"])] if d["version"] else []
    if d["made"]:
        line.append(_("last complete night: {t}, {ago}").format(t=when(d["made"]), ago=fmt_age(now - d["made"])))
    elif d["report"] == "broken":
        line.append(_("the result of the last night cannot be read"))
    if job and job["next"] and not job["paused"] and job["next"] > now:
        line.append(_("next: {t}").format(t=when(job["next"])))
    body = f'<div style="font-size:12.5px">{esc(" · ".join(line))}</div>' if line else ""
    if advice:
        body += f'<div style="font-size:12.5px;margin-top:6px">{esc(advice)}</div>'
    if d["made"]:
        body += metrics([(_("New facts looked at"), num(st["new_facts_reviewed"])), (_("Offered for MEMORY.md"), num(st["promotions"])),
                         (_("At odds with the notes"), num(st["conflicts"])), (_("Past events skipped"), num(st["expired_events"])),
                         (_("Asked: one fact or two?"), num(st["duplicate_pairs_published"])), (_("Asked: is it still true?"), num(st["md_decays"] + st["confirm_ask"])),
                         (_("Declined by you earlier"), num(st["rejected_suppressed"])), (_("Messages compared"), num(st["messages_window"]))])
        body += f'<div class="ubp">{esc(_("What the last complete night found. It only offers: the agent writes to MEMORY.md after it, or asks you."))}</div>'
    names = {"ran": _("had something to report"), "quiet": _("went well, nothing to report"), "failed": _("broke off"), "missed": _("did not run")}
    nights = d["nights"]
    if any(state for _d, state in nights):
        tally = [f'{label}: {n}' for state, label in names.items() for n in [sum(1 for _d, x in nights if x == state)] if n]
        first = next(day for day, state in nights if state)
        body += _strip(_("Nights"), [state and {"n": int(state != "quiet"), "bad": int(state in ("failed", "missed")), "title": f"{date_fmt(day)}: {names[state]}"} for day, state in nights],
                       " · ".join(tally) + " · " + _("known since {d}").format(d=date_fmt(first)))
    notes = []
    if d["open"]:
        text = pl(d["open"], _("{n} question about repeated facts waits for your answer|{n} questions about repeated facts wait for your answer"))
        text += ", " + _("the oldest for {t}").format(t=duration(now - d["open_since"])) if d["open_since"] else ""
        notes.append(text + ". " + _("Answer the agent in the chat; its report of the night names the number of the question."))
    if "fact_store_unreadable" in d["alerts"]:
        notes.append(_("That night the store of facts could not be read, so facts were not looked at."))
    if "messages_unavailable" in d["alerts"]:
        notes.append(_("That night the conversations could not be read, so nothing was compared with them."))
    if d["alerts"] - {"fact_store_unreadable", "messages_unavailable"}:
        notes.append(_("The night left a warning: read the agent's report of that night in the chat."))
    if d["source"] != "holographic":
        notes.append(_("Facts are taken from: {name}.").format(name=provider_name(d["source"])))
    j = d["judge"]
    if j["mode"] != "off":
        notes.append(_("The second opinion of a model is on") + (": " + (
            _("it could not judge enough on {a} of {b} nights").format(a=j["weak"], b=j["nights"]) if j["weak"] else
            pl(j["nights"], _("{n} night without trouble|{n} nights without trouble"))) if j["nights"] else "") + ".")
    x = d["extract"]
    if x and not x["on"]:
        notes.append(_("The job that picks facts out of conversations is paused."))
    elif x:
        text = _("Facts are picked out of conversations by a job of its own")
        text += ": " + _("the agent was given the chats up to {t}").format(t=when(x["read_to"])) if x["read_to"] else ""
        text += "; " + pl(x["unanswered"], _("the last piece was handed to the agent {n} time without an answer|the last piece was handed to the agent {n} times without an answer")) if x["unanswered"] else ""
        notes.append(text + "." + (" " + _("Its last run broke off.") if x["broke"] else ""))
    for name, at in d["aside"]:
        notes.append(_("A damaged file was set aside on {d}: {f}. The plugin goes on without what was in it.").format(d=_date(at), f=name))
    text = "".join(f"<div>{esc(n)}</div>" for n in notes)
    if see_map:
        text += f'<div><a href="#mmap/pending">{esc(_("The questions themselves are on the memory map"))} →</a></div>'
    return _card("dreaming", _("Dreaming at work"), _pill(cls, pill), body + (f'<div class="algo">{text}</div>' if text else ""))


def card(data: dict | None) -> str:
    if data is None:
        return _card("holowork", _("Memory at work"), _pill("p-part", _("no data")),
                     f'<div class="algo">{esc(_("The work of the memory plugins could not be checked; see the dashboard log."))}</div>')
    out = _holo_card(data["holo"], data["map"], data["dream"]) if data["holo"] else ""
    other = data["other"]
    if other:
        text = _("The facts live with {name}, so they cannot be counted or shown here.").format(name=other["name"])
        if other["calls"] is not None:
            text += " " + pl(other["calls"], _("In 30 days the agent called its tools {n} time.|In 30 days the agent called its tools {n} times."))
            text += " " + _("Last: {t}.").format(t=when(other["last"])) if other["last"] else ""
            text += " " + _("What the provider recalls by itself before a reply is not in this number.")
        out += _card("memprovider", _("External memory: {name}").format(name=other["name"]), "", f'<div class="algo">{esc(text)}</div>')
    if data["dream"]:
        out += _dream_card(data["dream"], data["map"] and data["holo"] is not None)
    if data["leftover"]:
        out += f'<div class="ubp" style="margin:12px 2px 14px">{esc(_("memory_store.db is left over from Holographic: it is not the active memory now, so the agent does not read this file."))}</div>'
    return out


def problems(data: dict, now: float) -> list[dict]:
    """Rows for "Needs attention": {color, html, view, at, short, age}, as gen_attention.items() makes them.

    What job_problems() or never_ran() say about the cron job is already a row there; here is only what they cannot see."""
    out = []

    def add(color: str, at: str, short: str, html: str, age: float | None = None) -> None:
        out.append({"color": color, "html": html, "view": "mem", "at": at, "short": short, "age": age})

    h, d = data["holo"], data["dream"]
    if h and h["state"] in ("missing", "broken"):
        add(RED if h["state"] == "broken" else AMBER, "holowork", _("store of facts"),
            (_("<b>The agent's facts cannot be read</b>: {f} is damaged or closed") if h["state"] == "broken" else
             _("<b>The agent keeps no facts</b>: Holographic is on, but {f} is not there")).format(f=esc(h["file"])))
    elif h and h["state"] == "ok" and h["broken"]:
        add(RED, "holowork", _("store of facts"), pl(h["broken"], _(
            "<b>{n} store of facts cannot be read</b>: a damaged or closed file in {f}|<b>{n} stores of facts cannot be read</b>: damaged or closed files in {f}").replace("{f}", h["file"])))
    if h and h.get("bridge") and h["bridge"]["asked"] and h["bridge"]["since"] and now - h["bridge"]["since"] > WAITING_S:
        add(AMBER, "holowork", _("exchange of facts"), pl(h["bridge"]["asked"], _(
            "<b>{n} fact</b> waits for you to allow sending it to the other memory|<b>{n} facts</b> wait for you to allow sending them to the other memory")),
            now - h["bridge"]["since"])
    if not d:
        return out
    job = d["job"]
    if not d["conf_ok"]:
        add(RED, "dreaming", _("nightly memory review"), _("<b>dreaming.json is damaged</b>: until it is repaired, the nightly memory review does not run"))
    elif job and job["broke"]:
        add(RED, "dreaming", _("nightly memory review"), _("<b>The nightly memory review broke off</b>, although cron calls the job done"),
            now - d["made"] if d["made"] else None)
    elif job and job["late"]:
        add(AMBER, "dreaming", _("nightly memory review"), _("<b>The nightly memory review does not run</b>: check that the gateway works"), now - job["ran"])
    fresh = [(name, at) for name, at in d["aside"] if now - at < WAITING_S]
    if fresh:
        add(AMBER, "dreaming", _("damaged file of Dreaming"), _("Dreaming set a damaged file aside: <b>{f}</b>. It may ask again what you have already answered").format(
            f=esc(fresh[0][0])), now - fresh[0][1])
    if d["open"] and d["open_since"] and now - d["open_since"] > WAITING_S:
        add(AMBER, "dreaming", _("questions about memory"), pl(d["open"], _(
            "<b>{n} question</b> about the memory waits for your answer in the chat|<b>{n} questions</b> about the memory wait for your answer in the chat")),
            now - d["open_since"])
    return out


def unchecked(data: dict | None) -> list[str]:
    """What "Needs attention" names under "Not checked"."""
    if data is None:
        return [_("the memory plugins")]
    h, d = data["holo"], data["dream"]
    out = [_("the store of facts (it was busy)")] if h and h["busy"] else []
    return out + ([_("the nightly memory review")] if d and (not d["jobs_ok"] or d["report"] == "broken") else [])


def known(data: dict) -> bool:
    """True when it was checked and there is something to be in order: puts the check on the "fine" line.

    A trouble of the cron job has its row under "cron", so the caller cannot tell that it is about the memory."""
    h, d = data["holo"], data["dream"]
    if not (h or d) or unchecked(data) or h and (h["state"] != "ok" or h["broken"]):
        return False
    if not d:
        return True
    job = d["job"]
    return bool(job and d["made"] and d["conf_ok"] and not d["alerts"] and not (d["extract"] and d["extract"]["broke"])
                and not any(job[k] for k in ("paused", "trouble", "broke", "late")))
