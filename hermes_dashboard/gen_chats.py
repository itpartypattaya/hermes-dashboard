"""«Requests by chat» card — who really uses the agent, exactly, from state.db.

Since Hermes 0.20 `sessions` carries chat_id / chat_type / display_name, so the
breakdown is exact over 30 days. Per-person attribution inside group chats is
not available (a session belongs to a thread, `user_id` is empty there), so it
is deliberately not drawn.
"""
from __future__ import annotations

import sqlite3

from .common import OWN_SOURCES, active, connect_ro, esc, fmt_tok, metrics, simple_bar, sql_str
from .config import current
from .i18n import _

PALETTE = ["var(--brand)", "var(--avail)", "var(--ok)", "var(--part)", "var(--brand-d)", "var(--ink3)"]
TOP_N = 8


def _nothing(why: str) -> str:
    return f'<div class="card"><div class="uhead"><h3>{esc(_("Requests by chat · 30 days"))}</h3></div><div class="algo">{esc(why)}</div></div>'


def last_month() -> list | None:
    """The chats of 30 days, the busiest first. None: there is no database. sqlite3.Error: it is from before Hermes 0.20."""
    db = connect_ro()
    if db is None:
        return None
    try:
        with db:
            return db.execute(
                "SELECT coalesce(chat_id,'') cid, coalesce(chat_type,'') ctype, "
                # the title of the newest session: SQLite takes a bare column from the row that gave max()
                "coalesce(display_name,'') dn, max(started_at + (coalesce(display_name,'') <> '') * 1e10), count(*) sess, "
                "coalesce(sum(api_call_count),0) calls, "
                "sum(coalesce(input_tokens,0)+coalesce(output_tokens,0)) tok "
                "FROM sessions WHERE source NOT IN ('cron'," + ",".join(map(sql_str, OWN_SOURCES)) + ") AND " + active() +
                " AND started_at>=strftime('%s','now','-30 days') "
                # by the chat, not by its title: a chat that was renamed is still one chat
                "GROUP BY cid, CASE WHEN coalesce(chat_id,'') = '' THEN source || coalesce(display_name,'') END ORDER BY calls DESC"
            ).fetchall()
    finally:
        db.close()


def build() -> str:
    try:
        rows = last_month()
    except sqlite3.Error:           # before Hermes 0.20 `sessions` had no chat columns
        return _nothing(_("This state.db does not say which chat a request came from; Hermes records it since version 0.20."))
    if rows is None:
        return ""
    if not rows:
        return _nothing(_("Nobody wrote to the agent through a messenger in the last 30 days."))
    names = current().get("chats.names", {}) or {}

    def label(r):
        base = names.get(r["cid"]) or r["dn"] or r["cid"] or _("no chat_id")
        return base + (" · " + _("DM") if r["ctype"] == "dm" else "")

    top, rest = rows[:TOP_N], rows[TOP_N:]
    cmax = max((r["calls"] for r in top), default=1) or 1
    bars = "".join(
        simple_bar(label(r), r["calls"], cmax, PALETTE[i % len(PALETTE)],
                   value_txt=f'{r["calls"]} · {r["sess"]} ' + _("sess."))
        for i, r in enumerate(top))
    if rest:
        bars += simple_bar(_("…{n} more chats").format(n=len(rest)), sum(r["calls"] for r in rest), cmax, "var(--ink3)")
    total_calls = sum(r["calls"] for r in rows)
    total_sess = sum(r["sess"] for r in rows)
    return (
        f'<div class="card"><div class="uhead"><h3>{_("Requests by chat · 30 days")}</h3>'
        f'<span class="pill p-ok">{_("state.db · exact")}</span></div>'
        + f'<div class="wideval">{bars}</div>'
        + f'<div class="cxpt" style="margin-top:13px">{_("Tokens · in+out · top 4")}</div>'
        + metrics([(label(r), fmt_tok(r["tok"])) for r in top[:4]])
        + f'<div class="algo" style="margin-top:12px">'
        + _("Model requests from chats over 30 days, by chat ({c} requests in {s} sessions with a model call). Counted by chat_id in state.db; sessions without a single model call (watching groups) are excluded. People inside groups are not distinguished — a session belongs to a thread.").format(c=total_calls, s=total_sess)
        + '</div></div>'
    )
