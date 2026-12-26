"""The usage Hermes has recorded, kept longer than Hermes keeps it.

Hermes deletes a conversation together with its tokens and money: when the owner deletes it, and by itself where
`sessions.auto_prune` is on. Before the pages are drawn, record() copies the counters of every conversation from state.db into
cache/dashboard-usage.db; the pages read both, and a conversation that state.db still has is taken from there
(common.usage_from(), common.sessions_from()). So the copy never adds to what Hermes has, and a chat that goes on does not
become a second one.

What is copied: when, which model and provider, how many requests and tokens, the price, the id and the title of the chat, the
names of the tools. Never a word of a conversation. Three things more: the days of the real bill, for the provider gives out only
the last thirty; which models were the reserves and when, which Hermes does not write down at all; and the times of the answers.
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .common import USAGE_FILE as FILE
from .common import active, bills, cache_dir, chain_steps, db_path, home, read_json, read_text_safe
from .config import current

SESSION = ("id", "source", "model", "started_at", "message_count", "tool_call_count", "input_tokens", "output_tokens", "cache_read_tokens",
           "reasoning_tokens", "api_call_count", "billing_provider", "billing_base_url", "estimated_cost_usd", "actual_cost_usd", "cost_status",
           "chat_id", "chat_type", "display_name")
USAGE_KEY = ("session_id", "model", "billing_provider", "billing_base_url", "billing_mode", "task")
USAGE = USAGE_KEY + ("api_call_count", "input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens", "estimated_cost_usd",
                     "actual_cost_usd", "cost_status", "first_seen", "last_seen")
# names of their own: SQLite looks for a table state.db does not have (an old Hermes) in the attached file as well
TABLES = (f"CREATE TABLE IF NOT EXISTS kept_sessions({', '.join(SESSION)}, PRIMARY KEY(id))",
          f"CREATE TABLE IF NOT EXISTS kept_usage({', '.join(USAGE)}, PRIMARY KEY({', '.join(USAGE_KEY)}))",
          "CREATE TABLE IF NOT EXISTS kept_tools(session_id, tool_name, day, calls, at, PRIMARY KEY(session_id, tool_name, day))",
          "CREATE TABLE IF NOT EXISTS kept_reserves(provider, host, model, name, billing, since, until)",
          "CREATE TABLE IF NOT EXISTS kept_meta(key PRIMARY KEY, value)",
          "CREATE TABLE IF NOT EXISTS kept_bills(bill, date, usd, PRIMARY KEY(bill, date))")
# The time is the key: Hermes copies an answer with its time when it shortens a chat or branches it, and the copy is the same answer
ANSWERS = "CREATE TABLE IF NOT EXISTS kept_answers(at REAL PRIMARY KEY) WITHOUT ROWID"


def record() -> None:
    """One transaction: a build that is killed leaves the history as it was. What has not changed is not written."""
    if not db_path().is_file():
        return
    path, chain = cache_dir() / FILE, _seen_chains()
    path.parent.mkdir(parents=True, exist_ok=True)
    _put_aside_if_damaged(path)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))            # it names the chats
    os.chmod(path, 0o600)                                               # also a file that was there with other rights
    with contextlib.closing(sqlite3.connect(path.absolute().as_uri(), uri=True, isolation_level=None)) as db:
        db.execute("ATTACH ? AS agent", (db_path().absolute().as_uri() + "?mode=ro",))
        db.execute("BEGIN IMMEDIATE")
        for table in TABLES:
            db.execute(table)
        _copy(db, "sessions", "kept_sessions", SESSION, _booked(db))
        if _columns(db, "session_model_usage"):
            _copy(db, "session_model_usage", "kept_usage", USAGE, "1", USAGE_KEY)
        _tools(db)
        _chain(db, chain)
        db.execute("COMMIT")
        try:                        # on its own, like the bills below: the money must not depend on it
            db.execute("BEGIN IMMEDIATE")
            _answers(db)
            db.execute("COMMIT")
        except sqlite3.Error as e:
            if db.in_transaction:       # another build may hold the file, and then nothing has begun
                db.execute("ROLLBACK")
            print(f"[usage-history] the days of the answers are not kept: {type(e).__name__}: {e}", file=sys.stderr)
        for name in bills():        # one that cannot be read must not take the conversations along
            try:
                db.execute("BEGIN IMMEDIATE")
                _bill(db, name)
                db.execute("COMMIT")
            except (ValueError, TypeError, AttributeError) as e:
                db.execute("ROLLBACK")
                print(f"[usage-history] the bill {Path(name).name} is not kept: {type(e).__name__}", file=sys.stderr)
    current().memo = {}


def _put_aside_if_damaged(path: Path) -> None:
    """A file that is broken in the middle opens and then fails every query, today and at every build to come. It is kept under
    another name, and the history begins anew with what Hermes still has."""
    if not path.is_file():
        return
    try:
        with contextlib.closing(sqlite3.connect(path.absolute().as_uri(), uri=True)) as db:
            found = db.execute("PRAGMA quick_check(1)").fetchone()[0]
    except sqlite3.OperationalError:            # busy, no right to write: nothing is known about the file
        raise
    except sqlite3.DatabaseError as e:
        found = str(e)
    if found == "ok":
        return
    stamp = time.strftime(".damaged-%Y%m%d-%H%M%S")
    for part in (path, path.with_name(path.name + "-journal")):         # a journal belongs to the file it was written for
        if part.exists():
            os.replace(part, part.with_name(part.name + stamp))
    print(f"[usage-history] {path.name} is damaged ({found[:80]}): put aside as {path.name + stamp}, a new one is started", file=sys.stderr)


def _columns(db, table: str) -> set:
    return {r[1] for r in db.execute(f"PRAGMA agent.table_info({table})")}


def _booked(db) -> str:
    """Conversations with a request to a model: the ones the agent only listened to are most of the table and no usage."""
    helpers = " OR id IN (SELECT session_id FROM agent.session_model_usage)" if _columns(db, "session_model_usage") else ""
    return active() + helpers


def _copy(db, table: str, to: str, columns: tuple, where: str, key: tuple = ()) -> None:
    there = _columns(db, table)
    # NULL never equals NULL in a key, and a row would be added at every build
    live = ", ".join((f"coalesce({c}, '')" if c in key else c) if c in there else ("''" if c in key else "NULL") for c in columns)
    db.execute(f"INSERT OR REPLACE INTO main.{to} SELECT {live} FROM agent.{table} WHERE {where} EXCEPT SELECT {', '.join(columns)} FROM main.{to}")
    if key:         # a row that was corrected under another key would count twice once the conversation is gone
        names = ", ".join(key)
        keys = ", ".join(f"coalesce({c}, '')" if c in there else "''" for c in key)
        db.execute(f"DELETE FROM main.{to} WHERE session_id IN (SELECT id FROM agent.sessions) "
                   f"AND ({names}) NOT IN (SELECT {keys} FROM agent.{table})")


def _tools(db) -> None:
    if not {"session_id", "tool_name", "timestamp"} <= _columns(db, "messages"):
        return
    # the day is UTC on purpose: with the zone of the owner another zone in the settings would count the calls twice
    db.execute("INSERT OR REPLACE INTO main.kept_tools SELECT session_id, tool_name, date(timestamp, 'unixepoch') day, count(*), min(timestamp) "
               "FROM agent.messages WHERE coalesce(tool_name, '') <> '' AND session_id IS NOT NULL AND timestamp IS NOT NULL "
               "GROUP BY session_id, tool_name, day EXCEPT SELECT * FROM main.kept_tools")


def answers(db, schema: str) -> str:
    """SQL for the times at which a model answered, "" where the journal does not have them. Hermes also writes down as the agent's
    what it has sent into a chat itself (gateway/mirror.py), with nothing of a model on it, and a hidden mark where an answer was
    stopped. In a journal without the reason an answer ended nothing tells these apart, and all are taken."""
    there = {r[1] for r in db.execute(f"PRAGMA {schema}.table_info(messages)")}
    if not {"role", "timestamp"} <= there:
        return ""
    where = f"role = 'assistant' AND typeof(timestamp) IN ('real', 'integer') AND timestamp BETWEEN 1 AND {time.time()}"
    if "finish_reason" in there:
        signs = [f"coalesce({c}, '') NOT IN ('', '[]')" for c in ("finish_reason", "tool_calls", "reasoning") if c in there]
        where += f" AND ({' OR '.join(signs)})"
    if "display_kind" in there:
        where += " AND coalesce(display_kind, '') <> 'hidden'"
    return f"SELECT DISTINCT timestamp at FROM {schema}.messages WHERE {where}"


def _answers(db) -> None:
    found = answers(db, "agent")
    if found:
        db.execute(ANSWERS)
        db.execute(f"INSERT OR IGNORE INTO main.kept_answers {found}")
        db.execute("INSERT OR IGNORE INTO main.kept_meta VALUES ('answers since', ?)", (time.time(),))


def _chain(db, seen: list) -> None:
    """Which models are the reserves, noted when that changes. A model that was one at the first note has been it since nobody
    knows when, 0; one that is replaced later was it until then."""
    known = db.execute("SELECT value FROM main.kept_meta WHERE key = 'chain since'").fetchone()
    noted = max(db.execute("SELECT max(max(since), coalesce(max(until), 0)) FROM main.kept_reserves").fetchone()[0] or 0, known[0] if known else 0)
    for at, steps in seen:
        if at <= noted:
            continue
        there = {tuple(r) for r in db.execute("SELECT provider, host, model FROM main.kept_reserves WHERE until IS NULL")}
        for key in there - set(steps):
            db.execute("UPDATE main.kept_reserves SET until = ? WHERE until IS NULL AND provider = ? AND host = ? AND model = ?", (at, *key))
        for key, step in steps.items():
            if key not in there:
                db.execute("INSERT INTO main.kept_reserves VALUES (?, ?, ?, ?, ?, ?, NULL)", (*key, step["name"], step["billing"], at if known else 0))
        if not known:
            known = (at,)
            db.execute("INSERT INTO main.kept_meta VALUES ('chain since', ?)", known)


def _seen_chains() -> list[tuple[float, dict]]:
    """[(when, {(provider, host, model): step})]: config.yaml as it is, and before it the good copies Hermes keeps of it, the last
    five (hermes_cli/config_backups.py)."""
    out = [(time.time(), read_text_safe(home() / "config.yaml"))]
    for p in (home() / "backups" / "config").glob("config.yaml.good.*"):
        try:
            out.append((time.mktime(time.strptime(p.name.rpartition(".")[2], "%Y%m%d-%H%M%S")), read_text_safe(p)))
        except (ValueError, OverflowError):         # named by somebody else
            continue
    return [(at, {(s["id"], s["host"], s["model"]): s for s in chain_steps(current(), text)}) for at, text in sorted(out) if text.strip()]


def bill_name(path: str) -> str:
    """What a file with a bill is called in the history: its place in the home of the agent, so that two do not share a name."""
    full = current().path_in_home(path)
    return full.relative_to(home()).as_posix() if home() in full.parents else full.as_posix()


def _bill(db, name: str) -> None:
    """Every day a bill covers, one without spending too: a day that is missing here is a day nobody has billed yet."""
    cost = read_json(current().path_in_home(name)) or {}
    days = {str(b.get("date")): float(b.get("usd") or 0) for b in cost.get("buckets") or []}
    if not days:
        return
    first, last = date.fromisoformat(min(days)), min(date.fromisoformat(str(cost.get("data_through"))), datetime.now(timezone.utc).date())
    for day in ((first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)):
        db.execute("INSERT INTO main.kept_bills VALUES (?, ?, ?) ON CONFLICT(bill, date) DO UPDATE SET usd = excluded.usd WHERE usd <> excluded.usd",
                   (bill_name(name), day, days.get(day, 0.0)))
