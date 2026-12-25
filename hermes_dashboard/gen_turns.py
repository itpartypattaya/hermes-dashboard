"""«Answers: problems and the most expensive»: how often the agent did not answer, and what the big answers cost.

Hermes keeps the outcome of every turn in state.db: `state_meta`, key `gateway.admission.result.v1.<id>`
(persistence/sqlite/conversation/_store/terminal.py). The text of the reply lies in the same JSON, so single
fields are taken out in SQL and the text never gets here. The outcome of a scheduled job has the same key and
is left out: jobs have cards of their own.

The record has two traps:
  * It has no time. `transcript_mark` of the admission is the highest messages.id when the turn began, so the
    first message above it dates the turn; a record from before the mark existed names the row of the question.
    Compaction copies old messages under new ids with their old times, but turns were admitted one after
    another: a time earlier than that of the previous turn is such a copy.
  * `input_tokens`, `cache_read_tokens` and `estimated_cost_usd` of the result are running totals of the agent
    object (agent/turn_usage.py): they grow from turn to turn and start again when the gateway builds a new
    agent. `usage` next to the result is the turn's own share (gateway/run_turn_runner.py), but it knows
    neither cache nor money. Total minus share is what the counter showed before the turn: zero means a new
    agent, so the totals are the turn's own; otherwise the previous turn of the conversation is subtracted.
"""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime

from .common import connect_ro, esc, fmt_tok, fmt_usd, is_paid_row, num, tz
from .config import current
from .gen_memory_map import pl
from .i18n import _, date_fmt

WINDOW_DAYS = 30
TOP_N = 5
REAL = ("failed", "limit", "cut")       # what went wrong; "interrupted" is somebody's decision

# How a turn ended (`turn_exit_reason`), where the flags of the result do not say it. These end without an
# answer, yet the core leaves `failed` unset and may even set `completed` (agent/turn_failure_copy.py, "advisory").
NO_ANSWER = frozenset({"empty_response_exhausted", "local_processing_error", "redirect_restart_limit_exceeded",
                       "rebuilt_restart_limit_exceeded", "compaction_handoff_not_actionable", "guardrail_halt"})
# The step limit alone: the advice card ties this number to `agent.max_turns`.
LIMITS = ("max_iterations_reached", "budget_exhausted")
# Only an owner who asks for one step (`hermes chat --max-turns 1`) gets this: the default is no limit at all.
ONE_STEP = "max_iterations_reached(1/1)"
# "interrupted_…(who)" names a stop no person made: watchdogs, timeouts, a lost lease. A restart of the gateway
# and a client that went away are not faults either.
SYSTEM_STOP = re.compile(r"interrupted_\w+\((?!gateway_shutdown\)|sse_)")

# Some reasons carry the text of an error in brackets: only those whose brackets are ours keep them.
_REASON = "json_extract(m.value,'$.result.turn_exit_reason')"
_SQL = f"""
WITH a AS (
  SELECT admission_id id, seq, target_session_id sid, owner_epoch epoch, generation, transcript_mark mark, NULL retired
    FROM session_admissions WHERE principal_id <> 'cron-owner'
  UNION ALL
  SELECT json_extract(value,'$.admission_id'), json_extract(value,'$.seq'), json_extract(value,'$.target_session_id'),
         json_extract(value,'$.owner_epoch'), json_extract(value,'$.generation'),
         json_extract(value,'$.transcript_mark'), json_extract(value,'$.retired_at')
    FROM state_meta WHERE key GLOB 'gateway.terminal_admission.v1.*'
     AND CASE WHEN json_valid(value) THEN json_extract(value,'$.principal_id') <> 'cron-owner' END
)
SELECT a.id, a.sid, a.epoch, a.generation, a.retired, s.source,
       (SELECT timestamp FROM messages WHERE id > coalesce(a.mark, json_extract(m.value,'$.result.persisted_turn.user_row_id') - 1)
         ORDER BY id LIMIT 1) ts,
       CASE WHEN {_REASON} GLOB 'max_iterations_reached(*' OR {_REASON} GLOB 'interrupted_*' THEN {_REASON}
            ELSE substr({_REASON}, 1, instr({_REASON} || '(', '(') - 1) END reason,
       {", ".join(f"json_extract(m.value,'$.result.{k}') {k}" for k in (
           "completed", "failed", "interrupted", "partial", "compression_exhausted", "silenced", "api_calls", "model",
           "provider", "input_tokens", "cache_read_tokens", "estimated_cost_usd", "cost_status"))},
       json_extract(m.value,'$.usage.input_tokens') own_in, json_extract(m.value,'$.usage.output_tokens') own_out
  FROM a JOIN state_meta m ON m.key = 'gateway.admission.result.v1.' || a.id LEFT JOIN sessions s ON s.id = a.sid
 WHERE CASE WHEN json_valid(m.value) THEN json_type(m.value,'$.result.cron_result') IS NULL END
 ORDER BY a.seq"""


def _problem(r) -> str | None:
    reason = r["reason"] or ""
    if r["silenced"] or reason == "notification_no_reply":
        return None
    if r["interrupted"]:
        return "failed" if SYSTEM_STOP.match(reason) else "interrupted"
    if r["partial"] or r["compression_exhausted"] or reason == "partial_stream_recovery":
        return "cut"
    if reason == ONE_STEP:
        return "failed" if r["failed"] else None
    if reason.startswith(LIMITS):
        return "limit"
    return "failed" if r["failed"] or r["completed"] == 0 or reason in NO_ANSWER else None


def _own_cost(r, prev) -> tuple | None:
    """(fresh input, money or None) of this turn alone; None when its share of the totals cannot be told."""
    total, cache, usd = r["input_tokens"], r["cache_read_tokens"], r["estimated_cost_usd"]
    if None in (total, cache, r["own_in"], r["own_out"]):
        return None
    before = total - r["own_in"]
    # the Codex app-server runtime names no exit reason and reports cache and money per turn; so does a
    # failure of any other, but its totals are running ones
    if before and (r["reason"] or not r["completed"]):
        # The counter may have moved on between two turns (keeping the cache warm), but never back.
        if prev is None or prev["cache_read_tokens"] is None or before < prev["input_tokens"]:
            return None
        cache -= prev["cache_read_tokens"]
        total -= prev["input_tokens"]
        usd = None if usd is None or prev["estimated_cost_usd"] is None else usd - prev["estimated_cost_usd"]
        fresh = total - cache
    else:
        fresh = r["own_in"] - cache
    if not 0 <= fresh <= r["own_in"]:
        return None
    return fresh, usd if usd is not None and usd >= 0 else None


def collect(now: float | None = None) -> dict | None:
    """None = could not be checked, which is also what a core without these tables gives."""
    now = time.time() if now is None else now
    try:
        db = connect_ro()
        if db is None:
            return None
        try:
            found = db.execute(_SQL).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return None

    out = {"turns": 0, "since": None, "days": WINDOW_DAYS, "problems": dict.fromkeys(("failed", "limit", "interrupted", "cut"), 0),
           "last": None, "top": []}
    clock, seen, previous = None, set(), {}
    for r in found:
        # messages sent while the agent was busy are answered together, and each keeps a copy of the outcome
        turn = (r["sid"], r["epoch"], r["generation"]) if r["generation"] is not None else r["id"]
        if turn in seen:
            continue
        seen.add(turn)
        # nothing was written after this turn began: it is later than everything that was
        clock = max((t for t in (clock, r["ts"]) if t is not None), default=None)
        prev = previous.get(r["sid"])
        if r["input_tokens"] is not None:
            previous[r["sid"]] = r
        kind = _problem(r)
        # a command or a notice of the gateway: the agent was not asked anything
        if r["reason"] is None and r["api_calls"] is None and not kind:
            continue
        # the messages of a deleted chat are gone and the next one may be much later, the deletion is not
        at = clock if clock is None or r["retired"] is None else min(clock, r["retired"])
        if at is None or at < now - WINDOW_DAYS * 86400:
            continue
        out["turns"] += 1
        out["since"] = at if out["since"] is None else min(out["since"], at)
        if kind:
            out["problems"][kind] += 1
            if kind in REAL and (out["last"] is None or at >= out["last"]["at"]):
                out["last"] = {"kind": kind, "at": at}
        own = _own_cost(r, prev)
        if own and own[0] + r["own_out"]:
            paid = r["cost_status"] == "estimated" and is_paid_row(r["provider"], r["model"])
            out["top"].append({"at": at, "source": r["source"] or "", "model": r["model"] or "", "provider": r["provider"] or "",
                               "calls": r["api_calls"] or 0, "in_tok": own[0], "out_tok": r["own_out"],
                               "cache": r["own_in"] - own[0], "usd": own[1] if paid else None})
    # Without the cache, like the average answer on this page: with it, the longest chat would win every time.
    out["top"] = sorted(out["top"], key=lambda t: (-(t["in_tok"] + t["out_tok"]), -t["at"]))[:TOP_N]
    return out


def _when(at: float, fmt: str = "%d.%m %H:%M") -> str:
    return date_fmt(datetime.fromtimestamp(at, tz()), fmt)


def card(data: dict | None) -> str:
    head = f'<div class="card full" id="answers"><div class="uhead"><h3>{_("Answers: problems and the most expensive")}</h3>'
    if data is None:
        return (head + f'<span class="pill p-part">{_("no data")}</span></div><div class="algo">'
                + _("The answers could not be checked: state.db is missing or cannot be read, or this version of Hermes does not keep there how an answer ended.")
                + '</div></div>')
    if not data["turns"]:
        return (head + f'<span class="pill p-avail">{_("30 days")}</span></div><div class="algo">'
                + _("The agent has not answered anybody in 30 days.") + '</div></div>')
    n = data["problems"]
    bad = sum(n[k] for k in REAL)
    pill = (pl(bad, _("{n} problem|{n} problems")) + " " + pl(data["turns"], _("in {n} answer|in {n} answers")) if bad
            else pl(data["turns"], _("no problems in {n} answer|no problems in {n} answers")))
    names = {"failed": _("Did not answer"), "limit": _("Hit the limit"), "cut": _("Broke off"), "interrupted": _("Stopped")}
    subs = {"failed": _("an error, an empty reply or going round in circles"), "limit": _("the task took more steps than allowed"),
            "cut": _("the reply or the chat did not fit, or the connection was lost"),
            "interrupted": _("by a person or a restart, not a fault")}
    cells = "".join(f'<div class="um"><div class="uml">{esc(names[k])}</div><div class="umv">{num(n[k])}</div>'
                    f'<div class="ubp">{esc(subs[k])}</div></div>' for k in (*REAL, "interrupted"))
    body = f'<div class="umrow">{cells}</div>'
    if data["last"]:
        body += ('<div class="algo" style="margin-top:12px">'
                 + _("The latest problem: <b>{t}</b>, {k}.").format(t=_when(data["last"]["at"]), k=esc(names[data["last"]["kind"]].lower()))
                 + '</div>')
    labels = current().get("sources", {})
    rows = "".join(
        f'<tr><td>{_when(t["at"])}</td><td><b>{fmt_tok(t["in_tok"] + t["out_tok"])}</b>'
        + (f'<span class="sm">≈{fmt_usd(t["usd"])}</span>' if t["usd"] is not None else "")
        + f'</td><td>{esc(_(str(labels.get(t["source"], t["source"]))) or _("deleted chat"))}</td><td>{esc(t["model"] or "—")}</td>'
          f'<td>{num(t["calls"])}</td><td class="muted">{fmt_tok(t["cache"])}</td></tr>' for t in data["top"])
    if rows:
        titles = (_("When"), _("Tokens"), _("Where"), _("Model"), _("Requests"), _("From cache"))
        body += (f'<div class="tw" style="margin-top:15px"><table class="jtab"><tr>{"".join(f"<th>{esc(t)}</th>" for t in titles)}</tr>'
                 f'{rows}</table></div>')
    notes = [_("Counted from {d}, at most 30 days back.").format(d=_when(data["since"], "%d.%m.%Y")),
             _("Scheduled jobs are not here, they are on the Automation tab. The answers of a deleted chat disappear a week after it.")]
    if rows:
        notes += [_("Tokens are what the model read anew and wrote for one answer. What it took from the cache costs far less and stands apart."),
                  _("Money is an estimate and is shown only for a model you pay for by usage."),
                  _("An answer whose own share of the chat's running total cannot be told is not in the table.")]
    return (head + f'<span class="pill {"p-part" if bad else "p-ok"}">{esc(pill)}</span></div>{body}'
            f'<div class="algo" style="margin-top:12px">{" ".join(notes)}</div></div>')
