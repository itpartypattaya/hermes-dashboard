"""Build the dashboard pages: collect data once, render every configured language.

    python -m hermes_dashboard.build [--config dashboard.json] [--out DIR] [--lang xx]

Order per run: collectors (quota / billing caches, fail-open) → host facts →
KPIs → generators → pages. Everything degrades: a missing DB gives "—", a
failed generator gives an empty section and a line on stderr — never a broken
page with HTTP 200.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile  # noqa: F401 — tests patch it here
import time
from pathlib import Path

from . import (gen_advice, gen_approvals, gen_attention, gen_banner, gen_connectors, gen_cron, gen_cron_history,
               gen_events, gen_helpers, gen_memory_map, gen_models, gen_security, gen_skill_use, gen_tool_failures,
               gen_turns, gen_usage, history, quota_history, render, sysinfo)
from .common import (active, atomic_write, deliberate_paid, esc, fallback, fmt_tok, home,
                     primary_model, read_text_safe, scalar, usage_from, yaml_get)
from .config import Config, child_environment, load_budgets_env, load_config, set_current
from .i18n import _, set_lang


# ── data that does not depend on the language ─────────────────────────

def collect_kpis(cfg: Config) -> dict:
    W7 = "started_at >= strftime('%s','now','-7 days')"
    calls, answers = usage_from(), usage_from(helpers=False)
    # an incident happens when the paid model answers, however old the chat is
    LATELY = W7.replace("started_at", "last_seen")
    q = {
        "SESS7": f"SELECT count(*) FROM sessions WHERE {active()} AND {W7}",
        "PASSIVE7": f"SELECT count(*) FROM sessions WHERE NOT ({active()}) AND {W7}",
        "CRON7": f"SELECT count(*) FROM sessions WHERE source='cron' AND {active()} AND {W7}",
        "FALLBACK7": f"SELECT count(DISTINCT id) FROM {answers} WHERE {fallback(cfg)} AND {LATELY}",
        "PAIDCLI7": f"SELECT count(DISTINCT id) FROM {answers} WHERE {deliberate_paid(cfg)} AND {LATELY}",
        "TOK7_IN": f"SELECT coalesce(sum(input_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_OUT": f"SELECT coalesce(sum(output_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_REASON": f"SELECT coalesce(sum(reasoning_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_CALLS": f"SELECT coalesce(sum(api_call_count),0) FROM {calls} WHERE {W7}",
        "TOK7_CRON": f"SELECT coalesce(sum(input_tokens),0) FROM {calls} WHERE source='cron' AND {W7}",
        "MSGS": "SELECT count(*) FROM messages",
        "SESS": f"SELECT count(*) FROM sessions WHERE {active()}",
        "MEMCALLS": "SELECT count(*) FROM messages WHERE tool_name='memory' AND timestamp >= strftime('%s','now','-30 days')",
    }
    out = {k: scalar(sql, default=None) for k, sql in q.items()}
    # facts in the memory store
    facts = None
    mem_db = home() / "memory_store.db"
    if mem_db.is_file():
        import sqlite3
        try:
            with sqlite3.connect(f"file:{mem_db}?mode=ro", uri=True) as db:
                facts = db.execute("SELECT count(*) FROM facts").fetchone()[0]
        except sqlite3.Error:
            facts = None
    out["FACTS"] = facts
    return out


def run_collectors(cfg: Config) -> None:
    """Refresh JSON caches (fail-open: an error leaves the previous cache)."""
    py = cfg.venv_python or sys.executable
    env = child_environment(cfg.home, {
        "HERMES_DASHBOARD_TZ_OFFSET_H": str(cfg.get("timezone.offset_hours", 0)),
        "HERMES_DASHBOARD_PROVIDER": str(cfg.get("providers.primary.id", "openai-codex")),
        "PYTHONPATH": str(Path(__file__).parent.parent)})
    jobs = []
    if cfg.get("providers.primary.quota_cache"):
        # By file path, not -m: the core re-runs this process under its own
        # interpreter with -I, which ignores PYTHONPATH, so a module name stops
        # resolving there (see codex_quota's docstring).
        jobs.append(("codex_quota", [py, str(Path(__file__).parent / "collectors" / "codex_quota.py"), "--write-cache"]))
    if any(p.get("cost_cache") for p in cfg.get("providers.paid", [])):
        jobs.append(("anthropic_cost", [sys.executable, "-m", "hermes_dashboard.collectors.anthropic_cost"]))
    for name, cmd in jobs:
        # A missing venv python or a hung network call must not cost the whole
        # build: the page renders from the previous cache and stderr says why.
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
            # a collector that got nothing exits 0 and leaves the old cache: its reason is
            # the only sign that the page is about to show old numbers
            if r.returncode != 0 or r.stderr.strip():
                print(f"[collector] {name}: rc={r.returncode} {r.stderr.strip()[-300:]}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[collector] {name}: not run ({e})", file=sys.stderr)


def _memory_dict(memch: int = 0, userch: int = 0, memlim: int = 0,
                 userlim: int = 0, ment: int = 0) -> dict:
    """The one place that says what memory_facts() returns.

    A second literal spelling the same keys (the fallback used when the probe
    fails) drifts the moment a key is added: the view indexes these directly,
    so a missing one turns a failed probe into a failed page.
    """
    return {"MEMCH": memch, "USERCH": userch, "MEMLIM": memlim, "USERLIM": userlim,
            "MEMENT": ment,
            # no declared limit → no percentage; a made-up denominator would be a lie
            "MEMPCT": memch * 100 // memlim if memlim else None,
            "USERPCT": userch * 100 // userlim if userlim else None}


MEMORY_UNKNOWN = _memory_dict()


def memory_facts(cfg: Config) -> dict:
    def chars(rel: str) -> int:
        return len(read_text_safe(home() / rel))

    def limit(key: str, dflt: int) -> int:
        try:
            return int(yaml_get(f"memory.{key}", "") or dflt)
        except ValueError:
            return dflt

    memch = chars(cfg.get("memory.memory_file", "memories/MEMORY.md"))
    userch = chars(cfg.get("memory.user_file", "memories/USER.md"))
    memlim = limit("memory_char_limit", cfg.number("memory.memory_char_limit_default", 2600, int))
    userlim = limit("user_char_limit", cfg.number("memory.user_char_limit_default", 1700, int))
    ment = read_text_safe(home() / cfg.get("memory.memory_file", "memories/MEMORY.md")).count("§")
    return _memory_dict(memch, userch, memlim, userlim, ment)


def cls_pct(p) -> str:
    if p is None:
        return ""
    return "no" if p >= 97 else ("warn" if p >= 85 else "ok")


def share_class(pct) -> str:
    """Colour of a "how full" tile. No reading = no colour: green would claim health."""
    if pct is None:
        return "na"
    return "no" if pct >= 95 else ("warn" if pct >= 85 else "ok")


def load_class(load: str, cores) -> str:
    """Five-minute load per core: 1.0 = every core busy, 2.0 = work queues up."""
    try:
        per_core = float(load.split()[1]) / int(cores)
    except (ValueError, IndexError, ZeroDivisionError):
        return "na"
    return "no" if per_core >= 2 else ("warn" if per_core >= 1 else "ok")


def pct_txt(p) -> str:
    return "—" if p is None else f"{p}%"


def limit_txt(cur: int, lim: int) -> str:
    return f"{cur} / {lim} " + _("chars") if lim else f"{cur} " + _("chars") + " · " + _("no limit declared")


def facts_caption(total, recall) -> str:
    """The store keeps what search has stopped finding; the memory map counts only the rest. One tile
    says both, or the two numbers on one page look like a mistake."""
    if not total:
        return "holographic · SQLite"
    if recall is None or recall > total:
        return _("all that is stored; search may not find a part of it")
    if recall == total:
        return _("the agent can recall all of them")
    return _("stored; the agent can recall {n}").format(n=recall)


def s(v, dash="—"):
    return dash if v is None else str(v)


# ── views ─────────────────────────────────────────────────────────────

def chain_card(cfg: Config, state: dict) -> str:
    """Routing policy: primary → paid fallbacks → free tiers, with the live active step."""
    prim = cfg.get("providers.primary", {})
    model_main = primary_model()

    def node(key, rank, name, desc, price, extra=""):
        cls, pip, note = "lnk", "pip off", ""
        if key == state.get("active"):
            cls, pip, note = "lnk act", "pip on", f' · <b>{_("answering now")}</b>'
        if key == "primary" and state.get("primary") == "rejected":
            pip = "pip bad"
            note = f' · <b>{_("credential rejected — sign in again")}</b>'
        if key == "primary" and state.get("primary") == "cooldown":
            pip = "pip bad"
            note = (f' · <b>{_("unavailable until {t}").format(t=esc(state.get("reset")))}</b>' if state.get("reset")
                    else f' · <b>{_("unavailable")}</b>')
        if extra:
            cls += " " + extra
        return (f'<div class="{cls}"><span class="{pip}"></span><div class="w"><div class="r">{esc(rank)}</div>'
                f'<div class="n">{esc(name)}</div><div class="d">{esc(desc)}{note}</div></div><div class="c">{esc(price)}</div></div>')

    sub = float(prim.get("subscription_usd_month", 0) or 0)
    nodes = node("primary", _("primary · decisions"), f'{prim.get("label", "")} {model_main}'.strip(),
                 _("analysis, memory, reasoning cron"), f"${sub:.0f}/" + _("mo") if sub else _("usage"))
    for i, p in enumerate(cfg.get("providers.paid", []), 1):
        nodes += node(p["id"], _("reserve {n} · paid").format(n=i), str(p.get("label", p["id"])),
                      _("usage-billed API"), f"${float(p.get('in_per_m', 0)):.2f}/1M", "pay")
    for f in cfg.get("providers.free", []):
        nodes += node("free", _("reserve · free"), str(f.get("label", f.get("id"))), _("free key · last resort"), "$0")
    chain = " → ".join([str(p.get("label", p["id"])) for p in cfg.get("providers.paid", [])]
                       + [str(f.get("label", f.get("id"))) for f in cfg.get("providers.free", [])])
    algo = _("<b>{p}</b> answers by default. When it is unavailable (429/529/503/connection) the request walks the chain: <b>{c}</b> — a stepwise degradation by cost and quality, the user is never left without an answer. Simple reminders run as <b>script-only cron</b> without an inference call.").format(
        p=esc(prim.get("label", "primary")), c=esc(chain) or "—")
    return (f'<div class="sec"><div class="sec-h"><h2>{_("Models and routing")}</h2><span class="ln"></span>'
            f'<span class="note">{_("primary — decisions · on failure — the fallback chain")}</span></div>'
            f'<div class="card full"><h3>{_("Routing and fallback policy")}</h3><div class="chainv">{nodes}</div>'
            f'<div class="algo">{algo}</div></div></div>')


def view_overview(cfg: Config, k: dict, deltas: dict, host: dict, lang: str) -> str:
    people = "".join(f'<span>{esc(p.get("label", ""))} · <b>{esc(p.get("handle", ""))}</b></span>'
                     for p in cfg.get("agent.people", []))
    fam = f'<div class="fam">{people}</div>' if people else ""
    fb = k.get("FALLBACK7")
    fbclass = "warn" if (fb or 0) > 0 else "ok"
    fb_sub = _("forced switches to a paid provider")
    if (k.get("PAIDCLI7") or 0) > 0:
        fb_sub = _("forced · plus {n} deliberate paid runs outside the interactive sources").format(n=k["PAIDCLI7"])
    dot = host["dot"]
    pulse = "pip on" if host["gwcls"] == "ok" else "pip"
    return (
        f'<section class="view on" id="v-over">'
        f'<div class="vh"><div class="kick">{esc(cfg.text(cfg.get("agent.tagline"), lang))}</div>'
        f'<h1>{_("System overview")}</h1><p>{esc(cfg.text(cfg.get("agent.description"), lang))}</p>{fam}'
        f'<div class="meta">{_("built")} <b>{esc(host["now"])}</b> · {esc(host["freq"])} · {_("sync")} <b>{esc(host["sync"])}</b> · {_("commit")} <b>{esc(host["commit"])}</b></div></div>'
        + host["attention"]
        + '<div class="kpis prime" id="tiles">'
        f'<div class="kpi {host["gwcls"]}"><div class="l"><span class="{pulse}" style="background:{dot}"></span>Gateway</div><div class="v">{esc(host["gwt"])}</div><div class="x">{_("uptime")} {esc(host["up"])}</div></div>'
        f'<div class="kpi"><div class="l">{_("Sessions · 7 days")}</div><div class="v">{s(k["SESS7"])}</div><div class="x">{_("with a model call")} · cron: {s(k["CRON7"])} · {_("no answer")}: {s(k["PASSIVE7"])} {deltas.get("sess7", "")}</div></div>'
        f'<div class="kpi {fbclass}"><div class="l">{_("Fallback · 7 days")}</div><div class="v">{s(fb)}</div><div class="x">{esc(fb_sub)} {deltas.get("fallback7", "")}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Input · 7 days")}</div><div class="v">{fmt_tok(k["TOK7_IN"] or 0)}</div><div class="x">cron: {fmt_tok(k["TOK7_CRON"] or 0)} {deltas.get("input7d", "")}</div></div>'
        '</div><div class="kpis sub">'
        f'<div class="kpi {load_class(host["load"], host["cores"])}"><div class="l">{_("Load 1/5/15")}</div><div class="v">{esc(host["load"])}</div><div class="x">{_("processor · cores: {n}").format(n=esc(host["cores"]))}</div></div>'
        f'<div class="kpi {share_class(host["diskp"])}"><div class="l">{_("Server disk")}</div><div class="v">{esc(host["disk"])}</div><div class="x">{_("used")} {pct_txt(None if host["diskp"] is None else round(host["diskp"]))}</div></div>'
        f'<div class="kpi {share_class(host["ramp"])}"><div class="l">{_("Server RAM")}</div><div class="v">{esc(host["ram"])}</div><div class="x">{_("used / total")}</div></div>'
        f'<div class="kpi"><div class="l">{_("Messages · total")}</div><div class="v">{s(k["MSGS"])}</div><div class="x">{s(k["SESS"])} {_("sessions with a model, all time")}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Output / reasoning · 7d")}</div><div class="v">{fmt_tok(k["TOK7_OUT"] or 0)} / {fmt_tok(k["TOK7_REASON"] or 0)}</div><div class="x">{_("model requests: {n}").format(n=s(k["TOK7_CALLS"]))}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Facts in memory")}</div><div class="v">{s(k["FACTS"])}</div><div class="x">{esc(facts_caption(k["FACTS"], host["recall"]))}</div></div>'
        f'<div class="kpi"><div class="l">{_("Custom skills")}</div><div class="v">{host["skilln"]}</div><div class="x">{_("skills of this agent")}</div></div>'
        '</div>'
        + chain_card(cfg, host["chain"])
        + host["events"] + host["security"]
        + f'<div class="printonly">{esc(cfg.get("agent.name"))} · {_("system dashboard")} · {_("Overview")} · {esc(host["now"])}</div>'
        '</section>'
    )


def view_cost(cfg: Config, usage: str, analytics: str, models: str = "", cards: str = "", advice: str = "") -> str:
    """`advice` opens the tab, `models` stands under the provider cards it adds up to, `cards` close it."""
    prim = cfg.get("providers.primary", {})
    return (
        '<section class="view" id="v-cost">'
        f'<div class="vh"><div class="kick">{_("Money and limits")}</div><h1>{_("Cost")}</h1>'
        f'<p>{_("The {p} subscription is fixed; anything above it is paid fallback, and it should stay near zero.").format(p=esc(prim.get("label", "primary")))}</p>'
        f'<div class="meta">{_("tariffs from")} <b>dashboard.json</b> · {_("live quota from")} <b>{esc(prim.get("quota_cache", "—"))}</b></div></div>'
        + (f'<div class="sec">{advice}</div>' if advice else "")
        + (usage or f'<div class="sec"><div class="card"><div style="color:var(--ink3);font-size:13px">{_("Usage data unavailable (state.db).")}</div></div></div>')
        + models + analytics + (f'<div class="sec">{cards}</div>' if cards else "")
        + f'<div class="printonly">{_("system dashboard")} · {_("Cost")}</div></section>'
    )


def view_memory(cfg: Config, k: dict, m: dict, deltas: dict, host: dict) -> str:
    facts = s(k["FACTS"])
    # only with the tab on: off, this view is byte-for-byte what it was
    map_link = (f'<div class="sec"><a class="chip" href="#mmap">{_("What exactly the agent remembers — the memory map")} →</a></div>'
                if cfg.get("views.memory_map", False) else "")
    growth = deltas.get("facts") or f'<span style="color:var(--ink3);font-size:13px">{_("history is accumulating")}</span>'
    backup = cfg.get("memory.backup_branch", "")
    meta = f'{_("limits from")} <b>config.yaml</b>' + (f' · {_("backup to branch")} <b>{esc(backup)}</b> {_("daily at")} {esc(host["sync_at"])}' if backup else "")
    return (
        '<section class="view" id="v-mem">'
        f'<div class="vh"><div class="kick">{_("Four layers")}</div><h1>{_("Memory")}</h1>'
        f'<p>{_("Two of the four layers are bounded: they have a hard character ceiling, and when it is close the nightly consolidation must compress, not append.")}</p>'
        f'<div class="meta">{meta}</div></div>'
        '<div class="kpis">'
        f'<div class="kpi info"><div class="l">Holographic</div><div class="v">{facts}</div><div class="x">{esc(facts_caption(k["FACTS"], host.get("recall")))}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Fact growth")}</div><div class="v" style="font-size:17px">{growth}</div><div class="x">{_("holographic dynamics · 7d")}</div></div>'
        f'<div class="kpi {cls_pct(m["MEMPCT"])}"><div class="l">MEMORY.md</div><div class="v">{pct_txt(m["MEMPCT"])}</div><div class="x">{limit_txt(m["MEMCH"], m["MEMLIM"])} · {m["MEMENT"]} §</div></div>'
        f'<div class="kpi {cls_pct(m["USERPCT"])}"><div class="l">USER.md</div><div class="v">{pct_txt(m["USERPCT"])}</div><div class="x">{limit_txt(m["USERCH"], m["USERLIM"])}</div></div>'
        f'<div class="kpi"><div class="l">{_("Memory calls · 30d")}</div><div class="v">{s(k["MEMCALLS"])}</div><div class="x">{_("memory tool")} · {_("read+write")}</div></div>'
        f'<div class="kpi"><div class="l">{_("Transcripts")}</div><div class="v">{s(k["MSGS"])}</div><div class="x">state.db · {_("short-term memory")}</div></div>'
        '</div>' + map_link + host.get("approvals", "")
        + memory_flow_svg(facts, s(k["MSGS"]), pct_txt(m["MEMPCT"]))
        + f'<div class="printonly">{_("system dashboard")} · {_("Memory")}</div></section>'
    )


def memory_flow_svg(facts: str, msgs: str, mempct: str) -> str:
    return (
        f'<div class="blk" style="margin-top:16px"><h2><em>◆</em> {_("Memory flow")} <span>{_("conversation → facts → consolidation")}</span></h2><div class="body">'
        '<div class="dg">'
        f'<svg viewBox="0 0 900 400" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc(_("Memory pipeline: input, accumulation, nightly consolidation, durable"))}">'
        '<defs>'
        '<marker id="m-lime" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path class="mk-lime" d="M0 0L10 5L0 10z"/></marker>'
        '<marker id="m-cy" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path class="mk-cy" d="M0 0L10 5L0 10z"/></marker>'
        '<marker id="m-dim" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path class="mk-dim" d="M0 0L10 5L0 10z"/></marker>'
        '</defs>'
        '<line x1="223" y1="44" x2="223" y2="236" stroke="var(--line2)" stroke-dasharray="3 5"/>'
        '<line x1="453" y1="44" x2="453" y2="236" stroke="var(--line2)" stroke-dasharray="3 5"/>'
        '<line x1="683" y1="44" x2="683" y2="236" stroke="var(--line2)" stroke-dasharray="3 5"/>'
        f'<g class="kd" text-anchor="middle"><text x="104" y="28">1 · {esc(_("INPUT"))}</text><text x="334" y="28">2 · {esc(_("ACCUMULATION — AUTOMATIC"))}</text><text x="564" y="28">3 · {esc(_("NIGHT"))}</text><text x="795" y="28">4 · {esc(_("DURABLE"))}</text></g>'
        f'<g class="node-in" style="animation-delay:.05s"><rect class="nd" x="16" y="100" width="176" height="76" rx="11"/><text class="kd" x="34" y="122">{esc(_("CHATS"))}</text><text class="tt" x="34" y="144">{esc(_("Conversation"))}</text><text class="ms" x="34" y="162">{esc(_("voice · photo · text"))}</text></g>'
        f'<g class="node-in" style="animation-delay:.14s"><rect class="nd-hub" x="246" y="52" width="176" height="76" rx="11"/><text class="kd" x="264" y="74">{esc(_("LONG-TERM"))}</text><text class="tt" x="264" y="96">{esc(_("Holographic facts"))}</text><text class="ms" x="264" y="114">memory_store.db · {esc(facts)}</text></g>'
        f'<g class="node-in" style="animation-delay:.2s"><rect class="nd" x="246" y="148" width="176" height="76" rx="11"/><text class="kd" x="264" y="170">{esc(_("SHORT-TERM"))}</text><text class="tt" x="264" y="192">{esc(_("Transcripts"))}</text><text class="ms" x="264" y="210">state.db · {esc(msgs)}</text></g>'
        f'<g class="node-in" style="animation-delay:.28s"><rect class="nd-cy" x="476" y="90" width="176" height="96" rx="11"/><text class="kd" x="494" y="112">{esc(_("FILTER · PRE-CHECK"))}</text><text class="tt" x="494" y="134">Dreaming</text><text class="ms" x="494" y="152">{esc(_("keep what is stable,"))}</text><text class="ms" x="494" y="168">{esc(_("let go of the temporary"))}</text></g>'
        f'<g class="node-in" style="animation-delay:.36s"><rect class="nd-hub" x="706" y="52" width="178" height="76" rx="11"/><text class="kd" x="724" y="74">{esc(_("HARD CEILING"))} · {mempct}</text><text class="tt" x="724" y="96">MEMORY.md</text><text class="ms" x="724" y="114">{esc(_("§ rules · memory tool"))}</text></g>'
        f'<g class="node-in" style="animation-delay:.42s"><rect class="nd" x="706" y="148" width="178" height="76" rx="11"/><text class="kd" x="724" y="170">{esc(_("HUMAN-CURATED · GIT"))}</text><text class="tt" x="724" y="192">USER.md + knowledge</text><text class="ms" x="724" y="210">{esc(_("profile and references"))}</text></g>'
        f'<g class="node-in" style="animation-delay:.5s"><rect class="nd-off" x="476" y="246" width="176" height="54" rx="11"/><text class="ms" x="494" y="270">{esc(_("not stored:"))}</text><text class="ms" x="494" y="288">{esc(_("one-off events · decay"))}</text></g>'
        '<path class="fld" d="M192 128 C214 124, 222 98, 244 92" marker-end="url(#m-dim)"/>'
        '<path class="fld" d="M192 148 C214 152, 222 178, 244 184" marker-end="url(#m-dim)"/>'
        f'<text class="lbd" x="218" y="252" text-anchor="middle">{esc(_("NO DECISION"))}</text>'
        '<path class="flc draw" style="--len:70" d="M422 96 C448 102, 452 112, 474 120" marker-end="url(#m-cy)"/>'
        '<path class="flc draw" style="--len:70" d="M422 180 C448 174, 452 164, 474 156" marker-end="url(#m-cy)"/>'
        f'<text class="lbc" x="448" y="252" text-anchor="middle">{esc(_("READS THE WINDOW"))}</text>'
        '<path class="fl draw" style="--len:70" d="M652 126 C674 120, 682 98, 704 92" marker-end="url(#m-lime)"/>'
        f'<text class="lb" x="678" y="252" text-anchor="middle">{esc(_("PROMOTES"))}</text>'
        '<path class="fld" d="M564 186 L564 244" marker-end="url(#m-dim)"/>'
        '<path class="fl draw" style="--len:820" d="M790 224 C790 312, 660 348, 420 348 C238 348, 104 332, 104 178" marker-end="url(#m-lime)"/>'
        f'<text class="lb" x="430" y="372" text-anchor="middle">{esc(_("WHAT WAS PROMOTED RETURNS INTO THE NEXT CONVERSATION"))}</text>'
        '</svg></div>'
        f'<div class="dglg"><span><i style="background:var(--lime)"></i>{esc(_("managed flow — promotion"))}</span><span><i style="background:var(--cyan)"></i>{esc(_("reads the window"))}</span><span><i style="background:var(--flow-dim)"></i>{esc(_("happens by itself, no decision"))}</span></div>'
        f'<div class="algo"><b>{_("4 layers.")}</b> {_("<b>Holographic</b> (memory_store.db — facts with trust/retrieval) · <b>runtime MEMORY/USER</b> (bounded Hermes memory, changed through the memory tool; at 100% dreaming must consolidate, not append) · <b>state.db</b> (transcripts and token telemetry) · versioned references (<b>root USER/MEMORY + knowledge/</b>). <b>Flow:</b> conversation → facts; at night <b>dreaming</b> promotes stable facts through a pre-check, does not delete decays and does not store one-off events.")}</div>'
        '</div></div>'
    )


def view_cron(cfg: Config, cron_html: str, host: dict) -> str:
    return (
        '<section class="view" id="v-cron">'
        f'<div class="vh"><div class="kick">{_("Cron · schedule and price")}</div><h1>{_("Automation")}</h1>'
        f'<p>{_("Simple reminders run without a single model call. Heavy jobs are woken by prechecks: no work — the model is not touched.")}</p>'
        f'<div class="meta">{_("source")} — <b>cron/jobs.json</b> · {_("telemetry from")} <b>state.db</b></div></div>'
        + cron_html
        + f'<div class="printonly">{_("system dashboard")} · {_("Automation")}</div></section>'
    )


def config_map_html(cfg: Config, lang: str) -> str:
    """Config view: gen_config under the Hermes venv python (needs yaml + core), else last good cache."""
    py = cfg.venv_python
    html = ""
    if py and Path(py).is_file():
        env = child_environment(cfg.home, {"HERMES_DASHBOARD_LANG": lang,
                                           "PYTHONPATH": str(Path(__file__).parent.parent)})
        if cfg.path:
            env["HERMES_DASHBOARD_CONFIG"] = str(cfg.path)
        try:
            r = subprocess.run([py, "-m", "hermes_dashboard.gen_config"], env=env, capture_output=True,
                               text=True, timeout=120)
            if r.stderr:
                sys.stderr.write(r.stderr)
            if r.returncode == 0:
                html = r.stdout
        except (OSError, subprocess.SubprocessError) as e:
            sys.stderr.write(f"gen_config: {e}\n")
    stale = ""
    if not html:
        cache = home() / "cache" / f"config-map.{lang}.html"
        if cache.is_file():
            html = read_text_safe(cache)
            stale = f'<div class="cfempty">⚠️ {_("The config map was not rebuilt on this run — the self-check failed, the last good version is shown. See the dashboard log.")}</div>'
    if not html:
        html = (f'<div class="vh"><div class="kick">{_("Configuration")}</div><h1>{_("Config")}</h1>'
                f'<p>{_("Config map unavailable: the generator did not run (paths.venv_python must point to the Hermes venv) and there is no cache.")}</p></div>')
    return (f'<section class="view" id="v-cfg">{stale}{html}'
            f'<div class="printonly">{_("system dashboard")} · {_("Config")}</div></section>')


def _warn_primary_mismatch(cfg: Config) -> None:
    """dashboard.json and the agent's config.yaml both name a primary provider.

    Nothing reconciles them, and a mismatch is invisible: cost attribution goes
    to a provider the agent never uses, so the primary card reads zero and every
    real session looks like a paid fallback. Cheap to notice, expensive to debug.
    """
    declared = str(cfg.get("providers.primary.id", "") or "")
    running = str(yaml_get("model.provider", "") or "")
    if declared and running and declared != running:
        print("[config] providers.primary.id is %r but config.yaml says model.provider is %r "
              "— cost will be attributed to a provider the agent does not use"
              % (declared, running), file=sys.stderr)


def _safe(name: str, fn, fallback_html: str = "", detail: bool = True) -> str:
    """Run a section generator; a crash costs that section, not the page.

    The promise in the README is that a failed generator shows up in the log
    rather than as a blank dashboard — this is where that promise is kept. A
    bad regex or an unexpected schema in one card used to abort the build and
    leave yesterday's pages in place with nothing saying why.
    """
    try:
        return fn()
    except Exception as e:                       # noqa: BLE001 — deliberately broad
        # detail=False for a section that draws memory text: an error message can quote it, the log is not private
        print("[section] %s failed: %s%s" % (name, type(e).__name__, (": %s" % (e,)) if detail else ""),
              file=sys.stderr)
        return fallback_html


def _warn_if_open_to_all(out_dir: Path) -> None:
    """With the memory map on, the pages hold memory text. Basic-auth guards the web; on a shared host any
    local account (another site's PHP, a panel user) reads a page it can reach: every folder from / to the
    output enterable by others, and the page readable by them (pages are written 0644). Say so; the fix is
    the operator's (README: the output folder in the web server's group, mode 2750)."""
    if os.name != "posix":
        return
    try:
        out = Path(out_dir).resolve()
        if all(p.stat().st_mode & 0o001 for p in (out, *out.parents)):
            print("[section] memory-map: every local user can read the pages in %s (each folder up to it is "
                  "open to others); see README, \"Before you turn it on\"" % out, file=sys.stderr)
    except OSError:
        pass


# ── main ──────────────────────────────────────────────────────────────

def build_all(cfg: Config, only_lang: str | None = None, out_dir: Path | None = None) -> list[Path]:
    set_current(cfg)
    out_dir = out_dir or cfg.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    # `with`, not manual __enter__/__exit__: a build that raises used to leave the
    # lock file behind and block every build for the next fifteen minutes.
    with _BuildLock(out_dir) as lock:
        if not lock.held:
            return []
        return _build_pages(cfg, only_lang, out_dir)


def _build_pages(cfg: Config, only_lang: str | None, out_dir: Path) -> list[Path]:
    load_budgets_env(cfg)   # HERMES_DASHBOARD_QUOTA_ALERT_PCT etc. reach the collectors without a wrapper
    _warn_primary_mismatch(cfg)
    _safe("collectors", lambda: run_collectors(cfg))
    _safe("quota-history", quota_history.record)
    k = _safe("kpis", lambda: collect_kpis(cfg), {})
    m = _safe("memory", lambda: memory_facts(cfg), MEMORY_UNKNOWN)
    deltas = _safe("history", lambda: history.update_and_deltas({
        "facts": k.get("FACTS"), "input7d": k.get("TOK7_IN"),
        "fallback7": k.get("FALLBACK7"), "sess7": k.get("SESS7"),
    }), {})
    chain = _safe("chain", gen_banner.state, {})
    gw = _safe("gateway", sysinfo.gateway_state, "")
    sha, commit = _safe("git", sysinfo.git_head, ("—", "—"))
    disk, diskp = _safe("disk", sysinfo.disk, ("—", None))
    ram, ramp = _safe("ram", sysinfo.ram, ("—", None))
    gwcls, gwdot = sysinfo.gateway_look(gw)
    every = _safe("cron-freq", lambda: sysinfo.cron_every_minutes("hermes-dashboard")
                  or sysinfo.cron_every_minutes("dashboard-gen"), 0)
    skills = _safe("skills", gen_connectors.our_skill_names, [])
    # The memory map runs the plugin's exporter once per build (it is the same in
    # every language) and only when the tab is on: off, nothing is spawned.
    mmap_on = bool(cfg.get("views.memory_map", False))
    mmap, mmap_err = (_safe("memory-map", lambda: gen_memory_map.load(cfg), (None, None), detail=False)
                      if mmap_on else (None, None))
    if mmap_on:
        _warn_if_open_to_all(out_dir)
    # the tile counts memory_store.db; a map of another store would put two memories in one caption
    same_store = cfg.path_in_home(cfg.get("memory_map.store") or "memory_store.db") == home() / "memory_store.db"
    recall = _safe("recallable", lambda: gen_memory_map.recallable(mmap), None, detail=False) if same_store else None
    # collected once: the languages differ in words, not in what happened
    ledger = _safe("cron-ledger", gen_cron_history.read_ledger, None)
    pending = _safe("pending", gen_approvals.collect, None)
    tools = _safe("tool-results", gen_tool_failures.collect, None)
    helpers = _safe("helpers", gen_helpers.collect, None)
    skill_use = _safe("skill-use", gen_skill_use.collect, None)
    turns = _safe("turns", gen_turns.collect, None)
    quota = _safe("quota-forecast", quota_history.forecast, None)
    advice = _safe("advice", lambda: gen_advice.collect(helpers, tools, skill_use, turns, quota), None)
    attention = _safe("attention", lambda: gen_attention.collect(gwcls, diskp, ramp, ledger, pending, tools, quota=quota), None)
    # without the ledger "nothing was skipped" is only what nobody has checked
    skipped = attention["skipped"] if attention and (ledger is not None or attention["skipped"]) else None
    written: list[Path] = []
    for lang in cfg.languages:
        if only_lang and lang != only_lang:
            continue
        set_lang(lang)
        host = {
            "dot": gwdot, "gwcls": gwcls,
            "gwt": _("running") if gw == "active" else sysinfo.state_label(gw),
            "up": _safe("uptime", sysinfo.uptime_text, "—"),
            "load": _safe("load", sysinfo.loadavg, "—"),
            "cores": _safe("cores", sysinfo.cores, 0),
            "disk": disk, "diskp": diskp,
            "ram": ram, "ramp": ramp,
            "now": _safe("now", sysinfo.now_label, "—"),
            "sync": _safe("sync", sysinfo.last_sync, "—"),
            "sync_at": _safe("sync-at", lambda: sysinfo.cron_hhmm("autosync"), ""),
            "sha": sha, "commit": commit,
            "freq": _("every {n} min").format(n=every) if every else _("on schedule"),
            "skilln": len(skills), "chain": chain,
            "events": _safe("events", lambda: gen_events.build(skipped)),
            "security": _safe("security", gen_security.build),
            "recall": recall,
        }
        banner = _safe("banner", gen_banner.build, None)
        host["attention"] = (_safe("attention-block", lambda: gen_attention.build(attention, None if banner is None else bool(banner)),
                                   gen_attention.broken()) if attention else gen_attention.broken())
        host["approvals"] = _safe("approvals", lambda: gen_approvals.card(pending))
        cron_runs = _safe("cron-history", lambda: gen_cron_history.card(ledger, skipped=skipped or ()))
        # what the agent did badly and what it carries for nothing: each card fails on its own
        cards = "".join((_safe("answers", lambda: gen_turns.card(turns)),
                         _safe("tool-failures", lambda: gen_tool_failures.card(tools)),
                         _safe("skills-unused", lambda: gen_skill_use.card(skill_use))))
        usage, analytics = _safe("usage", gen_usage.build, ("", ""))
        title = f'{cfg.get("agent.name")} — {_("system dashboard")}'
        page = (render.head(cfg, title, lang)
                + render.rail(cfg, lang, "over", host["dot"], host["gwt"], host["sync"], sha, commit)
                + '<main class="work"><div class="pad">' + (banner or "")
                + _safe("overview", lambda: view_overview(cfg, k, deltas, host, lang))
                + _safe("cost", lambda: view_cost(
                    cfg, usage, analytics,
                    _safe("models", gen_models.build) + _safe("helpers-card", lambda: gen_helpers.card(helpers)), cards,
                    _safe("advice-card", lambda: gen_advice.card(advice)) if advice else ""))
                + _safe("memory-view", lambda: view_memory(cfg, k, m, deltas, host))
                + (_safe("memory-map-view", lambda: gen_memory_map.view(cfg, mmap, mmap_err, every),
                         gen_memory_map.unavailable(cfg, None), detail=False) if mmap_on else "")
                + _safe("cron", lambda: view_cron(cfg, _safe("cron-chart", lambda: gen_cron.build(skipped or ())) + cron_runs, host))
                + (_safe("config-map", lambda: config_map_html(cfg, lang))
                   if cfg.get("views.config_map", True) else "")
                + f'<footer><span>{_("Private dashboard")} · {_("generated")} {esc(host["now"])}</span>'
                + f'<span>{esc(cfg.get("agent.config_repo_label", "")) or "hermes-dashboard"}</span></footer>'
                + '</div></main>' + render.bottom_tabs(cfg, lang, "over") + render.script()
                + (gen_memory_map.script() if mmap_on else "") + '</body></html>')
        target = out_dir / render.page_name(lang, cfg)
        _atomic_write(target, page)
        written.append(target)
        if cfg.get("views.connectors", True):
            ctarget = out_dir / render.page_name(lang, cfg, "connectors")
            chtml = _safe("connectors", lambda: gen_connectors.build_page(cfg, lang, host))
            if chtml:
                _atomic_write(ctarget, chtml)
                written.append(ctarget)
    return written


def _atomic_write(target: Path, text: str) -> None:
    """Publish one page. See common.atomic_write for why the temp name is unique."""
    atomic_write(target, text)


class _BuildLock:
    """Best-effort single-writer lock on the output directory.

    Not a correctness requirement (the writes are atomic on their own) but it
    stops cron and a manual rebuild from doing the same work twice and from
    publishing a half-and-half set of pages. A lock older than STALE seconds is
    assumed to belong to a build that died and is taken over.
    """

    STALE = 900

    def __init__(self, out_dir: Path):
        self.path = out_dir / ".hermes-dashboard.lock"
        self.held = False

    def __enter__(self):
        try:
            if self.path.is_file() and time.time() - self.path.stat().st_mtime > self.STALE:
                self.path.unlink(missing_ok=True)
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            self.held = True
        except FileExistsError:
            print("[build] another build holds " + str(self.path) + " — skipping this run", file=sys.stderr)
        except OSError as e:
            print("[build] lock unavailable (%s) — building anyway" % (e,), file=sys.stderr)
            self.held = True
        return self

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-dashboard build")
    ap.add_argument("--config")
    ap.add_argument("--out")
    ap.add_argument("--lang")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    for e in cfg.validate():
        sys.stderr.write(f"dashboard.json: {e}\n")
    files = build_all(cfg, a.lang, Path(a.out).expanduser() if a.out else None)
    for f in files:
        sys.stderr.write(f"wrote {f} ({f.stat().st_size} bytes)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
