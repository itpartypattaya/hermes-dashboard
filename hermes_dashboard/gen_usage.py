"""«API usage — tokens and cost» + «Analytics» sections.

All numbers come from state.db (sessions + messages). Money is shown by the
best available layer, always labelled:
  1. billing export / Cost API (providers.paid[].cost_cache) — only while the
     data covers the window (data_age_days ≤ providers.cost_fresh_days);
  2. the Hermes core estimate (sessions.estimated_cost_usd, cost_status='estimated');
  3. tariff × tokens (providers.paid[].in_per_m / out_per_m).
Manual readings (prepaid balances, credits typed by hand) are deliberately not
supported: they rot on the page without anyone noticing.
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from datetime import datetime, timedelta

from . import gen_chats, provider_status, quota_history
from .common import (
    _host, active, connect_ro, cost_age_days, duration, esc, eff_bar, fmt_tok, fmt_usd, free_cond, home,
    forced_fallback_of, is_free_row, local_day, metrics, num, parse_ts, primary, primary_cond, primary_model, provider_cond,
    price_of, prices, provider_name, read_json, recall, recorded_id,
    remain_color, reserves, reserves_stated, sec,
    simple_bar, today, tz, ubar, unlisted, usage_from, yaml_get,
)
from .config import DEFAULTS, current
from .gen_cron import dow_label
from .i18n import _, date_fmt, number
from .quota_history import QUOTA_FRESH_S

# ── queries ─────────────────────────────────────────────────────────────

AGG_SQL = """
    SELECT count(DISTINCT id) sess,
           coalesce(sum(input_tokens),0)     in_tok,
           coalesce(sum(output_tokens),0)     out_tok,
           coalesce(sum(reasoning_tokens),0)  reason,
           coalesce(sum(cache_read_tokens),0) cache,
           coalesce(sum(api_call_count),0)    calls,
           coalesce(sum(cost_usd),0)          core_usd,
           -- what the core could not price: only this part needs the tariff
           coalesce(sum(CASE WHEN cost_usd IS NULL THEN input_tokens END),0)  unpriced_in,
           coalesce(sum(CASE WHEN cost_usd IS NULL THEN output_tokens END),0) unpriced_out,
           -- how it is paid for, as far as the core knows
           count(*) n, coalesce(sum(included),0) included, coalesce(sum(own_server(base_url)),0) own,
           coalesce(sum(CASE WHEN cost_usd IS NULL AND NOT included AND NOT own_server(base_url)
                             THEN api_call_count END),0) no_price,
           coalesce(max(base_url),'') url
    FROM {source}
    WHERE ({cond}) AND {active} AND {since} >= strftime('%s','now',?)
"""


def agg_where(db, days: int, cond: str, helpers: bool = True, since: str = "started_at") -> dict:
    """Totals of the calls that match `cond`; see usage_from() for what a row is and for its two times."""
    return dict(recall(("usage", days, cond, helpers, since), lambda: dict(db.execute(
        AGG_SQL.format(source=usage_from(helpers), cond=cond, active=active(), since=since), (f"-{days} days",)).fetchone())))


def usage_rows(db, cond: str, by: tuple, days: int = 30) -> list[dict]:
    """Sums of AGG_SQL for the calls that match `cond`, one row per value of the columns `by`."""
    names = ", ".join(f"coalesce({c},'') {c}" for c in by)
    sql = AGG_SQL.replace("SELECT", f"SELECT {names},", 1) + " GROUP BY " + ", ".join(str(n + 1) for n in range(len(by)))
    return [dict(r) for r in recall(("usage by", by, days, cond), lambda: [dict(r) for r in db.execute(
        sql.format(source=usage_from(), cond=cond, active=active(), since="started_at"), (f"-{days} days",))])]


def session_counts(db, days: int, cond: str) -> dict:
    """Tool calls and messages: kept per conversation, not per provider."""
    # the condition may look at `base_url`, as the rows of usage_from() name it
    url = "coalesce(billing_base_url,'')" if "billing_base_url" in {r[1] for r in db.execute("PRAGMA table_info(sessions)")} else "''"
    return dict(db.execute("SELECT coalesce(sum(tool_call_count),0) tools, coalesce(sum(message_count),0) msgs "
                           f"FROM (SELECT *, {url} base_url FROM sessions) WHERE (" + cond + ") AND started_at >= strftime('%s','now',?)",
                           (f"-{days} days",)).fetchone())


def tool_calls(db, days: int) -> dict[str, int]:
    """Calls by the name of the tool. One pass: `messages` holds whole files, and reading it costs a second on a large agent."""
    return recall(("tools", days), lambda: {r[0]: r[1] for r in db.execute(
        "SELECT tool_name, count(*) FROM messages WHERE tool_name IS NOT NULL AND tool_name != '' "
        "AND timestamp >= strftime('%s','now',?) GROUP BY tool_name", (f"-{days} days",))})


def tool_count(calls: dict[str, int], like: str, not_like: str | None = None) -> int:
    """Calls of the tools whose name matches a LIKE pattern of the settings."""
    def matches(name: str, pattern: str) -> bool:
        return re.fullmatch(re.escape(pattern).replace("%", ".*").replace("_", "."), name, re.I | re.S) is not None
    # mcp__server__tool since Hermes 1.0, mcp_server_tool before: one pattern has to find both
    return sum(n for name, n in calls.items() if matches(name.replace("mcp__", "mcp_"), like)
               and not (not_like and matches(name, not_like)))


LOG_FILES = ("logs/agent.log", "logs/agent.log.1")
_TS_RE = re.compile(r"^(\d{4}-\d\d-\d\d)")


def log_count(pattern: str) -> tuple[int, str]:
    """(matching lines in agent.log(.1), 'since DD.MM' — the real start of the window).

    STT lives outside tool telemetry, so the only source is the agent log whose
    window is its rotation (a week or two), not "30 days" — say so next to the number.
    """
    total, first = 0, None
    rx = re.compile(pattern)
    for name in reversed(LOG_FILES):
        p = home() / name
        if not p.is_file():
            continue
        try:
            with p.open(encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if first is None:
                        m = _TS_RE.match(line)
                        if m:
                            first = m.group(1)
                    if rx.search(line):
                        total += 1
        except OSError:
            pass
    since = ""
    if first:
        try:
            since = _("since") + " " + date_fmt(datetime.strptime(first, "%Y-%m-%d"))
        except ValueError:
            since = ""
    return total, since


# as the core's own apps call them (apps/desktop/src/lib/session-source.ts); the setting `sources` wins
SOURCE_NAMES = {
    "discord": "Discord", "whatsapp": "WhatsApp", "whatsapp_cloud": "WhatsApp", "slack": "Slack", "signal": "Signal",
    "matrix": "Matrix", "mattermost": "Mattermost", "email": "Email", "sms": "SMS", "bluebubbles": "iMessage",
    "teams": "Microsoft Teams", "google_chat": "Google Chat", "dingtalk": "DingTalk", "feishu": "Feishu", "wecom": "WeCom",
    "weixin": "WeChat", "qqbot": "QQ", "irc": "IRC", "homeassistant": "Home Assistant", "webhook": "Webhook",
    "api_server": "API", "acp": "ACP",
}


def source_breakdown(db, days: int, cond: str):
    cfg = current()
    labels = {**SOURCE_NAMES, "desktop": _("Desktop app"), "oneshot": _("One-off commands"), "kanban": _("Task board"), **cfg.get("sources", {})}
    rs = db.execute(
        "SELECT coalesce(source,'—') s, count(DISTINCT id) c FROM " + usage_from(helpers=False) + " "
        "WHERE " + cond + " AND " + active() + " AND started_at >= strftime('%s','now',?) "
        "GROUP BY s ORDER BY c DESC", (f"-{days} days",)).fetchall()
    return [(_(str(labels.get(r["s"], r["s"]))), r["c"]) for r in rs]


TOOL_LABELS = {
    "terminal": "Terminal / shell", "read_file": "Read files", "write_file": "Write files",
    "search_files": "Search files", "web_search": "Web search", "web_extract": "Web search",
    "memory": "Memory", "skill_view": "Skills", "vision_analyze": "Vision / OCR",
    "patch": "Code edits", "execute_code": "Code execution", "cronjob": "Cron",
    "session_search": "Session search", "speak": "Voice (TTS)", "image_generate": "Images",
    "delegate_task": "Subagents",
}


def pretty_tool(n: str) -> str:
    if n in TOOL_LABELS:
        return _(TOOL_LABELS[n])
    plain = n.replace("mcp__", "mcp_", 1)       # Hermes 1.0 doubled the underscores
    for g in current().get("usage.tool_groups", []):
        if g.get("prefix") and plain.startswith(g["prefix"]):
            return str(g.get("label") or g["prefix"])
    if n.startswith("mcp__"):                   # only this form says where the server's name ends
        return n[5:].partition("__")[0].replace("_", " ")
    return n.replace("mcp_", "").replace("_", " ")


def _forecast_line(f: dict, now: float) -> str:
    """Will this window last until its reset; empty when it is already used up, which the bar shows."""
    def moment(ts: float) -> str:
        d = datetime.fromtimestamp(ts, tz())
        return f"{dow_label(d.strftime('%w'))} {date_fmt(d, '%d.%m %H:%M')}"

    end, reset = f["runs_out"], f["reset"]
    if end is not None and end <= now:
        return _("At the pace of the last reading it should have run out by now. This is a projection, not a measurement.")
    if end is not None:
        return _("At the current pace it runs out on {t}, {d} before the reset. This is a projection, not a promise.").format(
            t=moment(end), d=duration(reset - end))
    if f["enough"]:
        return _("At the current pace it is enough until the reset. This is a projection, not a promise.")
    if f["enough"] is False:
        return ""
    if reset is None or reset <= now:
        return _("No forecast: the time of the next reset is not known.")
    if f["since"] is None:
        return _("No forecast: the history of readings cannot be read.")
    return _("Too early to forecast: the history of this window has been collected since {t}.").format(t=moment(f["since"]))


def quota_card() -> str:
    """Subscription quota of the primary provider (providers.primary.quota_cache), with its age.

    The collector keeps the previous cache when it gets no answer, and that is exactly
    when the quota is likely to be gone: the time left is therefore counted from the
    reset itself, and a window that has reset since the snapshot shows no remainder.
    """
    data = quota_history.cached()
    if not data:
        return ""
    plan = data.get("plan") or "—"
    now = time.time()
    fetched = parse_ts(data.get("fetched_at"))
    fresh = fetched is not None and now - fetched <= QUOTA_FRESH_S
    bars = ""
    for w, f in zip(data["windows"], quota_history.forecast(now)):
        rem = float(w.get("remaining_percent", 0))
        reset = parse_ts(w.get("reset_at"))
        name = esc(_(str(w.get("label", ""))))
        if reset is not None and reset <= now and (fetched is None or reset > fetched):
            bars += (f'<div class="ubar"><div class="ubh"><span>{name}</span><b>—</b></div>'
                     f'<div class="ubp">{esc(_("this window has reset since the snapshot; no new reading yet"))}</div></div>')
            continue
        sub = _("quota window")
        if reset is not None and reset > now:
            sub = (_("resets {t}").format(t=date_fmt(datetime.fromtimestamp(reset, tz()), "%d.%m %H:%M"))
                   + " · " + _("in {t}").format(t=duration(reset - now)))
        line = _forecast_line(f, now) if fresh else ""
        bars += (
            f'<div class="ubar"><div class="ubh"><span>{name}</span>'
            f'<b>{esc(_("{n}% free").format(n=f"{rem:.0f}"))}</b></div>'
            f'<div class="ubt"><span class="ubf" style="width:{max(2,min(100,rem)):.0f}%;'
            f'background:{remain_color(rem) if fresh else "var(--ink3)"}"></span></div>'
            f'<div class="ubp">{sub}</div>'
            + (f'<div class="ubp">{esc(line)}</div>' if line else "") + '</div>'
        )
    label = primary()["label"]
    if fresh:
        title, pill, stale = _("{p} limits right now"), f'<span class="pill p-ok">{esc(_("plan"))} {esc(plan)}</span>', ""
    else:
        title = _("{p} limits — old snapshot")
        when = (_("as of {t} · {a} ago").format(t=date_fmt(datetime.fromtimestamp(fetched, tz()), "%d.%m %H:%M"),
                                                a=duration(now - fetched)) if fetched is not None else _("age unknown"))
        pill = f'<span class="pill p-part">{esc(when)}</span>'
        stale = _("The collector has not received a new reading since then; the build log says why.") + " "
    source = (_("Remainder of the subscription quota (the provider usage API). As many windows as upstream returns are shown; the window length is not labelled by hand — the horizon is computed from the reset time. When a window hits zero, answers are forced onto the paid fallback.")
              if reserves_stated() else
              _("What is left of the quota, as the provider reports it. When a window hits zero, the main model stops answering until the reset."))
    return (
        f'<div class="card full" id="quota"><div class="uhead"><h3>{esc(title.format(p=label))}</h3>{pill}</div>'
        + bars
        + f'<div class="algo" style="margin-top:12px">{esc(stale)}{esc(source)}</div></div>'
    )


def _detail(line: str) -> str:
    """A line of `hermes usage` in the language of the page; one nobody has seen before is shown as it is."""
    said = re.fullmatch(r"Credits balance: (.+)", line)
    if said:
        return _("balance: {v}").format(v=_("no limit") if said[1] == "unlimited" else said[1])
    said = re.fullmatch(r"API key usage: (\S+) total((?: • \S+ (?:today|this week|this month))*)", line)
    if said:
        parts = [_("spent with this key: {v}").format(v=said[1])]
        for word, words in (("today", _("today {v}")), ("this week", _("this week {v}")), ("this month", _("this month {v}"))):
            part = re.search(rf"• (\S+) {word}", said[2])
            parts += [words.format(v=part[1])] if part else []
        return " · ".join(parts)
    said = re.fullmatch(r"Extra usage: (.+)", line)
    if said:
        return _("usage above the plan: {v}").format(v=said[1])
    said = re.match(r"You have (\d+) resets? banked", line)
    return _("resets of the quota in reserve: {n}").format(n=said[1]) if said else line


def balance_card() -> str:
    """What is left at the providers in use, as each of them tells Hermes, and whether its key works.

    A provider that tells nothing is named as such: an empty place would read as zero, or as "all is well".
    """
    known = provider_status.known()
    if len(known) < 2 and not any((e.get("snapshot") or {}).get("details") for _pid, e in known):
        return ""
    now, rows = time.time(), ""
    for i, (pid, entry) in enumerate(known):
        state, until, _why = provider_status.state_of(pid)
        words = {"ok": _("in use by Hermes"), "rejected": _("the key was rejected — sign in again"), "cooldown": _("paused by a limit")}.get(state, "—")
        if state == "cooldown" and until:
            words = _("paused until {t}").format(t=date_fmt(datetime.fromtimestamp(until, tz()), "%d.%m %H:%M"))
        color = {"ok": "var(--ok)", "rejected": "var(--no)", "cooldown": "var(--part)"}.get(state, "var(--ink3)")
        snap = entry.get("snapshot") or {}
        lines = [_detail(d) for d in snap.get("details", [])]
        if pid != primary()["id"]:              # the windows of the main model have a card of their own
            lines += [_("{w}: {n}% free").format(w=_("limit of the key") if w["upstream_label"] == "API key quota" else _(w["label"]),
                                                 n=f'{w["remaining_percent"]:.0f}') for w in snap.get("windows", [])]
        if entry.get("silent_at"):
            lines = [_("The provider does not tell Hermes what is left on the account.")]
        elif not lines:
            lines = [_("What is left is shown in the card of the limits.") if snap.get("windows") else _("No answer yet about what is left.")]
        else:
            at = parse_ts(snap.get("fetched_at"))
            if at is None or now - at > QUOTA_FRESH_S:
                lines.append(_("as of {t} · {a} ago").format(t=date_fmt(datetime.fromtimestamp(at, tz()), "%d.%m %H:%M"),
                                                             a=duration(now - at)) if at else _("age unknown"))
        rows += (f'<div class="ubar"{" style=margin-top:14px" if i else ""}><div class="ubh"><span>{esc(provider_name(pid))}</span>'
                 f'<b style="color:{color}">{esc(words)}</b></div>' + "".join(f'<div class="ubp">{esc(line)}</div>' for line in lines) + '</div>')
    return (f'<div class="card full" id="balance"><div class="uhead"><h3>{esc(_("Keys and balances"))}</h3></div>{rows}'
            f'<div class="algo" style="margin-top:12px">{_("Hermes asks the providers itself; the page does not read its keys.")}</div></div>')


TOKEN_TYPE_LABELS = {
    "input_cache_write_5m": "Cache write · 5m", "input_cache_write_1h": "Cache write · 1h",
    "input_cache_read": "Cache read", "input_no_cache": "Input without cache", "output": "Output",
}
TOKEN_TYPE_COLORS = {
    "input_cache_write_5m": "var(--part)", "input_cache_write_1h": "var(--part)",
    "input_cache_read": "var(--avail)", "input_no_cache": "var(--brand)", "output": "var(--ok)",
}


def fresh_bill(p: dict) -> dict | None:
    """The provider's own invoice (cost_cache) while it is recent enough to stand for real money."""
    cfg = current()
    cost = read_json(cfg.path_in_home(p["cost_cache"])) if p.get("cost_cache") else None
    age = cost_age_days(cost)
    if not (cost and "usd_30d" in cost and age is not None):
        return None
    return cost if age <= cfg.number("providers.cost_fresh_days", 6, int) else None


def has_tariff(p: dict) -> bool:
    return bool(float(p.get("in_per_m") or 0) or float(p.get("out_per_m") or 0))


def has_plan(p: dict) -> bool:
    """providers.prices names a monthly price for the provider of this entry."""
    return bool((price_of(p["id"]) or {}).get("plan"))


def tariff_only(a: dict) -> bool:
    """The core priced none of this usage, so all of it goes by the tariff."""
    return a["core_usd"] <= 0


def usd_of(a: dict, p: dict, flat: bool) -> float:
    """Estimate for a part of a provider's usage; `flat` is tariff_only() of the whole of it."""
    i, o = (a["in_tok"], a["out_tok"]) if flat else (a["unpriced_in"], a["unpriced_out"])
    return (0.0 if flat else float(a["core_usd"])) + i / 1e6 * float(p.get("in_per_m", 0)) + o / 1e6 * float(p.get("out_per_m", 0))


def judge(a: dict, p: dict | None = None, flat: bool | None = None) -> tuple[str, float | None]:
    """(kind, usd) of usage by its tariff `p` or, without one, by what Hermes recorded.

    paid — money; subscription; free — priced at zero; local — a server of one's own; noprice — nobody knows,
    which is not the same as zero. usd is None for everything but paid. A sum of calls with and without a
    price is what is known of it; `no_price` in `a` counts the rest.
    """
    # what dashboard.json says about its own entry is stronger than an address
    if a["n"] and a["included"] == a["n"] and not (p or {}).get("stated"):
        return "subscription", None
    if p and has_tariff(p):
        return "paid", usd_of(a, p, tariff_only(a) if flat is None else flat)
    if a["core_usd"] > 0:
        return "paid", float(a["core_usd"])
    if a["no_price"]:
        return "noprice", None
    return ("local" if a["own"] else "free"), None


def settle(parts: list[dict], p: dict | None = None) -> tuple[str, float | None]:
    """judge() of a provider that may serve a subscription and an API at once: `parts` are cut by `included`."""
    said = [judge(a, p) for a in parts]
    if any(kind == "paid" for kind, _usd in said):
        return "paid", sum(usd or 0 for _kind, usd in said)
    return next((kind, None) for kind in ("noprice", "local", "free", "subscription") if (kind, None) in said)


def main_entry(prim: dict) -> dict | None:
    """The main model as an entry of providers.paid, None when its tokens are not billed."""
    if prim["billing"] in ("subscription", "free", "local"):
        return None
    return {"id": prim["id"], "label": prim["label"], "in_per_m": prim.get("ref_in_per_m"), "out_per_m": prim.get("ref_out_per_m"),
            "cost_cache": prim.get("cost_cache"), "stated": prim["billing_stated"]}


def plans(prim: dict, seen: list[dict]) -> tuple[float, list[str]]:
    """($ a month, names without a price) of the subscriptions beside the main model's. `seen`: usage by provider and `included`.
    A price from the settings is paid whether or not the plan was used."""
    main = price_of(prim["id"], prim["url"])
    # a main model that is billed by tokens can have a plan next to it; its price has no other place
    rest = [p for p in prices() if p["plan"] and not (p == main and prim["billing"] == "subscription")]
    names = [provider_name(p["id"]) for p in rest if p["usd_month"] is None]
    names += [provider_name(r["billing_provider"], r["url"]) for r in seen
              if r["included"] and price_of(r["billing_provider"], r["url"]) is None
              and (r["billing_provider"] != prim["id"] or r["endpoint"] not in ("", prim["url"]))]
    return sum(p["usd_month"] or 0 for p in rest), list(dict.fromkeys(names))


def _best_est(a: dict, in_rate: float, out_rate: float) -> tuple[float, str]:
    """(usd, 'core' | 'mixed' | 'tariff') — the core's own price where it has one, the tariff for the rest."""
    if not (in_rate or out_rate):
        return float(a["core_usd"]), "core"
    if tariff_only(a):
        return a["in_tok"] / 1e6 * in_rate + a["out_tok"] / 1e6 * out_rate, "tariff"
    rest = a["unpriced_in"] / 1e6 * in_rate + a["unpriced_out"] / 1e6 * out_rate
    return float(a["core_usd"]) + rest, "mixed" if rest else "core"


def paid_card(p: dict, a7: dict, a30: dict, side: int, answers30: dict, forced30: dict) -> tuple[str, float]:
    """One usage-billed provider. Returns (html, usd_30d used in totals).

    answers30 and forced30 are the chats it answered lately, a7 and a30 the usage that
    began in the window, `side` the helper requests among a30.
    """
    cfg = current()
    label = str(p.get("label") or p["id"])
    in_rate, out_rate = float(p.get("in_per_m") or 0), float(p.get("out_per_m") or 0)
    kind = "paid" if has_tariff(p) or not a30["calls"] else judge(a30)[0]
    from_config = bool(p.get("billing"))        # made of the chain in config.yaml, nobody has said that it is paid
    est30, est_src = _best_est(a30, in_rate, out_rate)
    est7, _s = _best_est(a7, in_rate, out_rate)

    cost = read_json(cfg.path_in_home(p["cost_cache"])) if p.get("cost_cache") else None
    age = cost_age_days(cost)
    through = (cost or {}).get("data_through")
    have_export = bool(cost and "usd_30d" in cost)
    real = fresh_bill(p) is not None
    source = (cost.get("source") or "api") if real else None
    usd30 = float(cost["usd_30d"]) if real else est30
    usd7 = float(cost.get("usd_7d", 0)) if real else est7
    stale = have_export and not real

    est_lbl = (_("Hermes core estimate") if est_src == "core" else _("core estimate + tariff") if est_src == "mixed"
               else _("tariff estimate ${i}/${o} per 1M").format(i=number(f"{in_rate:.2f}"), o=number(f"{out_rate:.2f}")))
    if real:
        sub = _("real $ over 30 days") + f" · {fmt_usd(usd7)} " + _("over 7d")
        pill = (f'<span class="pill p-part">{esc(_("PAID · billing export"))}</span>' if source == "csv"
                else f'<span class="pill p-part">{esc(_("PAID · Cost API"))}</span>')
        src_note = _("Real money from the {src} (the estimate would be ≈{e}).").format(
            src=_("billing export") if source == "csv" else _("Cost API"), e=fmt_usd(est30)) + " "
    else:
        sub = f"{est_lbl} · " + _("30 days") + f" · {fmt_usd(usd7)} " + _("over 7d")
        pill = f'<span class="pill p-part">{esc(_("PAID · usage billing"))}</span>'
        src_note = ((_("Hermes core estimate from its own price table (estimated_cost_usd).") if est_src != "tariff" else "")
                    + ("" if est_src == "core" else " " + _("Estimate by the public tariff (${i}/1M input, ${o}/1M output).").format(
                        i=number(f"{in_rate:.2f}"), o=number(f"{out_rate:.2f}"))
                       + " " + _("Cache reads and writes are not part of the tariff estimate — the real bill is usually higher."))
                    ).strip() + " "
        if kind == "noprice":
            sub, pill = _("Hermes has no price for this model"), f'<span class="pill p-part">{esc(_("price unknown"))}</span>'
            src_note = ""
        elif kind != "paid":
            sub, pill = _("no bill per token over 30 days"), f'<span class="pill p-ok">{esc(_("$0 per token"))}</span>'
        if not has_tariff(p) and a30["no_price"]:
            src_note += (_("Requests without a price, not in the money: {n}.").format(n=num(a30["no_price"])) + " "
                         + _("To count them, set their price in providers.prices.") + " ")
    stale_note = ""
    if stale:
        stale_note = (
            f'<div class="cfempty" style="margin:10px 0">'
            + esc(_("A billing export exists but ends on {d} ({n} days ago) and is not used in the numbers. A fresh export replaces the estimate with real $.").format(d=through, n=age))
            + '</div>')

    extra = ""
    cache_note = ""
    by_type = ((cost or {}).get("by_type") or {}) if real else {}
    if by_type:
        items = sorted(by_type.items(), key=lambda kv: kv[1], reverse=True)
        bmax = max(v for _k, v in items) or 1
        rows_html = "".join(simple_bar(_(TOKEN_TYPE_LABELS.get(name, name)), usd, bmax,
                                       TOKEN_TYPE_COLORS.get(name, "var(--ink3)"), value_txt=fmt_usd(usd))
                            for name, usd in items)
        extra += f'<div class="cxpt" style="margin-top:14px">{esc(_("What the bill is made of · 30d"))}</div>' + rows_html
        cw = sum(v for k, v in by_type.items() if "cache_write" in k)
        if usd30 > 0 and cw > 0:
            cache_note = " " + _("Main driver of the bill — context cache writes ({c}, {p}% of real $): a token estimate does not see them.").format(
                c=fmt_usd(cw), p=f"{cw / usd30 * 100:.0f}")
    buckets = ({b.get("date"): float(b.get("usd") or 0) for b in (cost or {}).get("buckets") or []} if real else {})
    if buckets:
        days = [today() - timedelta(days=i) for i in range(29, -1, -1)]
        vals = [buckets.get(d.isoformat(), 0.0) for d in days]
        vmax = max(vals) or 1
        spk = ""
        for d, v in zip(days, vals):
            h = 4 if v == 0 else int(6 + v / vmax * 54)
            cls = "spk z" if v == 0 else ("spk pk" if v == vmax else "spk")
            spk += f'<div class="{cls}" style="height:{h}px" title="{d.isoformat()}: {fmt_usd(v)}"></div>'
        extra += (f'<div class="cxpt" style="margin-top:14px">{esc(_("Real $ by day · 30d"))}</div>'
                  f'<div class="spark">{spk}</div>'
                  f'<div class="sparx"><span>{date_fmt(days[0])}</span><span>{date_fmt(days[-1])}</span></div>')

    if a30["calls"] or answers30["calls"]:
        forced = forced30["sess"]
        delib = answers30["sess"] - forced
        note = _("Fallback rank {r}.").format(r=esc(p.get("rank", "?"))) + " " + _("Over 30d: forced sessions — {f}").format(f=f"<b>{forced}</b>")
        if delib:
            note += ", " + _("deliberate, outside the interactive sources — {d} ({t} input)").format(
                d=f"<b>{delib}</b>", t=fmt_tok(answers30["in_tok"] - forced30["in_tok"]))
        if side:
            note += ", " + _("helper requests (pictures, titles, review) — {n}").format(n=f"<b>{side}</b>")
        note += ". " + esc(_("Tokens and money of a long chat count on the day it first used this model.")) + " "
    else:
        note = _("Fallback rank {r}.").format(r=esc(p.get("rank", "?"))) + " " + _("Not triggered yet, no tokens.") + " "

    html = (
        f'<div class="card paid full"><div class="uhead"><h3>{esc(_("Reserve model") if from_config else _("Paid fallback"))} · {esc(label)}</h3>{pill}</div>'
        f'<div class="bigusd">{"—" if kind == "noprice" and not real else ("" if real else "≈ ") + fmt_usd(usd30)}<span>{esc(sub)}</span></div>'
        + stale_note
        + metrics([(_("Input · 7d"), fmt_tok(a7["in_tok"])), (_("Output · 7d"), fmt_tok(a7["out_tok"])),
                   (_("Input · 30d"), fmt_tok(a30["in_tok"])), (_("Requests · 30d"), str(a30["calls"]))])
        + extra
        + f'<div class="algo" style="margin-top:12px">{note}{esc(src_note)}{esc(cache_note)}</div></div>'
    )
    return html, usd30


def scale_top(peak: int) -> float:
    """The round number the day chart is scaled to: the smallest 1 / 2 / 2.5 / 5 × 10ⁿ that holds the peak."""
    step = 10 ** (len(str(peak)) - 1)
    return next(m * step for m in (1, 2, 2.5, 5, 10) if m * step >= peak)


def scale_label(n: float) -> str:
    """fmt_tok rounds (1.25M → 1.2M); a scale has to print the number its line stands for."""
    for size, unit in ((1_000_000, "M"), (1_000, "K")):
        if n >= size:
            return f"{n / size:g}{unit}"
    return f"{n:g}"


def intro() -> str:
    """The sentence under the title of the tab, ready HTML: what the owner pays for here."""
    prim = primary()
    p = esc(prim["label"])
    if prim["billing"] == "subscription":
        if any(reserves()):
            return _("The {p} subscription is fixed; anything above it is paid fallback, and it should stay near zero.").format(p=p)
        return _("The {p} subscription is fixed; there is no reserve model that could cost more.").format(p=p)
    return {"usage": _("The main model ({p}) is paid by usage: every request costs money, and the estimate is below."),
            "free": _("The main model ({p}) costs nothing per token; what other models cost is below."),
            "local": _("The main model runs on your own server, so nobody bills its tokens; what other models cost is below."),
            }.get(prim["billing"], _("How the main model is paid for is not known yet: neither the settings nor the records of Hermes say it.")).format(p=p)


def prices_from() -> str:
    prim = primary()
    own = any(has_tariff(p) for p in reserves()[0]) or prim.get("ref_in_per_m") or prim.get("ref_out_per_m")
    return _("tariffs from") + " <b>dashboard.json</b>" if own else _("prices from") + " <b>Hermes</b>"


def _economics_by_usage(main: tuple, reserve: tuple, other: tuple, blank: int, cache: int, plans_usd: float,
                        beside: str) -> str:
    """The 30-day total where the main model is not a subscription. `main`: judge() of it; the other two: ($, words)."""
    kind, usd = main
    total = (usd or 0) + reserve[0] + other[0] + plans_usd
    known = total > 0 or not blank
    lines = [{"paid": _("The main model is paid by usage."), "subscription": _("The main model is covered by a subscription."),
              "free": _("The main model costs nothing per token."),
              "local": _("The main model runs on your own server: nobody bills its tokens, and what the server itself costs is not counted."),
              "noprice": _("Hermes does not know what the main model costs."),
              "silent": _("The main model has not answered in these 30 days."),
              "nobody": _("It is not known which model is the main one.")}[kind]]
    if blank:
        lines.append(_("Requests without a price, not in the money: {n}.").format(n=num(blank)))
    if beside:
        lines.append(beside.strip())
    lines.append(_("The money is an estimate by the prices Hermes knows and the tariffs in the settings; the invoice of the provider may differ."))
    lines.append(_("Another {c} tokens came from cache.").format(c=fmt_tok(cache)))
    words = {"paid": f"≈{fmt_usd(usd or 0)}", "local": _("own server"), "noprice": _("price unknown"), "subscription": _("in the subscription"),
             "silent": "—", "nobody": "—"}
    return (f'<div class="card paid"><div class="uhead"><h3>{esc(_("Economics · 30 days"))}</h3>'
            f'<span class="pill p-part">{esc(_("incomplete") if blank else _("estimate"))}</span></div>'
            f'<div class="bigusd">{"≈ " + fmt_usd(total) if known else "—"}<span>'
            + esc(_("spent on models over 30 days") if known else _("price unknown")) + '</span></div>'
            + metrics([(_("Main model"), words.get(kind, "$0")),
                       (_("Reserve models"), reserve[1]), (_("Other models"), other[1]), (_("Without a price"), num(blank))]
                      + ([(_("Subscriptions"), f"${plans_usd:.0f}/" + _("mo"))] if plans_usd else []))
            + f'<div class="algo" style="margin-top:14px">{esc(" ".join(lines))}</div></div>')


def _who_answered(main: int, reserve: int, other: int, has_reserve: bool) -> str:
    """Routing health where "free against paid" says nothing: the main model itself is billed, or is free."""
    total = main + reserve + other
    share = main / total * 100 if total else 0
    parts = [(_("Main model"), main, "var(--ok)")] + ([(_("Reserve models"), reserve, "var(--part)")] if has_reserve else []) \
        + ([(_("Other models"), other, "var(--avail)")] if other else [])
    note = (_("The reserve takes over when the main model does not answer.") if has_reserve else
            _("No reserve model is set: while the main model does not answer, the agent is silent. The setting is fallback_providers in config.yaml."))
    if other:
        note += " " + _("Other models were chosen by hand, do background tasks or were the main one before.")
    big = f"{share:.0f}%" if total else "—"
    return (f'<div class="card"><div class="uhead"><h3>{esc(_("Who answered · 30 days"))}</h3>'
            f'<span class="pill p-avail">{esc(_("requests: {n}").format(n=num(total)))}</span></div>'
            f'<div class="bignum">{big}<span>{esc(_("of the requests went to the main model"))}</span></div>'
            '<div class="split">' + "".join(f'<span style="width:{n / total * 100:.0f}%;background:{c}"></span>' for _l, n, c in parts if n)
            + '</div><div class="spleg">'
            + "".join(f'<i><span class="dot" style="background:{c}"></span>{esc(label)} — {num(n)}</i>' for label, n, c in parts)
            + f'</div><div class="algo" style="margin-top:14px">{esc(note)}</div></div>')


def without_price() -> list[dict] | None:
    """[{"id", "name", "calls"}]: the providers of 30 days whose requests are not in the money, as providers.prices names
    them. None: state.db could not be read, so nobody knows."""
    db = connect_ro()
    if db is None:
        return None
    cfg, prim, found = current(), primary(), {}
    told = {e["id"] for e in reserves()[0] if has_tariff(e)}
    if prim["billing"] in ("subscription", "free", "local") or has_tariff({"in_per_m": prim["ref_in_per_m"], "out_per_m": prim["ref_out_per_m"]}):
        told.add(prim["id"])
    with contextlib.closing(db):
        try:
            rows = usage_rows(db, "1", ("billing_provider", "model", "included", "endpoint"))
        except sqlite3.Error:
            return None
        for r in rows:
            pid, url = r["billing_provider"], r["url"]
            if (not r["no_price"] or not pid or pid in told or is_free_row(pid, r["model"], url=url)
                    or has_tariff(price_of(pid, url, model=r["model"]) or {})):
                continue
            ident = _host(url) if pid == "custom" else pid
            row = found.setdefault(ident, {"id": ident, "name": provider_name(pid, url), "calls": 0})
            row["calls"] += r["no_price"]
    return sorted(found.values(), key=lambda r: -r["calls"])


def _others_card(rows: list[dict]) -> tuple[str, float, int]:
    """Models that are neither the main one nor in the reserve chain of config.yaml. Returns (html, usd, requests without a price)."""
    if not rows:
        return "", 0.0, 0
    verdicts = [judge(r, price_of(r["billing_provider"], r["url"], model=r["model"])) for r in rows]
    usd = sum(u or 0 for _k, u in verdicts)
    blank = sum(r["no_price"] for r in rows if not has_tariff(price_of(r["billing_provider"], r["url"], model=r["model"]) or {}))
    if all(kind == "subscription" for kind, _u in verdicts):
        big, sub = "$0", _("in the subscription")
    else:
        known = usd > 0 or not blank
        big, sub = ("≈ " + fmt_usd(usd), _("30 days")) if known else ("—", _("price unknown"))
    names = ", ".join(dict.fromkeys(f'{provider_name(r["billing_provider"], r["url"])} {r["model"].rpartition("/")[2]}'.strip()
                                    for r in sorted(rows, key=lambda r: -r["calls"])[:4])) + (" …" if len(rows) > 4 else "")
    note = names + ". " + _("They are not the main model and not in the reserve chain: chosen by hand, set for a background task or used before the main model was changed.")
    if blank:
        note += " " + _("Requests without a price, not in the money: {n}.").format(n=num(blank))
    return (f'<div class="card"><div class="uhead"><h3>{esc(_("Other models"))}</h3>'
            f'<span class="pill p-avail">{esc(_("by the prices Hermes knows"))}</span></div>'
            f'<div class="bigusd">{big}<span>{esc(sub)}</span></div>'
            + metrics([(_("Input · 30d"), fmt_tok(sum(r["in_tok"] for r in rows))), (_("Requests · 30d"), num(sum(r["calls"] for r in rows)))])
            + f'<div class="algo" style="margin-top:12px">{esc(note)}</div></div>'), usd, blank


def build() -> tuple[str, str]:
    cfg = current()
    db = connect_ro()
    if db is None:
        return "", ""
    prim = primary(cfg)
    pid = prim["id"]
    stated = reserves_stated(cfg)
    paid_entries, free_entries = reserves(cfg)
    with db:
        # active(): a session with no model call is not usage — README's first
        # honesty rule — and would otherwise inflate the session count here.
        prim_cond = primary_cond(cfg) + " AND " + active()
        cx7 = {**agg_where(db, 7, prim_cond), **session_counts(db, 7, prim_cond)}
        cx30 = {**agg_where(db, 30, prim_cond), **session_counts(db, 30, prim_cond)}
        cx_src = source_breakdown(db, 30, prim_cond)
        paid_data, plan_calls = [], 0
        for p in paid_entries:
            if not p.get("id"):
                continue
            c = provider_cond(p)
            # a provider may serve a plan as well: its price is a month, and those calls are no money of this card
            whole = stated and not has_plan(p)
            billed = c if whole else f"{c} AND NOT included"
            a30 = agg_where(db, 30, billed)
            plan_calls += 0 if whole else agg_where(db, 30, f"{c} AND included")["calls"]
            paid_data.append((p, agg_where(db, 7, billed), a30,
                              a30["calls"] - agg_where(db, 30, billed, helpers=False)["calls"],
                              agg_where(db, 30, c, helpers=False, since="last_seen"),
                              agg_where(db, 30, forced_fallback_of(c, cfg), helpers=False, since="last_seen")))
        free30 = agg_where(db, 30, free_cond(cfg))
        others = usage_rows(db, unlisted(cfg), ("model", "billing_provider", "included", "endpoint"))
        main_parts = usage_rows(db, primary_cond(cfg), ("included",))
        seen = [] if stated else usage_rows(db, "1", ("billing_provider", "included", "endpoint"))
        calls = tool_calls(db, 30)
        oauth = [(g.get("label", "?"), tool_count(calls, g.get("like", "%"), g.get("not_like")))
                 for g in cfg.get("usage.oauth_groups", [])]
        vision = tool_count(calls, "vision_analyze")
        tts = tool_count(calls, "speak")
        web = tool_count(calls, "web_search") + tool_count(calls, "web_extract")
        img = tool_count(calls, "image_generate")
        day_rows = db.execute(
            "SELECT " + local_day() + " d, count(*) c FROM sessions "
            "WHERE " + active() + " AND started_at >= strftime('%s','now','-30 days') GROUP BY d").fetchall()
        day_tok_rows = db.execute(
            "SELECT " + local_day() + " d, coalesce(sum(input_tokens),0) i,"
            " coalesce(sum(output_tokens),0) o, coalesce(sum(reasoning_tokens),0) r,"
            " coalesce(sum(cache_read_tokens),0) c FROM " + usage_from() + " "
            "WHERE " + active() + " AND started_at >= strftime('%s','now','-30 days') GROUP BY d").fetchall()
    db.close()
    stt, stt_since = log_count(str(cfg.get("usage.stt_log_regex", "Transcribed")))
    model_main = primary_model()
    prim_label = prim["label"]
    prim_name = model_main if prim_label == _("Main model") else f"{prim_label} {model_main}"     # nobody could tell whose it is
    sub_usd, weekly_budget = prim["subscription_usd_month"], int(prim["weekly_input_budget"])

    # ── primary card ─────────────────────────────────────────────────
    cache_hit = (cx30["cache"] / (cx30["cache"] + cx30["in_tok"]) * 100) if (cx30["cache"] + cx30["in_tok"]) else 0
    reason_share = (cx30["reason"] / cx30["out_tok"] * 100) if cx30["out_tok"] else 0
    # reasoning is a part of the output (Hermes: output_tokens_details.reasoning_tokens), never added to it
    total_proc30 = cx30["in_tok"] + cx30["out_tok"] + cx30["cache"]
    avg_tok = ((cx30["in_tok"] + cx30["out_tok"]) / cx30["sess"]) if cx30["sess"] else 0
    avg_calls = (cx30["calls"] / cx30["sess"]) if cx30["sess"] else 0
    smax = max((c for _l, c in cx_src), default=1)
    pal = ["var(--brand)", "var(--avail)", "var(--ok)", "var(--part)", "var(--no)", "var(--brand-d)"]
    src_bars = "".join(simple_bar(l, c, smax, pal[i % len(pal)]) for i, (l, c) in enumerate(cx_src))
    billing = prim["billing"]
    is_sub = billing == "subscription"
    entry = main_entry(prim)
    main_kind, main_usd = ((billing, None) if not entry else ("silent" if pid else "nobody", None) if not cx30["n"] else
                           settle([cx30] if prim["billing_stated"] else main_parts, entry))
    bill = fresh_bill(entry) if entry else None
    if bill:
        main_kind, main_usd = "paid", float(bill["usd_30d"])
    no_answers, blank = not cx30["n"], cx30["no_price"] if entry and not has_tariff(entry) and not bill else 0
    pill = ((_("subscription · ${u}/mo · tokens on top $0").format(u=f"{sub_usd:.0f}") if sub_usd else _("subscription · tokens on top $0")) if is_sub
            else _("$0 per token") if billing == "free" else _("own server · nobody bills per token") if billing == "local"
            else _("no answers yet") if no_answers else _("price unknown") if main_kind == "noprice" else _("usage billing"))
    pill_cls = "p-avail" if entry else "p-ok"
    main_money = main_note = ""
    if entry and not no_answers:
        src = (_("real $ over 30 days") if bill else _("Hermes core estimate") if not has_tariff(entry) else _("estimate by the tariff in the settings")
               if tariff_only(cx30) else _("core estimate + tariff"))
        main_money = (f'<div class="bigusd">—<span>{esc(_("Hermes has no price for this model"))}</span></div>' if main_kind == "noprice" else
                      f'<div class="bigusd">{"" if bill else "≈ "}{fmt_usd(main_usd or 0)}<span>{esc(src)} · {esc(_("30 days"))}</span></div>')
        if blank:
            main_note += " " + _("Requests without a price, not in the money: {n}.").format(n=num(blank)) + " " + _(
                "To count them, put the tariff into providers.primary.ref_in_per_m and ref_out_per_m.")
        if not prim["billing_stated"]:
            main_note += " " + _("If you pay a fixed subscription for it or use a free key, set providers.primary.billing: Hermes does not record that.")
    if not pid:
        main_note += " " + _("config.yaml does not say which provider answers; set providers.primary.id. Until then every model is under “Other models”.")
    if is_sub and not sub_usd:
        main_note += " " + _("The price of the subscription is not set (providers.primary.subscription_usd_month), so it is not in the total.")
    c_primary = (
        f'<div class="card full"><div class="uhead"><h3>{esc(_("Primary model"))} · {esc(prim_name)}</h3>'
        f'<span class="pill {pill_cls}">{esc(pill)}</span></div>'
        + main_money
        + (ubar(_("Input · 7 days"), cx7["in_tok"], weekly_budget, _("of the weekly reference budget")) if weekly_budget else "")
        + metrics([(_("Input · 7d"), fmt_tok(cx7["in_tok"])), (_("Output · 7d"), fmt_tok(cx7["out_tok"])),
                   (_("Reasoning · 7d"), fmt_tok(cx7["reason"])), (_("From cache · 7d"), fmt_tok(cx7["cache"])),
                   (_("Requests · 7d"), num(cx7["calls"])), (_("Tool calls · 7d"), num(cx7["tools"])),
                   (_("Messages · 7d"), num(cx7["msgs"])), (_("Sessions · 7d"), str(cx7["sess"]))])
        + '<div class="cxsplit">'
        + f'<div class="cxpanel"><div class="cxpt">{esc(_("Efficiency · 30 days"))}</div>'
        + eff_bar(_("Context cache"), cache_hit, _("{t} read from cache — context is not recomputed").format(t=fmt_tok(cx30["cache"])), "var(--ok)")
        + eff_bar(_("Reasoning to output"), reason_share, _("{t} reasoning tokens before answers").format(t=fmt_tok(cx30["reason"])), "var(--avail)")
        + '<div class="umrow" style="grid-template-columns:repeat(3,1fr);margin-top:13px">'
        + f'<div class="um"><div class="uml">{esc(_("Processed · 30d"))}</div><div class="umv">{fmt_tok(total_proc30)}</div></div>'
        + f'<div class="um"><div class="uml">{esc(_("Avg tokens/session"))}</div><div class="umv">{fmt_tok(avg_tok)}</div></div>'
        + f'<div class="um"><div class="uml">{esc(_("Avg requests/session"))}</div><div class="umv">{avg_calls:.0f}</div></div>'
        + '</div></div>'
        + f'<div class="cxpanel"><div class="cxpt">{esc(_("Session sources · 30 days"))}</div>' + src_bars
        + f'<div class="algo" style="margin-top:12px;border-top:0;padding-top:0">{esc(_("Where the work comes from: chats, autonomous cron, CLI and subagents."))}</div></div>'
        + '</div>'
        + f'<div class="algo" style="margin-top:16px">'
        + esc(_("Over 30 days: {i} input · {o} output · {r} reasoning · {c} requests · {t} tool calls. Processed ≈{p} tokens ({h}% from cache).").format(
            i=fmt_tok(cx30["in_tok"]), o=fmt_tok(cx30["out_tok"]), r=fmt_tok(cx30["reason"]), c=num(cx30["calls"]),
            t=num(cx30["tools"]), p=fmt_tok(total_proc30), h=f"{cache_hit:.0f}"))
        + (" " + esc(_("No per-token charge — the whole volume is inside the fixed subscription (${u}/mo); the bar is a reference, not a hard limit.").format(u=f"{sub_usd:.0f}")) if is_sub and sub_usd else "")
        + esc(main_note)
        + '</div></div>'
    )

    # ── paid providers ───────────────────────────────────────────────
    paid_html = ""
    real_paid30 = 0.0
    paid_calls30 = 0
    blank_reserve = 0
    for p, a7, a30, side, answers30, forced30 in paid_data:
        h, usd = paid_card(p, a7, a30, side, answers30, forced30)
        paid_html += h
        real_paid30 += usd
        paid_calls30 += a30["calls"]
        blank_reserve += 0 if has_tariff(p) or fresh_bill(p) else a30["no_price"]
    # with the reserves listed in dashboard.json a provider missing there is not money: nobody has said what it is
    other_calls = sum(r["calls"] for r in others)
    if stated:
        others = [r for r in others if price_of(r["billing_provider"], r["url"], cfg)]
    c_other, other_usd, other_blank = _others_card(others)
    blank += blank_reserve + other_blank

    def tile(usd: float, unpriced: int) -> str:
        """A group with nothing but unpriced requests: "≈$0.00" would be read as "it cost nothing"."""
        return _("price unknown") if unpriced and not usd else f"≈{fmt_usd(usd)}"
    plans_usd, plans_blank = plans(prim, seen)
    beside = ""
    if plans_usd:
        beside += " " + _("Other subscriptions: ${u} a month.").format(u=f"{plans_usd:.0f}")
    if plans_blank:
        beside += " " + _("Subscriptions without a price, not in the total: {names}. The setting is providers.prices.").format(names=", ".join(plans_blank))
    if not cfg.number("providers.cny_per_usd") and any(p.get("currency") == "CNY" for p in cfg.get("providers.prices")):
        beside += " " + _("Prices in yuan are not counted until providers.cny_per_usd is set.")

    # ── free tiers ───────────────────────────────────────────────────
    c_free = ""
    if free_entries:
        labels = ", ".join(str(f.get("label") or f.get("id")) for f in free_entries)
        why = (_("Free keys are never counted as money and never as an incident.") if stated else
               _("They take over without adding to the bill: a free model, your own server or a subscription."))
        c_free = (
            f'<div class="card"><div class="uhead"><h3>{esc(_("Free tiers") if stated else _("Reserve models without a bill"))}</h3>'
            f'<span class="pill p-ok">{esc(_("$0 per token"))}</span></div>'
            + metrics([(_("Input · 30d"), fmt_tok(free30["in_tok"])), (_("Requests · 30d"), str(free30["calls"])),
                       (_("Sessions · 30d"), str(free30["sess"]))])
            + f'<div class="algo" style="margin-top:12px">{esc(labels)}. {esc(why)}</div></div>'
        )

    # ── OAuth connectors ─────────────────────────────────────────────
    c_oauth = ""
    # the groups that come with the dashboard are Google's; where nobody calls them they are not a zero but a stranger
    if any(v for _l, v in oauth) or cfg.get("usage.oauth_groups") != DEFAULTS["usage"]["oauth_groups"] and oauth:
        gmax = max([v for _l, v in oauth] + [1])
        bars = "".join(simple_bar(l, v, gmax, pal[i % len(pal)]) for i, (l, v) in enumerate(oauth))
        c_oauth = (
            f'<div class="card"><div class="uhead"><h3>{esc(_("OAuth connectors"))}</h3>'
            f'<span class="pill p-ok">{esc(_("free quotas"))}</span></div>' + bars
            + f'<div class="algo" style="margin-top:12px">{esc(_("Calls over 30 days (messages.tool_name). OAuth to your own account — no per-call charge, within the free quotas; not the paid model API above."))}</div></div>'
        )

    # ── auxiliary providers ──────────────────────────────────────────
    amax = max(vision, stt, web, tts, img, 1)
    vis_set = yaml_get("auxiliary.vision.provider")
    vis_prov = vis_set or _("provider per config")
    vis_bill = ((_("inside the primary subscription (images go native)") if is_sub else _("together with the main model")) if vis_set and recorded_id(vis_set) == pid
                else _("by whichever provider Hermes picks") if vis_set in ("", "auto")
                else _("by provider {p}").format(p=vis_prov))
    c_aux = (
        f'<div class="card"><div class="uhead"><h3>{esc(_("Auxiliary · recognition"))}</h3>'
        f'<span class="pill p-avail">{esc(_("not for decisions"))}</span></div>'
        + simple_bar(_("Vision / OCR") + f" · {vis_prov}", vision, amax, "var(--avail)")
        + simple_bar((_("STT · speech · log {s}").format(s=stt_since)).rstrip(), stt, amax, "var(--brand)")
        + simple_bar(_("Web · search + extract"), web, amax, "var(--ok)")
        + simple_bar(_("TTS · voice"), tts, amax, "var(--part)")
        + simple_bar(_("Images"), img, amax, "var(--no)")
        + f'<div class="algo" style="margin-top:12px">'
        + esc(_("Calls over 30 days from state.db; STT — from agent.log (the log rotation window, {s}, not 30 days). Vision/OCR is billed {b} (auxiliary.vision); STT and the rest are auxiliary recognition providers (stt.provider, tts.provider in config.yaml), not the model that decides.").format(
            s=stt_since or _("start unknown"), b=vis_bill))
        + '</div></div>'
    )

    usage = sec(_("API usage — tokens and cost"), _("state.db · 7 and 30 days · real data"),
                '<div class="grid us2">' + c_primary + quota_card() + balance_card() + paid_html + c_free + c_other + c_oauth + c_aux + '</div>')

    # ════════════════ analytics ════════════════
    codex_would = (cx30["in_tok"] / 1e6 * float(prim.get("ref_in_per_m", 0))
                   + cx30["out_tok"] / 1e6 * float(prim.get("ref_out_per_m", 0)))
    real_total30 = (sub_usd if is_sub else 0) + real_paid30 + other_usd + plans_usd
    free_calls = cx30["calls"] + free30["calls"] + plan_calls
    total_calls = free_calls + paid_calls30
    paid_share = (paid_calls30 / total_calls * 100) if total_calls else 0
    covered = f"≈{fmt_usd(codex_would)}" if codex_would else "—"
    if sub_usd and codex_would and (real_paid30 or not blank_reserve):
        total_words = _("Total over 30 days ≈{t}: fixed subscription ${u}/mo (main traffic — {i} input, at a comparable market tariff ≈{w}) plus paid fallback ≈{p}, only when the primary was down. Another {c} tokens came from cache.").format(
            t=fmt_usd(real_total30 - other_usd - plans_usd), u=f"{sub_usd:.0f}", i=fmt_tok(cx30["in_tok"]), w=fmt_usd(codex_would),
            p=fmt_usd(real_paid30), c=fmt_tok(cx30["cache"]))
    else:
        total_words = _("The subscription covered {i} of input over 30 days, and another {c} tokens came from cache.").format(
            i=fmt_tok(cx30["in_tok"]), c=fmt_tok(cx30["cache"]))
        if not sub_usd:
            total_words += " " + _("Its price is not set (providers.primary.subscription_usd_month) and is not in the total.")
    if other_usd:
        total_words += " " + _("On top of it: reserve models ≈{p}, other models ≈{o}.").format(p=fmt_usd(real_paid30), o=fmt_usd(other_usd))
    if blank:
        total_words += " " + _("Requests without a price, not in the money: {n}.").format(n=num(blank))
    total_words += beside
    total_sub = (_("price unknown") if blank and not real_total30 else _("spent · subscriptions and paid models") if plans_usd or other_usd else
                 _("spent · subscription ${u} + paid fallback").format(u=f"{sub_usd:.0f}") if sub_usd else _("on top of the subscription"))
    c_econ = _economics_by_usage((main_kind, main_usd), (real_paid30, tile(real_paid30, blank_reserve)) if any(reserves(cfg)) else (0, _("not configured")),
                                    (other_usd, tile(other_usd, other_blank)), blank, cx30["cache"], plans_usd, beside) if not is_sub else (
        f'<div class="card paid"><div class="uhead"><h3>{esc(_("Economics · 30 days"))}</h3>'
        f'<span class="pill p-part">{esc(_("incomplete") if blank else _("real money"))}</span></div>'
        f'<div class="bigusd">{"—" if blank and not real_total30 else "≈ " + fmt_usd(real_total30)}<span>{esc(total_sub)}</span></div>'
        + metrics([(_("Subscription"), f"${sub_usd:.0f}/" + _("mo") if sub_usd else _("price not set")), (_("Paid fallback"), tile(real_paid30, blank_reserve)),
                   (_("Covered by subscription"), covered), (_("Paid share"), f"{paid_share:.0f}%")]
                  + ([(_("Other models"), tile(other_usd, other_blank))] if other_usd or other_blank else [])
                  + ([(_("Other subscriptions"), f"${plans_usd:.0f}/" + _("mo"))] if plans_usd else []))
        + f'<div class="algo" style="margin-top:14px">'
        + esc(total_words)
        + '</div></div>'
    )
    free_pct = (free_calls / total_calls * 100) if total_calls else 0
    fw = max(3.0, min(97.0, free_pct))
    elsewhere = " " + _("Another {n} went to other models, see “Spend by model”.").format(n=num(other_calls)) if other_calls else ""
    c_routing = _who_answered(cx30["calls"], paid_calls30 + free30["calls"] + plan_calls, other_calls, any(reserves(cfg))) if not is_sub else (
        f'<div class="card"><div class="uhead"><h3>{esc(_("Routing health · 30 days"))}</h3>'
        f'<span class="pill p-ok">{free_pct:.0f}% {esc(_("free"))}</span></div>'
        f'<div class="bignum">{free_pct:.0f}%<span>{esc(_("requests without per-token payment — subscription + free tiers"))}</span></div>'
        f'<div class="split"><span class="free" style="width:{fw:.0f}%"></span><span class="paid" style="width:{100 - fw:.0f}%"></span></div>'
        '<div class="spleg">'
        f'<i><span class="dot" style="background:var(--ok)"></span>{esc(_("Subscription + free"))} — {free_calls}</i>'
        f'<i><span class="dot" style="background:var(--part)"></span>{esc(_("Paid fallback"))} — {paid_calls30}</i></div>'
        f'<div class="algo" style="margin-top:14px">{esc(_("Of {t} requests over 30 days, the subscription and free tiers covered {f}; paid fallbacks — only {p}. The higher the green share, the cheaper the agent runs.").format(t=total_calls, f=free_calls, p=paid_calls30) + elsewhere)}</div></div>'
    )

    dmap = {r["d"]: r["c"] for r in day_rows}
    days_list = [today() - timedelta(days=i) for i in range(29, -1, -1)]
    counts = [dmap.get(d.isoformat(), 0) for d in days_list]
    dmax = max(counts) or 1
    act = [c for c in counts if c > 0]
    total_sess = sum(counts)
    peak = max(counts) if counts else 0
    spk = "".join(
        f'<div class="{"spk z" if c == 0 else ("spk pk" if c == peak else "spk")}" style="height:{4 if c == 0 else int(6 + c / dmax * 54)}px" title="{d.isoformat()}: {c}"></div>'
        for d, c in zip(days_list, counts))
    c_activity = (
        f'<div class="card"><div class="uhead"><h3>{esc(_("Activity · 30 days"))}</h3>'
        f'<span class="pill p-avail">{esc(_("sessions per day"))}</span></div>'
        f'<div class="spark">{spk}</div>'
        f'<div class="sparx"><span>{date_fmt(days_list[0])}</span><span>{date_fmt(days_list[-1])}</span></div>'
        + metrics([(_("Peak · day"), str(peak)), (_("Avg per day"), f"{(total_sess / len(act)) if act else 0:.0f}"),
                   (_("Active days"), str(len(act))), (_("Sessions · 30d"), str(total_sess))])
        + f'<div class="algo" style="margin-top:14px">{esc(_("How often per day the agent woke up for a task (sessions with at least one model call; watching groups without answering is not counted). Spikes — busy chat days and cron analytics; the flat floor — background reminders."))}</div></div>'
    )

    folded: dict[str, int] = {}
    for name, n in calls.items():
        k = pretty_tool(name)
        folded[k] = folded.get(k, 0) + n
    top = sorted(folded.items(), key=lambda kv: kv[1], reverse=True)[:7]
    tmax = max((v for _k, v in top), default=1)
    palette = ["var(--brand)", "var(--avail)", "var(--ok)", "var(--part)", "var(--no)", "var(--brand-d)", "var(--ink3)"]
    c_tools = (
        f'<div class="card"><div class="uhead"><h3>{esc(_("Top tools · 30 days"))}</h3>'
        f'<span class="pill p-avail">{esc(_("what the agent does"))}</span></div>'
        + "".join(simple_bar(l, v, tmax, palette[i % len(palette)]) for i, (l, v) in enumerate(top))
        + f'<div class="algo" style="margin-top:12px">{esc(_("Tool calls from messages, collapsed by meaning (spreadsheets, messenger, memory, web…). Shows where the agent really spends actions."))}</div></div>'
    )

    # A column is the input plus the output, and the output is drawn as two parts of itself:
    # the reasoning and the answer after it. Cache is a number only: on the same scale it
    # would leave a few pixels for everything else.
    tmap = {r["d"]: (r["i"], r["o"] - min(r["r"], r["o"]), min(r["r"], r["o"]), r["c"]) for r in day_tok_rows}
    CH = 120
    per_day = [tmap.get(d.isoformat(), (0, 0, 0, 0)) for d in days_list]
    day_tot = [i + a + r for i, a, r, _c in per_day]
    tok30, cache30 = sum(day_tot), sum(c for _i, _a, _r, c in per_day)
    top = scale_top(max(day_tot)) if tok30 else 0
    cols = ""
    for d, (i, a, r, c), tot in zip(days_list, per_day, day_tot):
        tip = _("{d}: {t} without cache (input {i}, answer {a}, reasoning {r}) · cache {c}").format(
            d=d.isoformat(), t=fmt_tok(tot), i=fmt_tok(i), a=fmt_tok(a), r=fmt_tok(r), c=fmt_tok(c))
        segs = "".join(f'<i class="{cls}" style="height:{max(1, round(v / top * CH))}px"></i>'
                       for cls, v in (("sr", r), ("so", a), ("si", i)) if v)
        cols += f'<div class="{"stc" if tot else "stc z"}" title="{esc(tip)}">{segs}</div>'
    lines = "".join(f'<div class="gl" style="bottom:{h}px"><b>{scale_label(v)}</b></div>'
                    for h, v in ((CH, top), (CH // 2, top / 2)) if v)
    peak_d, peak_v = max(zip(days_list, day_tot), key=lambda kv: kv[1])
    cache_share30 = (cache30 / (tok30 + cache30) * 100) if tok30 + cache30 else 0
    c_daily = (
        f'<div class="card full"><div class="uhead"><h3>{esc(_("Tokens by day · 30 days"))}</h3>'
        f'<span class="pill p-avail">{esc(_("all providers · state.db"))}</span></div>'
        f'<div class="tokch">{lines}<div class="stack" style="height:{CH}px">{cols}</div></div>'
        f'<div class="sparx"><span>{date_fmt(days_list[0])}</span><span>{date_fmt(days_list[-1])}</span></div>'
        '<div class="spleg" style="margin-top:10px">'
        f'<i><span class="dot si"></span>{esc(_("Input"))}</i>'
        f'<i><span class="dot so"></span>{esc(_("Answer"))}</i>'
        f'<i><span class="dot sr"></span>{esc(_("Reasoning"))}</i></div>'
        + metrics([(_("Total with cache · 30d"), fmt_tok(tok30 + cache30)), (_("Peak") + " · " + date_fmt(peak_d), fmt_tok(peak_v)),
                   (_("Avg per day"), fmt_tok(tok30 / 30)), (_("Cache · 30d"), fmt_tok(cache30))])
        + f'<div class="algo" style="margin-top:14px">{esc(_("Daily token spend across all providers. A column is the input, the reasoning and the answer. Cache is not drawn: it is usually many times larger than the rest and would squeeze the columns into a thin strip. Over 30 days {c} tokens were read from cache, {p}% of everything processed. The peak and the average are counted without it.").format(c=fmt_tok(cache30), p=f"{cache_share30:.0f}"))}</div></div>'
    )

    analytics = sec(_("Analytics · how the agent works"), _("state.db · tokens, activity, chats · 30 days"),
                    '<div class="grid us2">' + c_econ + c_routing + c_daily + c_activity + c_tools + gen_chats.build() + '</div>',
                    sec_id="analytics")
    return usage, analytics
