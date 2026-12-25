"""«What to change» — at most three conclusions drawn from the cards of this tab by plain rules.

«Needs attention» says what happened; here is what to change so that it stops: the evidence in
numbers and the name of the setting (checked against the core, v1.1.0). No model takes part. A rule
that has no honest advice for a case says nothing about it.
"""
from __future__ import annotations

import time
from datetime import datetime

from . import gen_helpers, gen_usage
from .common import active, esc, fmt_usd, is_free_row, num, primary, primary_id, scalar, sql_str, tz, usage_from, yaml_get
from .gen_cron import read_jobs
from .gen_skill_use import SMALL
from .gen_tool_failures import WINDOW_DAYS, kind_label
from .i18n import _, date_fmt

SHOWN = 3
HELPER_USD = 1.0            # a month; below this the change is not worth the effort
LIMIT_TURNS = 3
CRON_SHARE = 30             # percent of the subscription; below this the jobs are not what eats it
LEAD_S = 6 * 3600           # a window of a few hours is over before anybody moves a job
CARDS = {"quota": "quota", "helpers": "helpers", "tools": "toolfail", "turns": "answers", "skills": "skilluse"}

# Failures of the environment the owner can do something about. A timeout has a setting only in the terminal.
FIXABLE = frozenset({"command_not_found", "no_access", "auth", "rate_limit", "network", "killed"})


def _quota(windows: list[dict]) -> dict | None:
    ending = [w for w in windows if w["runs_out"] is not None and w["reset"] and w["reset"] - w["runs_out"] >= LEAD_S]
    pid = primary_id()
    # with a cron-wide model of their own (cron/scheduler.py) the jobs are not what eats the subscription
    if not ending or gen_helpers.is_set("cron.model") or (
            gen_helpers.is_set("cron.model_provider") and yaml_get("cron.model_provider") != pid):
        return None
    jobs = [j for j in read_jobs() or [] if j.get("enabled", True) and not j.get("no_agent")
            and j.get("provider") in (None, "", pid) and not is_free_row(j.get("provider") or "", j.get("model") or "")]
    share = scalar(f"SELECT 100.0 * sum(CASE WHEN source='cron' THEN input_tokens + output_tokens ELSE 0 END) / "
                   f"sum(input_tokens + output_tokens) FROM {usage_from()} WHERE billing_provider={sql_str(pid)} AND {active()} "
                   "AND started_at >= strftime('%s','now','-7 days')", default=0)
    if not jobs or share < CRON_SHARE:
        return None
    w = min(ending, key=lambda w: w["runs_out"])
    return {"window": w["label"], "runs_out": w["runs_out"], "reset": w["reset"], "jobs": len(jobs), "share": round(share)}


def _helpers(rows: list[dict]) -> dict | None:
    tasks: dict = {}
    for r in rows:
        # how good a spoken answer must be is a choice of the owner, not a leak
        if r["kind"] == "paid" and gen_helpers.has_own_model(r["task"]) and r["task"] != gen_helpers.CONVERSATION:
            tasks.setdefault(r["task"], []).append(r)
    costly = sorted(((sum(r["usd"] for r in part), task) for task, part in tasks.items()), reverse=True)
    costly = [(usd, task) for usd, task in costly if usd >= HELPER_USD]
    if not costly:
        return None
    usd, task = costly[0]
    part = sorted(tasks[task], key=lambda r: -r["usd"])
    return {"task": task, "usd": usd, "models": list(dict.fromkeys(r["model"] for r in part)),
            "setting": part[0]["setting"], "pinned": part[0]["pinned"], "more": len(costly) - 1,
            "subscription": primary()["billing"] == "subscription"}


def _tools(rows: list[dict]) -> dict | None:
    loud = [r for r in rows if r["loud"] and (r["kind"] in FIXABLE or (r["kind"], r["tool"]) == ("timeout", "terminal"))]
    return {**{k: loud[0][k] for k in ("tool", "kind", "count", "calls")}, "more": len(loud) - 1} if loud else None


def _turns(data: dict) -> dict | None:
    cut = data["problems"]["limit"]
    if cut < LIMIT_TURNS:
        return None
    cap = yaml_get("agent.max_turns")
    return {"limit": cut, "turns": data["turns"], "since": data["since"], "cap": int(cap) if cap.isdecimal() else None}


def _skills(data: dict) -> dict | None:
    if data["tokens"] < SMALL:
        return None
    return {"unused": len(data["unused"]), "total": data["total"], "tokens": data["tokens"]}


def collect(helpers, tools, skills, turns, quota) -> dict:
    """{"items": [{"rule", …the evidence}], the most valuable first, "blind": [rules that had nothing to look at]}.
    The arguments are what the collect() of each card returned; None = that card could not be read."""
    seen = {"quota": quota if any(w["enough"] is not None for w in quota or []) or quota == [] else None,
            "helpers": helpers["rows"] if helpers and helpers["separated"] else None,
            "tools": tools, "turns": turns,
            "skills": None if skills and skills.get("early") else skills}     # too few records to call a skill unused
    rules = {"quota": _quota, "helpers": _helpers, "tools": _tools, "turns": _turns, "skills": _skills}
    items = []
    for name, rule in rules.items():
        found = rule(seen[name]) if seen[name] is not None else None
        if found:
            items.append({"rule": name, **found})
    return {"items": items, "blind": [name for name, data in seen.items() if data is None]}


def _moment(ts: float) -> str:
    return date_fmt(datetime.fromtimestamp(ts, tz()), "%d.%m %H:%M")


def _tool_action(kind: str) -> str:
    return {"command_not_found": _("Install the missing program on the server or tell the agent not to call it"),
            "no_access": _("Give the agent access or tell it not to go there"),
            "auth": _("Renew the key or sign in again"),
            "rate_limit": _("Let the agent call this service less often or raise its limit"),
            "network": _("Check that the address opens from the server"),
            "killed": _("Run heavy commands one at a time or add memory to the server"),
            "timeout": _("Raise <code>terminal.timeout</code> or have long commands run in the background")}[kind]


def _words(i: dict) -> tuple[str, str, str, str]:
    """(the problem, its numbers, what to do, how), ready HTML."""
    if i["rule"] == "quota":
        window, reset = esc(_(i["window"])), _moment(i["reset"])
        why = (_("At its last pace the quota ({w}) should have run out by now; it resets on {r}.").format(w=window, r=reset)
               if i["runs_out"] <= time.time() else
               _("At this pace the quota ({w}) ends on {t}, and it resets on {r}.").format(w=window, t=_moment(i["runs_out"]), r=reset))
        return (_("The quota will not last until its reset"),
                why + " " + _("Scheduled jobs take {p}% of its tokens over 7 days (jobs: {n}).").format(p=i["share"], n=i["jobs"]),
                _("Move heavy scheduled jobs past the quota reset"),
                _("Another way is a model outside the subscription for all of them, <code>cron.model</code> with <code>cron.model_provider</code>, but that is paid separately."))
    if i["rule"] == "helpers":
        why = _("{usd} in 30 days on {model}.").format(usd="≈" + fmt_usd(i["usd"]),
                                                       model=esc(", ".join(m or _("model not named") for m in i["models"])))
        if i["more"]:
            why += " " + _("Other tasks above {usd}: {n}.").format(usd=fmt_usd(HELPER_USD), n=i["more"])
        if i["task"] == "image_generation":
            how = _("The setting is <code>{s}</code>.").format(s=esc(i["setting"]))
        else:
            block = i["setting"].rpartition(".")[0]
            how = _("The settings are <code>{b}.provider</code> and <code>{b}.model</code>.").format(b=esc(block))
            if i["pinned"] and i["subscription"]:
                how += " " + _("If you clear them, the main model does it within the subscription, as long as it is able to.")
            elif i["pinned"] is False:
                how += " " + _("They are empty now, so the task goes to whichever model is available.")
        task = esc(gen_helpers.task_words(i["task"])[0])
        return (_("A background task costs money: “{task}”").format(task=task), why,
                _("Pick a cheaper model for the task “{task}”").format(task=task), how)
    if i["rule"] == "tools":
        why = _("{tool}: “{kind}”. Calls that ended this way over {d} days: {n} of {m}.").format(
            tool=esc(gen_usage.pretty_tool(i["tool"])), kind=esc(kind_label(i["kind"])), d=WINDOW_DAYS, n=i["count"], m=i["calls"])
        if i["more"]:
            why += " " + _("Other failures you can fix: {n}.").format(n=i["more"])
        return _("A tool keeps failing"), why, _tool_action(i["kind"]), ""
    if i["rule"] == "turns":
        since = " " + _("since {t}").format(t=_moment(i["since"])) if i["since"] is not None else ""
        now = " " + _("(now {n})").format(n=i["cap"]) if i["cap"] else ""
        return (_("Big tasks stop half way"),
                _("Answers cut off by the step limit{since}: {n} of {m}.").format(since=since, n=i["limit"], m=i["turns"]),
                _("Raise the step limit or split big tasks"),
                _("The setting is <code>agent.max_turns</code>{now}; an answer with more steps costs more.").format(now=now))
    return (_("The agent carries skills it does not open"),
            _("There are {n} of them out of {m}, and they take about {t} tokens of every request.").format(
                n=i["unused"], m=i["total"], t=num(i["tokens"])),
            _("Switch off the skills nobody opens"),
            _("Run <code>hermes skills config</code> on the server or list them in <code>skills.disabled</code>; nothing is deleted."))


def _name(rule: str) -> str:
    return {"quota": _("subscription quota"), "helpers": _("background tasks"), "tools": _("tool failures"),
            "turns": _("step limit"), "skills": _("unused skills")}[rule]


def card(data: dict) -> str:
    items, blind = data["items"], data["blind"]
    rows = ""
    for i in items[:SHOWN]:
        problem, why, action, how = _words(i)
        rows += (f'<a class="att" href="#cost" data-go="cost" data-at="{CARDS[i["rule"]]}">'
                 f'<span class="edot" style="background:var(--part)"></span><span class="att-t"><b>{problem}</b>'
                 f'<span class="ev">{why}</span><span class="do"><em>{esc(_("Do"))}</em>{action}{"." if how else ""} {how}</span></span>'
                 f'<span class="att-go">{esc(_("details"))} →</span></a>')
    if len(items) > SHOWN:
        rows += ('<div class="att att-more">' + esc(_("…and {n} more").format(n=len(items) - SHOWN) + ": "
                                                   + ", ".join(_name(i["rule"]) for i in items[SHOWN:])) + '</div>')
    if not items:
        calm = (_("There was nothing to draw conclusions from") if len(blind) == len(CARDS) else
                _("No suggestions in what could be checked") if blind else _("No suggestions"))
        rows = (f'<div class="att"><span class="edot" style="background:var(--ink3)"></span><span class="att-t"><b>{esc(calm)}</b></span></div>'
                '<div class="att-na">' + esc(_("The page looks for: a background task that costs {usd} or more in 30 days on a paid model, a quota that ends before its reset, a tool that keeps failing for a reason you can remove, {t} or more answers cut off by the step limit, skills nobody opens that take {s} tokens or more.").format(
                    usd=fmt_usd(HELPER_USD), t=LIMIT_TURNS, s=num(SMALL))) + '</div>')
    if blind:
        rows += f'<div class="att-na">{esc(_("Not checked"))}: {esc(", ".join(_name(b) for b in blind))}.</div>'
    return f'<div class="card full" id="advice"><div class="uhead"><h3>{esc(_("What to change"))}</h3></div>{rows}</div>'
