"""«Repeating tool failures» card — which tool keeps failing, and in what way.

The source is the text of tool results in state.db (`messages.content`), so what
leaves this module is deliberately poor: the tool's name, a kind from a closed
list, counts and times. No error text, path, command or argument gets out of it.

What a failure is, is decided the way Hermes decides it (agent/display.py
`_detect_tool_failure`, tools/results.py), with four differences:
  * terminal exit code 1 that Hermes itself explains (grep found nothing, diff found a
    difference) is an answer, not a failure;
  * exit code 130 / -2 is a person pressing stop;
  * `"error": null` next to a `message` is a success;
  * a terminal result that is a plain "Error executing tool …" text is a failure too.

The count is a lower bound. Compaction replaces old results by one-line stubs, and a
huge result is moved to a file: the outcome of such a call is no longer in the database.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta

from . import gen_usage
from .common import connect_ro, esc, tz
from .gen_memory_map import pl
from .i18n import _, date_fmt
from .strip import day_strip

DAY = 86400
WINDOW_DAYS = 14
MIN_COUNT, MIN_DAYS = 3, 2          # from here on it "repeats"
LOUD_COUNT, LOUD_DAYS = 5, 3        # from here on it belongs in the Needs-attention block
TOP_N = 10
UNIQUE_ID_LEN = 20                  # providers' random ids are longer; counters and Hermes' own hashes are not

# Breakages of the environment: they do not go away by themselves and do not depend on what was asked.
ENVIRONMENT = frozenset({"command_not_found", "no_access", "auth", "rate_limit", "timeout", "network", "killed"})

# These depend on what was asked, not on the tool: however often, they are the agent's daily work.
OF_THE_REQUEST = frozenset({"file_not_found", "bad_arguments"})

LABELS = {
    "command_not_found": "command not found", "no_access": "no access", "auth": "sign-in rejected",
    "rate_limit": "rate limit", "timeout": "timed out", "network": "network error",
    "killed": "process killed (possibly out of memory)", "file_not_found": "file not found",
    "bad_arguments": "wrong arguments", "other": "another error",
}


def _http(codes: str) -> str:
    """An HTTP status with a word next to it that says so: a bare number is anything."""
    return (rf"\b(?:https?(?:/[\d.]+)?|status|code|error|returned)\W{{0,3}}(?:(?:status|code|error)\W{{0,3}})?(?:{codes})\b"
            rf"|\b(?:{codes}) (?:client|server) error\b")


# The first match wins, so the more specific kind goes first: GitHub answers 403 to a rate limit,
# ssh says "Permission denied (publickey)", curl says "Connection timed out".
PATTERNS = [(kind, re.compile(rx, re.IGNORECASE)) for kind, rx in (
    ("rate_limit", r"\brate[\s_-]?limit|\btoo many requests\b|\bresource_exhausted\b|(?<!disk )\bquota exceeded\b|" + _http("429")),
    ("auth", r"\bunauthori[sz]ed\b|\bunauthenticated\b|\bnot (?:authenticated|logged in)\b|\bauthentication ?(?:failed|failure|required|error)\b"
             r"|\binvalid[ _](?:api[ _-]?key|(?:\w+ )?token|credentials|grant)\b|\b(?:bad|incorrect|wrong) (?:credentials|password)\b"
             r"|\b(?:token|credentials?|api[ _-]?key|password)\b[^.\n]{0,30}\b(?:expired|revoked)\b|\bexpired (?:token|credentials)\b"
             r"|\blogin required\b|\ba password is required\b|\bpermission denied \([a-z,-]*(?:publickey|password)|" + _http("401")),
    ("no_access", r"\bpermission[ _]denied\b|\baccess (?:is )?denied\b|\boperation not permitted\b|\bPermissionError\b|\bEACCES\b|\bEPERM\b"
                  r"|\bforbidden\b|\bread-only file system\b|\binsufficient (?:\w+ )?(?:permissions?|scopes?|privileges?)\b|" + _http("403")),
    ("command_not_found", r"\bcommand not found\b|\bsh: (?:line )?\d+: [^\n]{1,200}: not found\b|\bexecutable file not found\b"
                          r"|\bis not recognized as (?:an internal|the name|a name)\b"),
    ("timeout", r"\btimed[ -]?out\b|\bETIMEDOUT\b|\bdeadline exceeded\b|\bgateway time-?out\b|\b\w*Timeout(?:Error|Expired|Exception)\b"
                r"|\b(?:read|connect|pool|write) ?timeout\b|\btimeout (?:after|exceeded|expired|reached|waiting|of \d)|" + _http("408|504")),
    ("network", r"\bconnection (?:was )?(?:refused|reset|aborted|closed|error|failed|lost)\b|\bConnection\w*Error\b"
                r"|\bcould not resolve (?:host|proxy)|\bname or service not known\b|\bname resolution\b|\bgetaddrinfo\b"
                r"|\bnodename nor servname\b|\bno route to host\b|\bnetwork is (?:unreachable|down)\b|\bfailed to (?:connect|establish)\b"
                r"|\bcannot connect to\b|\bECONN(?:REFUSED|RESET|ABORTED)\b|\bENOTFOUND\b|\bEHOSTUNREACH\b|\bmax retries exceeded\b"
                r"|\bSSLError\b|\bcertificate verify failed\b|\bserver disconnected\b|\bremote end closed\b|\bfetch failed\b|\bnet::err_"
                r"|\bbad gateway\b|\bservice unavailable\b|\bMCP server [^\n]{1,80} (?:not connected|transport is down)\b|" + _http("502|503")),
    ("file_not_found", r"\bno such file\b|\bfile not found\b|\bpath not found\b|\bFileNotFoundError\b|\bENOENT\b"
                       r"|\bcannot find the (?:file|path)\b|\bcannot find path\b"
                       r"|\b(?:file|path|directory)\b[^\n]{0,200} (?:does not exist|doesn't exist|no longer exists)\b"),
    ("bad_arguments", r"\bmissing required\b|\brequired (?:arguments?|parameters?)\b|\binvalid (?:json|arguments?|parameters?|choice|option)\b"
                      r"|\b(?:unrecognized|unknown|unexpected|illegal|invalid) (?:command.line )?(?:options?|arguments?|parameters?|action|mode)\b"
                      r"|\bunexpected keyword argument\b|\bunknown tool\b|\bvalidation errors?\b|\bcould not find (?:a )?match\b"),
)]
# "path is required", "limit must be an integer": how the tools word it themselves. In the output
# of a command the same words are anybody's, so there they say nothing.
OWN_ARGUMENTS = re.compile(r"\b(?:is|are) required\b|\bmust (?:not )?be\b|\w required$", re.IGNORECASE)

# tools/results.py: a quoted "error"/"failed" key whose value is not empty
FAILURE_MARKER = re.compile(
    r'"(?:error|failed)"(?!\s*:\s*(?:null|false|0|""|\[\]|\{\})\s*(?:[,}\]]|$))', re.IGNORECASE)
WRAPPER = '<untrusted_tool_result source='     # around web, browser and MCP results
MULTIMODAL = "\x00json:"                       # a result with pictures: always a success
NOT_RUN = frozenset({"blocked", "pending_approval", "approval_required"})
_decoder = json.JSONDecoder()


def _kind(text: str, own_words: bool) -> str:
    if len(text) > 2000:
        text = text[:500] + "\n" + text[-1500:]
    for kind, rx in PATTERNS:
        if rx.search(text):
            return kind
    return "bad_arguments" if own_words and OWN_ARGUMENTS.search(text.strip()) else "other"


def _message(error) -> str:
    """The words of an `error` value, which is a string or an object in the providers' shape."""
    if isinstance(error, dict):
        return " ".join(f"{k} {error[k]}" for k in ("status", "code") if error.get(k)) + f' {error.get("message") or ""}'
    return str(error) if error else ""


def _shape_error(data: dict) -> str:
    """tools/results.py shape_failure_error(): a failed status, or a batch where every item failed."""
    if str(data.get("status", "")).lower() in ("failed", "error"):
        return _message(data.get("message")) or str(data["status"])
    items = data.get("results")
    if isinstance(items, list) and items and all(isinstance(i, dict) and i.get("error") for i in items):
        return _message(items[0]["error"])
    return ""


def _terminal(data: dict) -> tuple | None:
    code = data.get("exit_code")
    # the number is printed: anything else in this field would be somebody's text
    if not isinstance(code, int) or code in (0, 130, -2):
        return None
    meaning, error = data.get("exit_code_meaning"), _message(data.get("error"))
    if code == 1 and meaning:
        return None
    if code == 127:
        return "command_not_found", None
    if code == 126 and not error:
        return "no_access", None
    if code == 124:
        return "timeout", None
    if error:
        # exit code -1 with an error is the tool's own envelope: the command did not run at all
        kind = _kind(error, True)
        return ("network" if kind == "other" and data.get("status") == "degraded" else kind), None
    # -9 or 128 + signal. 128 itself is git's "fatal:", 255 is ssh's: those are ordinary exit codes.
    if isinstance(code, int) and (code < 0 or 128 < code < 160):
        return "killed", None
    if data.get("sudo_auth_failed"):
        return "auth", None
    kind = _kind(str(data.get("output") or "")[-1500:] + "\n" + str(meaning or ""), False)
    return ("exit_code", code) if kind == "other" else (kind, None)


def _by_error(data: dict) -> tuple | None:
    """Every tool but the terminal: judged by the top level of the result, never by what it has read."""
    error = _message(data.get("error"))
    if not error and data.get("success") is False:
        error = _message(data.get("message"))
    error = error or _shape_error(data)
    if not error:
        return None
    if re.match(r"\s*blocked:", error, re.IGNORECASE):
        return "other", None
    status = {429: "rate_limit", 401: "auth", 403: "no_access"}.get(
        next((data[k] for k in ("status", "status_code", "code") if isinstance(data.get(k), int)), None))
    kind = _kind(error, True)
    return (kind if kind in ENVIRONMENT else status or kind), None      # GitHub's 403 can be a rate limit


def _failure(tool: str, content) -> tuple | None:
    """(kind, exit code or None) of a failed result, None for one that shows no failure."""
    if tool == "skill_manage" or not isinstance(content, str) or content.startswith(MULTIMODAL):
        return None
    wrapped = content.startswith(WRAPPER)
    if wrapped:
        content = content.partition("\n\n")[2]
    content = content.lstrip()
    data = None
    if content.startswith("{"):
        try:
            # not loads(): Hermes appends notes after the JSON, on repeated failures above all
            data = _decoder.raw_decode(content)[0]
        except (ValueError, RecursionError):
            pass
    if data is None:
        # a stub left by compaction ("[terminal] ran …") or a pointer to a file: the outcome is not here
        if re.match(r"\[[A-Za-z]|<persisted-output>", content):
            return None
        # inside the wrapper this is somebody's page: `"error":` in its text is an example, not an outcome
        marker = FAILURE_MARKER.search(content[:600]) if content.startswith("{") or not wrapped else None
        if marker and marker.start() < 500:
            return _kind(content[marker.start():][:1500], True), None
        # and "Error handling in Python" is its title
        return (_kind(content, True), None) if content.startswith("Error") and not wrapped else None
    if data.get("guardrail_refusal") is True or data.get("declined") is True:
        return None
    failure = _terminal(data) if tool == "terminal" else _by_error(data)
    if data.get("user_summary") or (failure and str(data.get("status")) in NOT_RUN):
        # nobody approved it: the core calls it a failure, but nothing in the environment broke
        return "other", None
    return failure


def collect(now: float | None = None) -> list[dict] | None:
    """Failures that repeat, the most frequent first; None = could not be checked, [] = nothing repeats."""
    now = time.time() if now is None else now
    calls: dict = {}        # call -> [tool, time, failure]
    try:
        db = connect_ro()
        if db is None:
            return None
        try:
            # one broken byte in one result must not hide all the others
            db.text_factory = lambda b: b.decode("utf-8", "replace")
            cols = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
            if "content" not in cols:
                return None
            call_id = "tool_call_id" if "tool_call_id" in cols else "NULL"
            for rowid, session, cid, tool, ts, content in db.execute(
                    f"SELECT id, session_id, {call_id}, tool_name, timestamp, content FROM messages "
                    "WHERE role='tool' AND coalesce(tool_name,'') <> '' AND timestamp >= ? ORDER BY id",
                    (now - WINDOW_DAYS * DAY,)):
                # after compaction one call lives in several copies, also across sessions, and some
                # of them are stubs. A short id ("call_0") is a counter that starts anew in every session,
                # and with some providers in every turn; a copy keeps the time of its original.
                key = ((rowid,) if not cid else (cid,) if len(cid) >= UNIQUE_ID_LEN else
                       (session, cid, int(ts)))
                call = calls.setdefault((tool,) + key, [tool, ts, None])
                call[1] = min(call[1], ts)
                call[2] = call[2] or _failure(tool, content)
        finally:
            db.close()
    except sqlite3.Error:
        return None

    total: dict = {}
    groups: dict = {}
    for tool, ts, failure in calls.values():
        total[tool] = total.get(tool, 0) + 1
        if failure:
            groups.setdefault((tool,) + failure, []).append(ts)
    out = []
    # the window opens in the middle of a day, so it touches one date more than it has days
    today = datetime.fromtimestamp(now, tz()).date()
    dates = [today - timedelta(days=back) for back in range(WINDOW_DAYS, -1, -1)]
    for (tool, kind, code), times in groups.items():
        on = [datetime.fromtimestamp(t, tz()).date() for t in times]
        days = len(set(on))
        if len(times) < MIN_COUNT or days < MIN_DAYS:
            continue
        broken = ((kind in ENVIRONMENT and len(times) >= LOUD_COUNT)
                  or (kind not in OF_THE_REQUEST and len(times) * 2 >= total[tool]))
        out.append({"tool": tool, "kind": kind, "code": code, "count": len(times), "days": days,
                    "by_day": [(day, on.count(day)) for day in dates], "first": min(times), "last": max(times), "calls": total[tool],
                    "loud": broken and now - max(times) < LOUD_DAYS * DAY})
    return sorted(out, key=lambda r: (-r["count"], -r["last"], r["tool"]))


def kind_label(kind: str, code=None) -> str:
    return _("exit code {n}").format(n=code) if kind == "exit_code" else _(LABELS[kind])


def line(row: dict) -> str:
    """One sentence for the Needs-attention block, ready HTML."""
    first, last = (datetime.fromtimestamp(row[k], tz()).date() for k in ("first", "last"))
    return (f'<b>{esc(gen_usage.pretty_tool(row["tool"]))}</b>: {esc(kind_label(row["kind"], row["code"]))} — '
            + esc(pl(row["count"], _("{n} time|{n} times"))) + " "
            + esc(pl((last - first).days + 1, _("in {n} day|in {n} days"))))


def _by_day(row: dict) -> str:
    """Whether it is over or still going on, at a glance."""
    on = pl(row["days"], _("on {n} day|on {n} days"))
    return (day_strip([{"n": n, "bad": n, "title": f"{date_fmt(day)}: {n}"} for day, n in row["by_day"]], on)
            + f' <span class="pill {"p-part" if row["loud"] else "p-avail"}">{esc(on)}</span>')


def _share(count: int, calls: int) -> str:
    pct = round(count * 100 / calls)
    return "<1%" if pct < 1 else f"{pct if count == calls else min(pct, 99)}%"


def card(rows: list[dict] | None) -> str:
    head = f'<div class="card full" id="toolfail"><div class="uhead"><h3>{esc(_("Repeating tool failures"))}</h3>'
    if rows is None:
        return (head + f'<span class="pill p-part">{esc(_("no data"))}</span></div><div class="algo">'
                + esc(_("Tool failures could not be checked: state.db is missing, cannot be read or has no texts of tool results."))
                + '</div></div>')
    if not rows:
        body = f'<div class="algo">{esc(_("Nothing repeats over these 14 days."))}</div>'
    else:
        body = "".join(
            f'<tr><td title="{esc(r["tool"])}">{esc(gen_usage.pretty_tool(r["tool"]))}</td>'
            f'<td style="text-align:left">{esc(kind_label(r["kind"], r["code"]))}</td>'
            f'<td><b>{r["count"]}</b></td><td>{esc(_share(r["count"], r["calls"]))}</td>'
            f'<td class="muted">{date_fmt(datetime.fromtimestamp(r["last"], tz()), "%d.%m %H:%M")}</td>'
            f'<td style="white-space:nowrap">{_by_day(r)}</td></tr>'
            for r in rows[:TOP_N])
        if len(rows) > TOP_N:
            body += f'<tr><td class="muted" colspan="6">{esc(_("…{n} more").format(n=len(rows) - TOP_N))}</td></tr>'
        body = (f'<div class="tw"><table class="jtab"><tr><th>{esc(_("Tool"))}</th>'
                f'<th style="text-align:left">{esc(_("What goes wrong"))}</th><th>{esc(_("Times"))}</th>'
                f'<th>{esc(_("Share of its calls"))}</th><th>{esc(_("Last seen"))}</th><th>{esc(_("By day"))}</th></tr>{body}</table></div>')
    return (head + f'<span class="pill p-avail">{esc(_("14 days"))}</span></div>{body}'
            '<div class="algo" style="margin-top:12px">'
            + esc(_("A repeat is the same tool failing in the same way at least {n} times on at least {d} different days. This is a lower bound: the outcome of a result that was shortened or moved to a file is no longer in the database. The texts of the errors are not shown on purpose: they can hold paths and private data.").format(n=MIN_COUNT, d=MIN_DAYS))
            + '</div></div>')
