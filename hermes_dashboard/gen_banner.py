"""Red top banner «a paid model is answering» + the routing-chain state.

The banner appears when the agent is forced onto a paid model:
  • the primary provider is in an exhausted cooldown (auth.json credential_pool
    last_status=exhausted with a future reset) — "we are on fallback right now";
  • or the latest interactive session (providers.fallback_sources, with a model
    call) went to a paid provider.
Only status fields of auth.json are read; no secrets are printed.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from datetime import datetime

from .common import (active, connect_ro, esc, home, is_free_row, is_paid_row, paid_label, parse_ts, primary, primary_id,
                     primary_model, provider_name, read_text_safe, reserves, reserves_stated, src_in, switched, tz, usage_from, yaml_get)
from .config import Config
from .i18n import _, date_fmt


def _src_in() -> str:
    return src_in() + " AND " + active()


# Statuses the core writes on a pool entry that cannot serve. "dead" and an
# explicit 401 mean the credential was *rejected*: unlike an exhausted quota it
# never comes back on its own, and every answer meanwhile is billed elsewhere.
_REJECTED_STATUSES = {"dead", "invalid", "revoked", "unauthorized"}
_REJECTED_CODES = {401, 403}


# How long Hermes benches a key that named no reset time (EXHAUSTED_TTL_*_SECONDS in the core).
_COOLDOWN_WITHOUT_RESET = 3600


def _entry_problem(e: dict) -> tuple[str, str, float] | None:
    """(kind, detail, when it ends) of one pool entry, None when it can serve."""
    status = str(e.get("last_status") or "").lower()
    if status in _REJECTED_STATUSES or e.get("last_error_code") in _REJECTED_CODES:
        reason = str(e.get("last_error_message") or e.get("last_error_reason") or "").strip()
        return "rejected", reason[:160], math.inf
    if status != "exhausted":
        return None

    def when(key):      # the core reads both an epoch and an ISO string here
        try:
            return float(e.get(key))
        except (TypeError, ValueError):
            return parse_ts(e.get(key))

    # The core clears the mark on the next use, not at the reset, so a passed
    # reset means "can answer again", not "still out".
    reset, since = when("last_error_reset_at"), when("last_status_at")
    if reset:
        return (("cooldown", date_fmt(datetime.fromtimestamp(reset, tz()), "%d.%m %H:%M"), reset)
                if reset > time.time() else None)
    if since and since + _COOLDOWN_WITHOUT_RESET < time.time():
        return None
    return "cooldown", "", math.inf       # no reset time is still a cooldown, not silence


def primary_credential_problem() -> tuple[str, str] | None:
    """(kind, detail) when the primary provider cannot answer, None when it can.

    kind is "rejected" — only a new login fixes it — or "cooldown", which resets by
    itself. The banner and the routing chain both ask here: two rules for the same
    question used to say "a paid model is answering" and "Codex answers now" on one page.
    Hermes rotates through the keys of the pool, so one usable key means healthy, and
    a key that will come back outranks one that will not; the soonest to come back counts.
    """
    try:
        d = json.loads(read_text_safe(home() / "auth.json", "null"))
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    pool = d.get("credential_pool", {}) or {}
    # an endpoint of one's own is "custom" in the records and custom:<name> here
    entries = [e for e in pool.get(primary_id()) or pool.get(yaml_get("model.provider")) or [] if isinstance(e, dict)]
    problems = [_entry_problem(e) for e in entries]
    if not problems or None in problems:
        return None
    return min(problems, key=lambda p: (p[0] != "cooldown", p[2]))[:2]


def _latest_row(cols: str, hours: int = 6):
    db = connect_ro()
    if db is None:
        return None
    try:
        with db:
            return db.execute(
                f"SELECT {cols} FROM {usage_from(helpers=False)} WHERE {_src_in()} "
                "AND last_seen >= strftime('%s','now',?) ORDER BY last_seen DESC LIMIT 1", (f"-{hours} hours",)
            ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()


def latest_paid_session():
    row = _latest_row("model, billing_provider, base_url, last_seen, (" + switched() + ") p")
    if not row or not row["p"]:
        return None
    return paid_label(row["billing_provider"], row["model"], url=row["base_url"]), date_fmt(datetime.fromtimestamp(float(row["last_seen"]), tz()), "%d.%m %H:%M")


def _reserve_first() -> dict | None:
    paid_entries, free_entries = reserves()
    return min(paid_entries + free_entries, key=lambda e: e.get("rank") or 99, default=None) if not reserves_stated() else (
        paid_entries or free_entries)[0]


def _last_reserve():
    """The reserve that gave the last answer of the week, None when the main model gave it: the first one in the chain can
    be out of money, and then every answer comes from the second."""
    row = _latest_row("billing_provider, model, base_url", 7 * 24)
    if row is None:
        return None
    route = (row["billing_provider"] or "", row["model"] or "")
    return row if is_paid_row(*route, url=row["base_url"]) or is_free_row(*route, url=row["base_url"]) else None


def build() -> str:
    prim = esc(primary()["label"])
    first, problem = _reserve_first(), primary_credential_problem()
    last = _last_reserve() if problem else None
    # only dashboard.json says that a reserve is paid; the chain of config.yaml says no more than that it is one
    billed = reserves_stated() and bool(is_paid_row(last["billing_provider"], last["model"], url=last["base_url"]) if last else reserves()[0])
    name = esc(paid_label(last["billing_provider"], last["model"], url=last["base_url"]) if last else
               (first or {}).get("label") or (first or {}).get("id") or _("paid fallback"))
    if problem is not None:
        kind, detail = problem
        if kind == "rejected":
            why = " " + _("Provider says: <b>{r}</b>.").format(r=esc(detail)) if detail else ""
            if billed:
                return _wrap(_("⛔ <b>The {p} credential was rejected.</b> It will not recover on its "
                               "own — sign in again; until then every answer is billed to the paid "
                               "fallback ({f}).").format(p=prim, f=name) + why)
            text = _("⛔ <b>The {p} credential was rejected.</b> It will not recover on its own — sign in again.").format(p=prim)
        else:
            why = " " + _("{p} recovery ~<b>{t}</b>.").format(p=prim, t=esc(detail)) if detail else ""
            if billed:
                return _wrap(_("⚠️ <b>A paid model is answering.</b> {p} is unavailable (quota/limit) — answers go through the paid fallback ({f}).").format(p=prim, f=name) + why)
            text = _("⚠️ <b>{p} is unavailable</b> (quota/limit).").format(p=prim)
        return _wrap(text + " " + (_("Meanwhile the reserve model answers ({f}).").format(f=name) if first or last else
                                   _("No reserve model is set, so meanwhile nobody answers.")) + why)
    latest = latest_paid_session()
    if latest:
        model, when = latest
        said = {"m": esc(model), "w": esc(when), "p": prim}
        if billed:
            return _wrap(_("⚠️ <b>The last answer came from a paid model</b> ({m}, {w}). {p} was temporarily unavailable; check whether the primary provider is back.").format(**said))
        return _wrap(_("⚠️ <b>The last answer came from a reserve model</b> ({m}, {w}). {p} did not answer then; check whether it is back.").format(**said))
    return ""


def _wrap(msg: str) -> str:
    return f'<div class="paidbanner"><span class="pb-dot"></span><span class="pb-txt">{msg}</span></div>'


def state() -> dict:
    """Routing chain state for the Overview highlight (must agree with the banner).

    active: 'primary' | <paid provider id> | 'free' | 'other' (outside the chain, named in "other") | '' (nobody can);
    entry: the label of the reserve that answered, for several may share an id;
    when: 'now' | 'last' (hours ago, and the main model is still down) | 'next' (nobody has answered since it went down);
    primary: ok | cooldown | rejected
    """
    problem = primary_credential_problem()
    row, when = _latest_row("billing_provider, model, base_url"), "now"
    if row is None and problem:
        row, when = _last_reserve(), "last"
    pid = primary_id()
    active_key, other, entry = "primary" if pid else "", "", ""
    prov, model = (row["billing_provider"] or "", row["model"] or "") if row else ("", "")
    if prov:
        url = row["base_url"]
        if is_paid_row(prov, model, url=url) or is_free_row(prov, model, url=url):
            active_key, entry = prov if is_paid_row(prov, model, url=url) else "free", paid_label(prov, model, url=url)
        elif prov != pid:
            active_key, other = "other", f'{provider_name(prov, url)} {model}'.strip()
    if problem and active_key == "primary":
        first, when = _reserve_first(), "next"
        active_key = "" if first is None else first["id"] if first in reserves()[0] else "free"
    kind, detail = problem or ("ok", "")
    return {"active": active_key, "primary": kind, "reset": detail if kind == "cooldown" else "", "other": other,
            "entry": entry, "when": when}


def _price(billing: str, per_m: float) -> str:
    """The last column of the chain: a tariff only where somebody has set one."""
    if billing == "usage":
        return f"${per_m:.2f}/1M" if per_m else _("usage")
    return {"subscription": _("subscription"), "free": "$0", "local": _("own server")}.get(billing, _("price unknown"))


def chain_card(cfg: Config, state: dict) -> str:
    """Routing policy: primary → reserves, with the live active step."""
    prim, stated = primary(cfg), reserves_stated(cfg)
    paid_entries, free_entries = reserves(cfg)

    said = {"last": _("answered last"), "next": _("next in line")}.get(state.get("when"), _("answering now"))

    def node(key, rank, name, desc, price, extra=""):
        cls, pip, note = "lnk", "pip off", ""
        if key == state.get("active") and state.get("entry") in (None, "", name):
            cls, pip, note = "lnk act", "pip on", f' · <b>{said}</b>'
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

    sub = prim["subscription_usd_month"]
    nodes = node("primary", _("primary · decisions"), f'{prim["label"]} {primary_model()}'.strip(), _("analysis, memory, reasoning cron"),
                 f"${sub:.0f}/" + _("mo") if sub and prim["billing"] == "subscription"
                 else _price(prim["billing"], prim["ref_in_per_m"]))
    if state.get("active") == "other":
        nodes += node("other", _("outside the chain"), state.get("other", ""), _("chosen by hand or used before the main model was changed"), "")
    if stated:
        for i, p in enumerate(paid_entries, 1):
            nodes += node(p["id"], _("reserve {n} · paid").format(n=i), str(p.get("label") or p["id"]), _("usage-billed API"),
                          _price("usage", p["in_per_m"]), "pay")
        for f in free_entries:
            nodes += node("free", _("reserve · free"), str(f.get("label") or f.get("id")), _("free key · last resort"), "$0")
        order = paid_entries + free_entries
    else:
        order = sorted(paid_entries + free_entries, key=lambda e: e["rank"])
        for e in order:
            nodes += node(e["id"] if e in paid_entries else "free", _("reserve {n}").format(n=e["rank"]), e["label"],
                          _("takes over when the previous model fails"), _price(e["billing"], e.get("in_per_m") or 0), "pay" if e in paid_entries else "")
    if order:
        algo = _("<b>{p}</b> answers by default. When it is unavailable (429/529/503/connection) the request walks the chain: <b>{c}</b> — a stepwise degradation by cost and quality, the user is never left without an answer. Simple reminders run as <b>script-only cron</b> without an inference call.").format(
            p=esc(prim["label"]), c=esc(" → ".join(str(e.get("label") or e["id"]) for e in order)))
    else:
        algo = _("<b>{p}</b> answers every request, and no reserve model is set: while it is unavailable, the agent is silent. A reserve is added in config.yaml, <code>fallback_providers</code>, or with <code>hermes fallback add</code>.").format(p=esc(prim["label"]))
    return (f'<div class="sec"><div class="sec-h"><h2>{_("Models and routing")}</h2><span class="ln"></span>'
            f'<span class="note">{_("primary — decisions · on failure — the fallback chain")}</span></div>'
            f'<div class="card full"><h3>{_("Routing and fallback policy")}</h3><div class="chainv">{nodes}</div>'
            f'<div class="algo">{algo}</div></div></div>')


def fallback_words(count, deliberate, cfg: Config | None = None) -> tuple[str, str, str]:
    """(colour class, value, caption) of the "Fallback · 7 days" tile. `count` None = state.db could not be read."""
    if not any(reserves(cfg)):
        return "na", "—", _("no reserve model is set")
    text = _("forced switches to a paid provider") if reserves_stated(cfg) else _("times a reserve model had to answer")
    if deliberate and reserves_stated(cfg):
        text = _("forced · plus {n} deliberate paid runs outside the interactive sources").format(n=deliberate)
    return "warn" if count else "ok", "—" if count is None else str(count), text
