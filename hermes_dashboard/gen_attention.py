"""«Needs attention» — the first thing on the page: at most five rows, what happened and where to look.

One row per kind of problem, not per job: twenty overdue jobs are one stopped scheduler. Every
check has three outcomes: a problem, no problem, or "could not be checked"; the last one is named
under the rows and keeps the block from turning green. Only names, numbers and ages are printed.
"""
from __future__ import annotations

import json
import time
from datetime import datetime

from . import gen_approvals, gen_cron_history, gen_memory_work, gen_rules, gen_security, gen_tool_failures
from .common import duration, esc, fmt_age, home, parse_ts, tz
from .config import current
from .gen_cron import job_problems, read_jobs, strip_name
from .gen_memory_map import pl
from .i18n import _, date_fmt

SHOWN = 5
SKIPPED_SHOWN_S = 3 * 86400      # nothing clears a skipped run, so it leaves by itself
SCANNER_SHOWN_S = 2 * 86400
DISK_WARN, FULL = 85, 95         # RAM at 85% is an amber tile but everyday life: here it speaks at 95%
RED, AMBER = "var(--no)", "var(--part)"


def collect(gateway: str, disk, ram, ledger, pending, tools, now: float | None = None, quota=(),
            rules=(), memwork=()) -> dict:
    """Everything the block says, without a word of any language: collected once per build.
    `ledger`, `pending`, `tools` and `quota` are what their own cards show; None = could not be read."""
    now = time.time() if now is None else now
    jobs = read_jobs()
    found = {"overdue": [], "failed": [], "undelivered": [], "earlier": []}
    for j in jobs or []:
        p = job_problems(j, now)
        if not p:
            continue
        # one row per job: a job that failed and then stopped is one problem, the worst one
        kind = ("overdue" if "overdue" in p else "failed" if "failed" in p else
                "earlier" if p["undelivered"] == "earlier" else "undelivered")
        ran = parse_ts(j.get("last_run_at"))
        age = p["overdue"] if kind == "overdue" else now - ran if ran is not None and kind != "earlier" else None
        found[kind].append((strip_name(str(j.get("name") or j.get("id") or "?")), age))
    tirith_set = bool(gen_security.scanner_configured())
    return {"now": now, "gateway": gateway, "disk": disk, "ram": ram, "jobs": found, "jobs_ok": jobs is not None,
            "ledger": ledger, "skipped": gen_cron_history.never_ran(ledger, jobs, now - SKIPPED_SHOWN_S),
            "scanner_set": tirith_set, "scanner": gen_security.tirith_failures_7d() if tirith_set else None,
            "auth_ok": _auth_readable(), "pending": pending, "tools": tools, "quota": quota,
            "rules": rules, "memwork": memwork}


def _auth_readable() -> bool:
    """No auth.json: the key lives elsewhere, nothing to check. One that cannot be read hides a rejected key."""
    path = home() / "auth.json"
    try:
        return not path.exists() or isinstance(json.loads(path.read_text(encoding="utf-8", errors="replace")), dict)
    except (OSError, ValueError):
        return False


def _names(rows) -> str:
    return ", ".join(esc(n) for n, _age in rows[:3]) + ("…" if len(rows) > 3 else "")


def items(d: dict) -> list[dict]:
    """[{color, html, age, view, at, short}], the most urgent first."""
    out: list[dict] = []

    def add(of, color, html, view, at, short, age=None):
        out.append({"of": of, "color": color, "html": html, "view": view, "at": at, "short": short, "age": age})

    if d["gateway"] == "no":
        add("gateway", RED, _("<b>Gateway is not running</b>: the agent does not answer in the chats"), "over", "tiles", _("Gateway"))
    elif d["gateway"] == "warn":
        add("gateway", AMBER, _("<b>Gateway is starting</b>: if it stays so, it keeps crashing"), "over", "tiles", _("Gateway"))
    for of, label, share, warn in (("disk", _("Server disk"), d["disk"], DISK_WARN), ("ram", _("Server RAM"), d["ram"], FULL)):
        if share is not None and share >= warn:
            add(of, RED if share >= FULL else AMBER, _("<b>{what}</b> is {p}% full").format(what=label, p=round(share)),
                "over", "tiles", label)

    jobs = d["jobs"]
    if jobs["overdue"]:
        rows = sorted(jobs["overdue"], key=lambda r: -r[1])
        add("cron", RED, _("Cron <b>{n}</b> should have run and did not").format(n=_names(rows)) if len(rows) == 1 else
            _("<b>{c}</b> cron jobs did not run on time — is the scheduler running? {n}").format(c=len(rows), n=_names(rows)),
            "cron", "cronjobs", _("overdue cron jobs"), rows[0][1])
    for key, one, many, short in (
            ("failed", _("Cron <b>{n}</b> failed"), _("<b>{c}</b> cron jobs failed: {n}"), _("failed cron jobs")),
            ("undelivered", _("Cron <b>{n}</b> ran, but the result did not reach the chat"),
             _("Results of <b>{c}</b> cron jobs did not reach the chat: {n}"), _("undelivered results"))):
        if jobs[key]:
            rows = sorted(jobs[key], key=lambda r: (r[1] is None, r[1]))
            add("cron" if key == "failed" else "delivery", RED, (one if len(rows) == 1 else many).format(c=len(rows), n=_names(rows)), "cron", "cronjobs", short, rows[0][1])
    scanner = d["scanner"]
    if scanner and scanner[0]:
        ago = d["now"] - scanner[1] if scanner[1] is not None else None      # the log line had no date
        if ago is None or ago < SCANNER_SHOWN_S:
            add("scanner", RED, _("<b>The command scanner failed</b>: commands ran unchecked"), "over", "security", _("command scanner"), ago)

    if d["skipped"]:
        named = [(strip_name(s["name"]), None) for s in d["skipped"] if s["name"]]
        gone = [s for s in d["skipped"] if not s["name"]]
        if named:
            text = (_("Cron <b>{n}</b> skipped its run").format(n=_names(named)) if len(named) == 1 else
                    _("<b>{c}</b> cron jobs skipped a run: {n}").format(c=len(named), n=_names(named)))
            if gone:
                text += "; " + pl(len(gone), _("and {n} one-off job|and {n} one-off jobs"))
        else:
            # Hermes deletes a one-off it did not start in time; the ledger has no name, only the hour
            due = gen_cron_history.when(gone[0]["due"]) if gone[0]["due"] is not None else ""
            if len(gone) > 1:
                text = pl(len(gone), _("<b>{n} one-off job never ran</b>|<b>{n} one-off jobs never ran</b>"))
                text += " — " + _("the latest was due {t}; Hermes has already removed them").format(t=due) if due else ""
            else:
                text = _("<b>A one-off job never ran</b>")
                text += " — " + _("it was due {t}, and Hermes has already removed it").format(t=due) if due else ""
        add("cron", AMBER, text, "cron", "cronruns", _("skipped runs"), d["now"] - d["skipped"][0]["at"])
    if jobs["earlier"]:
        rows = jobs["earlier"]
        add("delivery", AMBER, _("The last message of cron <b>{n}</b> did not reach the chat; it has sent nothing since").format(n=_names(rows))
            if len(rows) == 1 else
            _("The last messages of <b>{c}</b> cron jobs did not reach the chat; they have sent nothing since: {n}").format(c=len(rows), n=_names(rows)),
            "cron", "cronjobs", _("undelivered messages"))
    empty = [w for w in d["quota"] or [] if w["enough"] is False and w["left"] <= 0]
    if empty:
        w = max(empty, key=lambda w: w["reset"] or 0)
        add("quota", AMBER, _("<b>The subscription quota is used up</b> ({w})").format(w=esc(_(w["label"])))
            + ("; " + _("it resets on <b>{t}</b>").format(t=date_fmt(datetime.fromtimestamp(w["reset"], tz()), "%d.%m %H:%M")) if w["reset"] else ""),
            "cost", "quota", _("subscription quota"))
    ending = [] if empty else [w for w in d["quota"] or [] if w["runs_out"] is not None]
    if ending:
        w = min(ending, key=lambda w: w["runs_out"])
        late = w["runs_out"] <= d["now"]                       # the last reading is up to three hours old
        add("quota", AMBER, _("At its last pace the subscription quota should have run out by now") if late else
            _("At this pace the subscription quota ({w}) runs out on <b>{t}</b>, {b} before it resets").format(
                w=esc(_(w["label"])), t=date_fmt(datetime.fromtimestamp(w["runs_out"], tz()), "%d.%m %H:%M"), b=duration(w["reset"] - w["runs_out"])),
            "cost", "quota", _("subscription quota"))
    waiting = gen_approvals.total(d["pending"])
    if waiting:
        p = d["pending"]
        parts = [f'{gen_approvals.label(k)}: <b>{p[k]["count"]}</b>' for k in gen_approvals.KINDS if p[k]["count"]]
        add("approvals", AMBER, _("Waiting for your approval. {what}").format(what=" · ".join(parts)), "mem", "approvals", _("approvals"),
            max(p[k]["age"] for k in gen_approvals.KINDS if p[k]["count"]))
    loud = [r for r in d["tools"] or [] if r["loud"]]
    if loud:
        more = " · " + _("and {n} more").format(n=len(loud) - 1) if len(loud) > 1 else ""
        add("tools", AMBER, _("A tool keeps failing. {what}").format(what=gen_tool_failures.line(loud[0]) + more), "cost", "toolfail",
            _("tool failures"), d["now"] - loud[0]["last"])
    # () = the caller has no such check (an older caller, a test); None = it could not be checked
    for of, module in (("rules", gen_rules), ("memwork", gen_memory_work)):
        out += [{"of": of, **i} for i in module.problems(d[of], d["now"])] if d.get(of) else []
    return sorted(out, key=lambda i: i["color"] != RED)       # stable: the order above holds within a colour


def unchecked(d: dict) -> list[str]:
    out = []
    if d["gateway"] == "na":
        out.append(_("Gateway state"))
    if d["disk"] is None:
        out.append(_("server disk"))
    if d["ram"] is None:
        out.append(_("server memory"))
    if not d["jobs_ok"]:
        out.append(_("cron jobs (no readable jobs.json)"))
    if d["ledger"] is None:
        out.append(_("skipped cron runs (no executions.db)"))
    if d["scanner_set"] and d["scanner"] is None:
        out.append(_("command scanner (no logs)"))
    if not d["auth_ok"]:
        out.append(_("the key of the primary model (auth.json)"))
    if d["pending"] is None:
        out.append(_("approval queue"))
    if d["tools"] is None:
        out.append(_("tool failures (state.db)"))
    if d["quota"] is None and current().get("providers.primary.quota_cache"):
        out.append(_("subscription quota"))
    out += gen_rules.unchecked(d["rules"]) if d.get("rules", ()) != () else []
    out += gen_memory_work.unchecked(d["memwork"]) if d.get("memwork", ()) != () else []
    return out


def fine(d: dict, todo: list[dict]) -> list[str]:
    """What was really checked and is in order. What could not be checked is in unchecked(), never here."""
    troubled = {i["of"] for i in todo}
    return [label for of, label, known in (
        ("gateway", "Gateway", d["gateway"] == "ok"), ("disk", _("server disk"), d["disk"] is not None),
        ("ram", _("server memory"), d["ram"] is not None and d["ram"] < DISK_WARN),
        ("cron", _("cron jobs"), d["jobs_ok"] and d["ledger"] is not None), ("delivery", _("delivery to the chats"), d["jobs_ok"]),
        ("scanner", _("command scanner"), d["scanner"] is not None),
        # an old snapshot or a short history gives no answer, and no answer is not a yes
        ("quota", _("subscription quota"), bool(d["quota"]) and all(w["enough"] for w in d["quota"])),
        ("approvals", _("approvals"), d["pending"] is not None), ("tools", _("tools"), d["tools"] is not None),
        ("rules", _("the agent's rules"), bool(d.get("rules")) and gen_rules.known(d["rules"])),
        ("memwork", _("memory"), bool(d.get("memwork")) and gen_memory_work.known(d["memwork"])),
    ) if known and of not in troubled]


def _row(i: dict) -> str:
    where = {"over": _("Overview"), "cost": _("Cost"), "mem": _("Memory"), "cron": _("Automation")}[i["view"]]
    if i["view"] == "over":
        where = _("Security") if i["at"] == "security" else _("Server")
    age = f'<span class="att-age">{esc(fmt_age(i["age"]))}</span>' if i["age"] is not None else ""
    return (f'<a class="att" href="#{i["view"]}" data-go="{i["view"]}" data-at="{i["at"]}">'
            f'<span class="edot" style="background:{i["color"]}"></span><span class="att-t">{i["html"]}</span>'
            f'{age}<span class="att-go">{esc(where)} →</span></a>')


def _calm(color: str, text: str) -> str:
    return f'<div class="att"><span class="edot" style="background:{color}"></span><span class="att-t"><b>{text}</b></span></div>'


def fresh() -> str:
    """How old the page is. It is a file: only the reader's clock knows, so the script fills this in."""
    return '<span class="fresh" data-fresh></span>'


def card(body: str, pill: str = "") -> str:
    return f'<div class="card full attn" id="attention"><div class="uhead"><h2>{_("Needs attention")}</h2>{pill}</div>{body}</div>'


def build(d: dict, banner: bool | None = False) -> str:
    """`banner`: the page already shows "a paid model is answering" above this block; None: it could
    not be built, so nobody has checked which model answers."""
    todo, blind = items(d), unchecked(d) + ([_("which model answers")] if banner is None else [])
    rows = "".join(_row(i) for i in todo[:SHOWN])
    if len(todo) > SHOWN:
        rows += ('<div class="att att-more">' + esc(_("…and {n} more").format(n=len(todo) - SHOWN) + ": "
                                                   + ", ".join(i["short"] for i in todo[SHOWN:])) + '</div>')
    if not todo:
        if banner:
            rows = _calm(AMBER, _("Only what the banner above says"))
        elif blind:
            rows = _calm("var(--ink3)", _("No problems in what could be checked"))
        else:
            rows = _calm("var(--ok)", _("Nothing needs your attention"))
    if blind:
        rows += f'<div class="att-na">{_("Not checked")}: {esc(", ".join(blind))}.</div>'
    good = fine(d, todo)
    if good:
        rows += (f'<div class="att-ok" role="group" aria-label="{esc(_("Checked and fine"))}">'
                 + "".join(f"<span>{esc(g[:1].upper() + g[1:])}</span>" for g in good) + '</div>')
    return card(rows, fresh())


def broken() -> str:
    """What stands here when the block itself fails: an empty place would read as "all is well"."""
    return card(_calm(RED, _("This block could not be built; see the dashboard log")))
