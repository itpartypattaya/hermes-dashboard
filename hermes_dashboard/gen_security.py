"""«Security and shield» — only what is measurable.

  • Tirith fail-open events over 7 days — grep of the logs with the same regex the
    watchdog script uses (security.tirith_regex); 0 = the engine never failed open.
  • Watchdog statuses (security/cron.watchdogs) — from cron/jobs.json.
  • Shield file — last git change date; Tirith flags from config.yaml.
  • Prompt-injection evals — number of scenarios in security.evals_path.
If a detector does not exist for something, the metric is not drawn at all —
never an eternal zero.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timedelta

from .common import duration, esc, home, kpi, parse_ts, sec, tz, yaml_get
from .config import current
from .gen_cron import failed_status, job_problems, read_jobs
from .i18n import _, date_fmt, lang


def scanner_configured() -> bool:
    return bool(current().get("security.tirith_regex", "") or "")


def tirith_failures_7d() -> tuple[int, float | None] | None:
    """(failures in 7 days, time of the last dated one); None: no detector, no logs to search, or a
    log that cannot be read while the others hold nothing: "0 · clean" would be a guess."""
    cfg = current()
    rx_s = str(cfg.get("security.tirith_regex", "") or "")
    if not rx_s:
        return None
    rx = re.compile(rx_s, re.IGNORECASE)
    cutoff = datetime.now() - timedelta(days=7)
    line_re = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
    n, last, seen, unread = 0, None, False, False
    for name in cfg.get("security.log_files", []):
        at = None               # a line without a date continues the record above it
        try:
            with (home() / name).open(encoding="utf-8", errors="ignore") as fh:
                seen = True
                for line in fh:
                    m = line_re.match(line)
                    if m:
                        try:
                            at = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                        except ValueError:
                            pass
                    if not rx.search(line) or (at is not None and at < cutoff):
                        continue
                    if at is not None:
                        last = max(last or 0.0, at.timestamp())
                    n += 1
        except FileNotFoundError:
            continue
        except OSError:
            unread = True
    return (n, last) if n or (seen and not unread) else None


def watchdog_state(jid: str) -> tuple[str, str, str]:
    """(tile class, status, last tick) of one watchdog job."""
    jobs = read_jobs()
    if jobs is None:
        return "warn", "—", "—"
    j = next((x for x in jobs if x.get("id") == jid), None)
    if not j:
        return "warn", _("no job"), "—"
    if not j.get("enabled", True):
        return "no", _("disabled"), "—"
    ran = parse_ts(j.get("last_run_at"))
    tick = date_fmt(datetime.fromtimestamp(ran, tz()), "%d.%m %H:%M") if ran is not None else "—"
    problems, st = job_problems(j), str(j.get("last_status") or "")
    if "overdue" in problems:
        return "no", _("overdue by {t}").format(t=duration(problems["overdue"])), tick
    if "failed" in problems:
        return "no", failed_status(j), tick
    if "undelivered" in problems:       # a watchdog whose alarm reaches nobody does not watch
        return "warn" if problems["undelivered"] == "earlier" else "no", _("result not delivered"), tick
    if st == "cancelled":
        return "na", _("stopped on request"), tick
    return ("ok", "ok", tick) if st else ("warn", "—", tick)


def file_git_date(rel: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(home()), "log", "-1", "--format=%cs", "--", rel],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    p = home() / rel
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d") if p.is_file() else "—"


def evals_count(rel: str) -> int:
    try:
        d = json.loads((home() / rel).read_text(encoding="utf-8"))
        return len(d.get("evals", [])) if isinstance(d, dict) else len(d)
    except (OSError, ValueError, TypeError):
        return 0


def build() -> str:
    cfg = current()
    tiles = ""
    found = tirith_failures_7d()
    tf = found[0] if found else None
    chan = str(cfg.get("security.alert_channel_label", "") or "")
    if tf is not None:
        tiles += kpi("ok" if tf == 0 else "no", _("Tirith fail-open · 7d"),
                     (_("0 · clean") if tf == 0 else str(tf)),
                     _("command scanner failures") if tf == 0 else (_("engine failed open") + (f" — {chan}" if chan else "")))
    for w in cfg.get("cron.watchdogs", []):
        cls, st, tick = watchdog_state(str(w.get("id", "")))
        tiles += kpi(cls, cfg.text(w.get("label", ""), lang()), esc(st),
                     f"{cfg.text(w.get('schedule', ''), lang())} · {_('tick')} {tick}")

    cards = ""
    shield = str(cfg.get("security.shield_file", "") or "")
    en = yaml_get("tirith_enabled", "")
    fo = yaml_get("tirith_fail_open", "")
    bullets = cfg.list_text(cfg.get("security.shield_bullets", {}), lang())
    if shield or bullets or en:
        lis = "".join(f"<li>{b}</li>" for b in bullets)
        if en:
            state = {"true": _("on"), "false": _("off")}.get(en, en)
            fo_note = (_("fail-open: when Tirith fails, commands are not blocked — that is why a watchdog watches the engine")
                       if fo == "true" else _("fail-closed: a Tirith failure blocks commands"))
            lis += f"<li>{_('Tirith command scanner')}: <b>{esc(state)}</b> · {esc(fo_note)}</li>"
        pill = (f'<span class="pill p-ok">{_("updated")} {esc(file_git_date(shield))}</span>' if shield else "")
        cards += (f'<div class="card"><div class="uhead"><h3>{_("Shield — rules of the agent")}</h3>{pill}</div>'
                  f'<ul class="own">{lis}</ul></div>')
    evals = str(cfg.get("security.evals_path", "") or "")
    ebul = cfg.list_text(cfg.get("security.evals_bullets", {}), lang())
    if evals:
        n = evals_count(evals)
        cards += (f'<div class="card"><div class="uhead"><h3>{_("Prompt-injection evals")}</h3>'
                  f'<span class="pill p-avail">{n} {_("scenarios")}</span></div><ul class="own">'
                  + "".join(f"<li>{b}</li>" for b in ebul) + '</ul></div>')

    if not tiles and not cards:
        return ""
    body = (f'<div class="kpis">{tiles}</div>' if tiles else "") + \
           (f'<div class="grid us2" style="margin-top:15px">{cards}</div>' if cards else "")
    return sec(_("Security and shield"), _("watchdogs · logs 7d · rules · evals"), body, sec_id="security")
