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

from .common import (active, connect_ro, esc, home, is_paid_row, paid, paid_label, parse_ts, primary_id,
                     read_text_safe, src_in, tz, usage_from)
from .config import current
from .i18n import _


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
        return (("cooldown", datetime.fromtimestamp(reset, tz()).strftime("%d.%m %H:%M"), reset)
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
    entries = [e for e in (d.get("credential_pool", {}) or {}).get(primary_id(), []) or [] if isinstance(e, dict)]
    problems = [_entry_problem(e) for e in entries]
    if not problems or None in problems:
        return None
    return min(problems, key=lambda p: (p[0] != "cooldown", p[2]))[:2]


def _latest_row(cols: str):
    db = connect_ro()
    if db is None:
        return None
    try:
        with db:
            return db.execute(
                f"SELECT {cols} FROM {usage_from(helpers=False)} WHERE {_src_in()} "
                "AND last_seen >= strftime('%s','now','-6 hours') ORDER BY last_seen DESC LIMIT 1"
            ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        db.close()


def latest_paid_session():
    row = _latest_row("model, billing_provider, last_seen, (" + paid() + ") p")
    if not row or not row["p"]:
        return None
    return row["model"], row["billing_provider"], datetime.fromtimestamp(float(row["last_seen"]), tz()).strftime("%d.%m %H:%M")


def build() -> str:
    prim = str(current().get("providers.primary.label", "primary"))
    first = current().get("providers.paid", [{}])
    first_label = str((first[0] if first else {}).get("label", "") or _("paid fallback"))
    problem = primary_credential_problem()
    if problem is not None:
        kind, detail = problem
        if kind == "rejected":
            why = " " + _("Provider says: <b>{r}</b>.").format(r=esc(detail)) if detail else ""
            return _wrap(_("⛔ <b>The {p} credential was rejected.</b> It will not recover on its "
                           "own — sign in again; until then every answer is billed to the paid "
                           "fallback ({f}).").format(p=esc(prim), f=esc(first_label)) + why)
        reset_txt = " " + _("{p} recovery ~<b>{t}</b>.").format(p=prim, t=esc(detail)) if detail else ""
        return _wrap(_("⚠️ <b>A paid model is answering.</b> {p} is unavailable (quota/limit) — answers go through the paid fallback ({f}).").format(p=esc(prim), f=esc(first_label)) + reset_txt)
    latest = latest_paid_session()
    if latest:
        model, prov, when = latest
        return _wrap(_("⚠️ <b>The last answer came from a paid model</b> ({m}, {w}). {p} was temporarily unavailable; check whether the primary provider is back.").format(
            m=esc(paid_label(prov, model)), w=esc(when), p=esc(prim)))
    return ""


def _wrap(msg: str) -> str:
    return f'<div class="paidbanner"><span class="pb-dot"></span><span class="pb-txt">{msg}</span></div>'


def state() -> dict:
    """Routing chain state for the Overview highlight (must agree with the banner).

    active: 'primary' | <paid provider id> | 'free' | '' (nobody can); primary: ok | cooldown | rejected
    """
    problem = primary_credential_problem()
    row = _latest_row("billing_provider, model")
    active_key = "primary"
    if row:
        prov, model = row["billing_provider"] or "", row["model"] or ""
        if prov and prov != primary_id():
            active_key = prov if is_paid_row(prov, model) else "free"
    if problem and active_key == "primary":
        first = current().get("providers.paid", [])
        active_key = first[0]["id"] if first else ""
    kind, detail = problem or ("ok", "")
    return {"active": active_key, "primary": kind, "reset": detail if kind == "cooldown" else ""}
