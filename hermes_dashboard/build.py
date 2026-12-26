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
from collections import defaultdict
from pathlib import Path

from . import (embedded, gen_advice, gen_approvals, gen_attention, gen_banner, gen_connectors, gen_cron, gen_cron_history,
               gen_events, gen_helpers, gen_memory_map, gen_memory_work, gen_models, gen_prompt, gen_rules, gen_security,
               gen_settings_file, gen_skill_use, gen_tool_failures, gen_turns, gen_usage, gen_year, history, periods, provider_status, quota_history, render, sysinfo,
               usage_history)
from .common import (active, atomic_write, bills, deliberate_paid, esc, fallback, fill_zone, fmt_tok, home, lost_zone,
                     read_text_safe, recorded_id, scalar, sessions_from, usage_from, yaml_get)
from .gen_banner import chain_card, fallback_words
from .gen_memory import (MEMORY_UNKNOWN, facts_tile, facts_total, holo_store, _memory_dict, facts_caption, memory_facts, pct_txt, s,  # noqa: F401
                         view_memory)
from .config import Config, child_environment, load_budgets_env, load_config, set_current
from .i18n import _, punctuate, set_lang


# ── data that does not depend on the language ─────────────────────────

def collect_kpis(cfg: Config) -> dict:
    W7 = "started_at >= strftime('%s','now','-7 days')"
    calls, answers, said = usage_from(), usage_from(helpers=False), sessions_from()
    # an incident happens when the paid model answers, however old the chat is
    LATELY = W7.replace("started_at", "last_seen")
    q = {
        "SESS7": f"SELECT count(*) FROM {said} WHERE {active()} AND {W7}",
        "PASSIVE7": f"SELECT count(*) FROM sessions WHERE NOT ({active()}) AND {W7}",
        "CRON7": f"SELECT count(*) FROM {said} WHERE source='cron' AND {active()} AND {W7}",
        "FALLBACK7": f"SELECT count(DISTINCT id) FROM {answers} WHERE {fallback(cfg)} AND {LATELY}",
        "PAIDCLI7": f"SELECT count(DISTINCT id) FROM {answers} WHERE {deliberate_paid(cfg)} AND {LATELY}",
        "TOK7_IN": f"SELECT coalesce(sum(input_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_OUT": f"SELECT coalesce(sum(output_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_REASON": f"SELECT coalesce(sum(reasoning_tokens),0) FROM {calls} WHERE {W7}",
        "TOK7_CALLS": f"SELECT coalesce(sum(api_call_count),0) FROM {calls} WHERE {W7}",
        "TOK7_CRON": f"SELECT coalesce(sum(input_tokens),0) FROM {calls} WHERE source='cron' AND {W7}",
        "MSGS": "SELECT count(*) FROM messages",
        "SESS": f"SELECT count(*) FROM {said} WHERE {active()}",
        "MEMCALLS": "SELECT count(*) FROM messages WHERE tool_name IN ('memory','fact_store','fact_feedback') AND timestamp >= strftime('%s','now','-30 days')",
    }
    out = {k: scalar(sql, default=None) for k, sql in q.items()}
    out["FACTS"] = facts_total(cfg)
    return out


def run_collectors(cfg: Config) -> None:
    """Refresh JSON caches (fail-open: an error leaves the previous cache)."""
    provider_status.refresh(cfg)
    if provider_status.bill_without_key(cfg):
        print("[collector] anthropic_cost: the real bill is not renewed: ANTHROPIC_ADMIN_KEY is not in the environment of "
              "the build (the .env of Hermes is no longer read)", file=sys.stderr)
    env = child_environment(cfg.home, {"PYTHONPATH": str(Path(__file__).parent.parent), "HERMES_DASHBOARD_CACHE_DIR": str(cfg.cache)})
    jobs = []
    if bills(cfg):
        jobs.append(("anthropic_cost", [sys.executable, "-m", "hermes_dashboard.collectors.anthropic_cost"]))
    for name, cmd in jobs:
        # A hung network call must not cost the whole build: the page renders
        # from the previous cache and stderr says why.
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
            # a collector that got nothing exits 0 and leaves the old cache: its reason is
            # the only sign that the page is about to show old numbers
            if r.returncode != 0 or r.stderr.strip():
                print(f"[collector] {name}: rc={r.returncode} {r.stderr.strip()[-300:]}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"[collector] {name}: not run ({e})", file=sys.stderr)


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


def load_word(cls: str) -> str:
    return {"ok": _("calm"), "warn": _("busy"), "no": _("overloaded")}.get(cls, "—")


def room(text: str) -> str:
    """"49 GB" large, "free of 80" small: sysinfo puts them on two lines."""
    left, _nl, rest = text.partition("\n")
    return esc(left) + (f" <small>{esc(rest)}</small>" if rest else "")


def room_word(share) -> str:
    """"used 91% · running out": the number and what it means."""
    if share is None:
        return "—"
    note = {"warn": _("running out"), "no": _("almost none left")}.get(share_class(share))
    return _("used") + f" {round(share)}%" + (f" · <b>{note}</b>" if note else "")


# ── views ─────────────────────────────────────────────────────────────

def tok(n) -> str:
    """Tokens; "—" when there is no state.db to count them in, which is not a zero."""
    return "—" if n is None else fmt_tok(n)


def view_overview(cfg: Config, k: dict, deltas: dict, host: dict, lang: str) -> str:
    people = "".join(f'<span>{esc(p.get("label", ""))} · <b>{esc(p.get("handle", ""))}</b></span>'
                     for p in cfg.get("agent.people", []))
    fam = f'<div class="fam">{people}</div>' if people else ""
    # inside Hermes all of this is in the line above the tabs, or nothing the reader has to be told on every visit
    top = "" if cfg.data else (
        f'<div class="vh"><div class="kick">{esc(cfg.text(cfg.get("agent.tagline"), lang))}</div>'
        f'<h1>{_("System overview")}</h1><p>{esc(cfg.text(cfg.get("agent.description"), lang))}</p>{fam}'
        f'<div class="meta">{_("built")} <b>{esc(host["now"])}</b> · {esc(host["freq"])}'
        f' · {_("sync")} <b>{esc(host["sync"])}</b> · {_("commit")} <b>{esc(host["commit"])}</b></div></div>')
    fbclass, fb, fb_sub = fallback_words(k.get("FALLBACK7"), k.get("PAIDCLI7"), cfg)
    dot = host["dot"]
    pulse = "pip on" if host["gwcls"] == "ok" else "pip"
    load = load_class(host["load"], host["cores"])
    return (
        '<section class="view on" id="v-over">'
        + top + host["attention"]
        + '<div class="kpis prime" id="tiles">'
        f'<div class="kpi {host["gwcls"]}"><div class="l"><span class="{pulse}" style="background:{dot}"></span>Gateway</div><div class="v">{esc(host["gwt"])}</div><div class="x">{_("uptime")} {esc(host["up"])}</div></div>'
        f'<div class="kpi"><div class="l">{_("Sessions · 7 days")}</div><div class="v">{s(k["SESS7"])}</div><div class="x">{_("with a model call")} · cron: {s(k["CRON7"])} · {_("no answer")}: {s(k["PASSIVE7"])} {deltas.get("sess7", "")}</div></div>'
        f'<div class="kpi {fbclass}"><div class="l">{_("Fallback · 7 days")}</div><div class="v">{esc(fb)}</div><div class="x">{esc(fb_sub)} {deltas.get("fallback7", "")}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Input · 7 days")}</div><div class="v">{tok(k["TOK7_IN"])}</div><div class="x">cron: {tok(k["TOK7_CRON"])} {deltas.get("input7d", "")}</div></div>'
        '</div><div class="kpis sub">'
        f'<div class="kpi {load}"><div class="l">{_("Load 1/5/15")}</div><div class="v">{load_word(load)}</div><div class="x">{esc(host["load"])} · {_("processor cores: {n}").format(n=esc(host["cores"]))}</div></div>'
        f'<div class="kpi {share_class(host["diskp"])}"><div class="l">{_("Server disk")}</div><div class="v">{room(host["disk"])}</div><div class="x">{room_word(host["diskp"])}</div></div>'
        f'<div class="kpi {share_class(host["ramp"])}"><div class="l">{_("Server RAM")}</div><div class="v">{room(host["ram"])}</div><div class="x">{room_word(host["ramp"])}</div></div>'
        f'<div class="kpi"><div class="l">{_("Messages · total")}</div><div class="v">{s(k["MSGS"])}</div><div class="x">{s(k["SESS"])} {_("sessions with a model, all time")}</div></div>'
        f'<div class="kpi info"><div class="l">{_("Output / reasoning · 7d")}</div><div class="v">{tok(k["TOK7_OUT"])} / {tok(k["TOK7_REASON"])}</div><div class="x">{_("model requests: {n}").format(n=s(k["TOK7_CALLS"]))}</div></div>'
        + facts_tile(cfg, k["FACTS"], host["recall"], host["m"]) +
        f'<div class="kpi"><div class="l">{_("Custom skills")}</div><div class="v">{host["skilln"]}</div><div class="x">{_("skills of this agent")}</div></div>'
        '</div>'
        + chain_card(cfg, host["chain"])
        + host["events"] + host["security"]
        + f'<div class="printonly">{esc(cfg.get("agent.name"))} · {_("system dashboard")} · {_("Overview")} · {esc(host["now"])}</div>'
        '</section>'
    )


def view_cost(cfg: Config, usage: str, analytics: str, models: str = "", cards: str = "", advice: str = "") -> str:
    """`advice` opens the tab, `models` stands under the provider cards it adds up to, `cards` close it."""
    quota = quota_history.source()
    return (
        '<section class="view" id="v-cost">'
        + render.view_head(cfg, _("Money and limits"), _("Cost"), gen_usage.intro(),
                           gen_usage.prices_from() + (f' · {_("live quota from")} <b>{esc(quota)}</b>' if quota else ""))
        + (f'<div class="sec">{advice}</div>' if advice else "")
        + (usage or f'<div class="sec"><div class="card"><div style="color:var(--ink3);font-size:13px">{_("Usage data unavailable (state.db).")}</div></div></div>')
        + models + analytics + (f'<div class="sec"><p class="own">{esc(_("The cards below do not depend on the chosen period: each says itself what it covers."))}</p>{cards}</div>' if cards else "")
        + f'<div class="printonly">{_("system dashboard")} · {_("Cost")}</div></section>'
    )


def view_cron(cfg: Config, cron_html: str, host: dict) -> str:
    return (
        '<section class="view" id="v-cron">'
        + render.view_head(cfg, _("Cron · schedule and price"), _("Automation"),
                           _("Simple reminders run without a single model call. Heavy jobs are woken by prechecks: no work — the model is not touched."),
                           f'{_("source")} — <b>cron/jobs.json</b> · {_("telemetry from")} <b>state.db</b>')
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
    if declared and running and running.lower() != "auto" and declared not in (running, recorded_id(running)):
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
    _safe("usage-history", usage_history.record)
    k = _safe("kpis", lambda: collect_kpis(cfg), defaultdict(lambda: None))   # no number is a dash
    m = _safe("memory", lambda: memory_facts(cfg), MEMORY_UNKNOWN)
    change = _safe("history", lambda: history.update({
        "facts": k.get("FACTS"), "input7d": k.get("TOK7_IN"),
        "fallback7": k.get("FALLBACK7"), "sess7": k.get("SESS7"),
    }), {})
    gw = _safe("gateway", sysinfo.gateway_state, "")
    sha, commit = ("—", "—") if cfg.data else _safe("git", sysinfo.git_head, ("—", "—"))
    _text, diskp = _safe("disk", sysinfo.disk, ("—", None))
    _text, ramp = _safe("ram", sysinfo.ram, ("—", None))
    gwcls, gwdot = sysinfo.gateway_look(gw)
    every = _safe("cron-freq", lambda: next(filter(None, map(sysinfo.cron_every_minutes, ("hermes-agent-dashboard", "hermes-dashboard", "dashboard-gen"))), 0), 0)
    skills = _safe("skills", gen_connectors.own_skills, [])
    # The memory map asks for its snapshot once per build (it is the same in
    # every language) and only when it is on: off, nothing is spawned.
    built = int(time.time())
    mmap_on = bool(cfg.get("views.memory_map", False))
    if mmap_on and cfg.data:
        mmap, mmap_err = _safe("memory-map", lambda: gen_memory_map.inside(cfg, [only_lang] if only_lang else cfg.languages), None, detail=False), None
        mmap_on = cfg.raw["views"]["memory_map"] = mmap is not None       # and with it the links to the map
    else:
        mmap, mmap_err = (_safe("memory-map", lambda: gen_memory_map.load(cfg), (None, None), detail=False)
                          if mmap_on else (None, None))
    if mmap_on and not cfg.data:        # the plugin closes its folder itself
        _warn_if_open_to_all(out_dir)
    # the tile counts memory_store.db; a map of another store would put two memories in one caption
    same_store = cfg.data or cfg.path_in_home(cfg.get("memory_map.store") or "memory_store.db") == holo_store(cfg)
    recall = _safe("recallable", lambda: gen_memory_map.recallable(mmap), None, detail=False) if mmap_on and same_store else None
    # collected once: the languages differ in words, not in what happened
    ledger = _safe("cron-ledger", gen_cron_history.read_ledger, None)
    pending = _safe("pending", gen_approvals.collect, None)
    tools = _safe("tool-results", gen_tool_failures.collect, None)
    helpers = {days: _safe("helpers", lambda: gen_helpers.collect(days), None) for days in periods.PERIODS}
    skill_use = _safe("skill-use", gen_skill_use.collect, None)
    turns = _safe("turns", gen_turns.collect, None)
    quota = _safe("quota-forecast", quota_history.forecast, None)
    prompt = _safe("prompt", gen_prompt.collect, None, detail=False)
    rules = _safe("rules", gen_rules.collect, None, detail=False)
    memwork = _safe("memory-work", lambda: gen_memory_work.collect(cfg), None, detail=False)
    advice = _safe("advice", lambda: gen_advice.collect(helpers[30], tools, skill_use, turns, quota), None)
    attention = _safe("attention", lambda: gen_attention.collect(gwcls, diskp, ramp, ledger, pending, tools, quota=quota,
                                                                 rules=rules, memwork=memwork), None)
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
            # asked again for the words of this language; the share is the one the rest of the page was judged by
            "disk": _safe("disk", sysinfo.disk, ("—", None))[0], "diskp": diskp,
            "ram": _safe("ram", sysinfo.ram, ("—", None))[0], "ramp": ramp,
            "now": _safe("now", sysinfo.now_label, "—"),
            "built": built,
            "sync": "—" if cfg.data else _safe("sync", sysinfo.last_sync, "—"),
            "sync_at": _safe("sync-at", lambda: sysinfo.cron_hhmm("autosync"), ""),
            "sha": sha, "commit": commit,
            "freq": _("every {n} min").format(n=every) if every else (_("when the page is opened") if cfg.data else _("on schedule")),
            "skilln": len(skills), "chain": _safe("chain", gen_banner.state, {}),
            "events": _safe("events", lambda: gen_events.build(skipped)),
            "security": _safe("security", gen_security.build),
            "recall": recall, "m": m,
        }
        mmap_view = _safe("memory-map-view", lambda: gen_memory_map.view(cfg, mmap, mmap_err, every),
                          gen_memory_map.unavailable(cfg, None), detail=False) if mmap_on else ""
        banner = _safe("banner", gen_banner.build, None)
        host["attention"] = (_safe("attention-block", lambda: gen_attention.build(attention, None if banner is None else bool(banner)),
                                   gen_attention.broken()) if attention else gen_attention.broken())
        host["approvals"] = _safe("approvals", lambda: gen_approvals.card(pending))
        host["memwork"] = _safe("memory-work-card", lambda: gen_memory_work.card(memwork), detail=False)
        host["rules"] = _safe("rules-card", lambda: gen_rules.card(rules))
        cron_runs = _safe("cron-history", lambda: gen_cron_history.card(ledger, skipped=skipped or ()))
        # what the agent did badly and what it carries for nothing: each card fails on its own
        cards = "".join((_safe("prompt-card", lambda: gen_prompt.card(prompt)),
                         _safe("answers", lambda: gen_turns.card(turns)),
                         _safe("tool-failures", lambda: gen_tool_failures.card(tools)),
                         _safe("skills-unused", lambda: gen_skill_use.card(skill_use)),
                         _safe("year", gen_year.card)))
        deltas = history.badges(change)
        usage, analytics = _safe("usage", gen_usage.build, ("", ""))
        title = f'{cfg.get("agent.name")} — {_("system dashboard")}'
        page = (render.head(cfg, title, lang)
                + render.rail(cfg, lang, "over", host["dot"], host["gwt"], host["sync"], sha, commit)
                + '<main class="work"><div class="pad">' + render.stale_note(host["now"]) + (banner or "")
                + _safe("overview", lambda: view_overview(cfg, k, deltas, host, lang))
                + _safe("cost", lambda: view_cost(
                    cfg, usage, analytics,
                    _safe("models", gen_models.build) + _safe("helpers-card", lambda: gen_helpers.section(helpers)), cards,
                    _safe("advice-card", lambda: gen_advice.card(advice)) if advice else ""))
                + _safe("memory-view", lambda: view_memory(cfg, k, m, deltas, host))
                + mmap_view
                + _safe("cron", lambda: view_cron(cfg, _safe("cron-chart", lambda: gen_cron.build(skipped or ())) + cron_runs, host))
                + ("" if not cfg.get("views.config_map", True) else
                   _safe("config-map", lambda: gen_settings_file.view(cfg), gen_settings_file.unreadable(cfg), detail=False) if cfg.data else
                   _safe("config-map", lambda: config_map_html(cfg, lang)))
                + f'<footer><span>{_("Private dashboard")} · {_("generated")} {esc(host["now"])}</span>'
                + f'<span>{esc(cfg.get("agent.config_repo_label", "")) or "hermes-agent-dashboard"}</span></footer>'
                + '</div></main>' + render.bottom_tabs(cfg, lang, "over") + render.script(built, every, host)
                + (gen_memory_map.script() if mmap_on else "") + '</body></html>')
        if cfg.data and mmap_view and len(page.encode("utf-8")) > render.LONGEST_INSIDE:
            page = page.replace(mmap_view, gen_memory_map.no_room())
        target = out_dir / render.page_name(lang, cfg)
        _atomic_write(target, punctuate(page))
        written.append(target)
        if cfg.get("views.connectors", True):
            ctarget = out_dir / render.page_name(lang, cfg, "connectors")
            chtml = _safe("connectors", lambda: gen_connectors.build_page(cfg, lang, host))
            if chtml:
                _atomic_write(ctarget, punctuate(chtml))
                written.append(ctarget)
    if cfg.data and only_lang and written:
        embedded.forget_other_languages(cfg, only_lang, out_dir)
    return written


def _atomic_write(target: Path, text: str) -> None:
    """Publish one page. See common.atomic_write for why the temp name is unique."""
    atomic_write(target, text)


class _BuildLock:
    """Single-writer lock on the output directory.

    Not a correctness requirement (the writes are atomic on their own) but it
    stops cron and a manual rebuild from doing the same work twice and from
    publishing a half-and-half set of pages. The system holds the lock for the
    process, not the file for the lock: a build that was killed leaves nothing
    to wait for, and the file itself stays.
    """

    def __init__(self, out_dir: Path):
        self.path = out_dir / ".hermes-dashboard.lock"
        self.held = False
        self.file = None

    def __enter__(self):
        try:
            self.file = open(self.path, "a+b")
            self.held = _lock_file(self.file)
            if not self.held:
                self.file.close()
                print("[build] another build holds " + str(self.path) + " — skipping this run", file=sys.stderr)
        except OSError as e:
            print("[build] lock unavailable (%s) — building anyway" % (e,), file=sys.stderr)
            self.held = True
        return self

    def __exit__(self, *exc):
        self.held = False
        if self.file:
            self.file.close()       # and with it the lock
        return False


def _lock_file(file) -> bool:
    """False = another process has it. OSError = this file system knows no locks."""
    if os.name == "nt":
        import msvcrt
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-agent-dashboard build")
    ap.add_argument("--config")
    ap.add_argument("--out")
    ap.add_argument("--lang")
    ap.add_argument("--embedded", metavar="DIR", help="pages for the Hermes plugin, see embedded.py")
    a = ap.parse_args(argv)
    cfg = embedded.load(Path(a.embedded)) if a.embedded else load_config(a.config)
    if not a.embedded:
        set_current(cfg)
        fill_zone(cfg)
    for e in cfg.validate():
        sys.stderr.write(f"dashboard.json: {e}\n")
    if lost_zone(cfg):
        sys.stderr.write(f"timezone: no zone {lost_zone(cfg)!r} on this machine (a slip in the name, or Windows without the tzdata package); "
                         f"days and hours are counted by {cfg.get('timezone.label')}\n")
    files = build_all(cfg, a.lang, Path(a.out).expanduser() if a.out else None)
    if a.embedded and not files:
        return 1                # the plugin tells its reader why there is no new page
    for f in files:
        sys.stderr.write(f"wrote {f} ({f.stat().st_size} bytes)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
