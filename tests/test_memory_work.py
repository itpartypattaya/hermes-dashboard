"""Do the memory plugins work, and is the Memory view true for whatever this agent remembers with.

Stores, ledgers and state files are written the way holographic 0.60, hermes-dreaming 3.17 and Hermes 1.1.1 write
them. The facts are invented, and one of them says SECRET: no page and no log may ever show it.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import build, gen_attention, gen_connectors, gen_memory, gen_memory_work, i18n  # noqa: E402

# facts of the first versions and of the provider that shipped with the core: nothing else was in the file
OLD_FACTS = """CREATE TABLE facts (fact_id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL UNIQUE,
  category TEXT DEFAULT 'general', tags TEXT DEFAULT '', trust_score REAL DEFAULT 0.5, retrieval_count INTEGER DEFAULT 0,
  helpful_count INTEGER DEFAULT 0, unhelpful_count INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, hrr_vector BLOB);"""
STORE = OLD_FACTS + """
CREATE TABLE fact_versions (version_id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER NOT NULL, seq INTEGER NOT NULL,
  content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'current', recorded_at TEXT NOT NULL, recorded_on TEXT NOT NULL,
  closed_at TEXT, UNIQUE (fact_id, seq));
CREATE TABLE forgotten (fact_id INTEGER PRIMARY KEY, forgotten_at TEXT NOT NULL, digests TEXT NOT NULL);
CREATE TABLE fact_confirmations (fact_id INTEGER NOT NULL, confirmed_at TEXT NOT NULL, session_id TEXT, user_id TEXT, via TEXT);
CREATE TABLE fact_merges (from_fact_id INTEGER PRIMARY KEY, into_fact_id INTEGER NOT NULL, into_version_id INTEGER NOT NULL,
  merged_at TEXT NOT NULL);
CREATE TABLE fact_embeddings (fact_id INTEGER PRIMARY KEY, model TEXT NOT NULL, text_hash TEXT NOT NULL, vector BLOB NOT NULL,
  revision TEXT NOT NULL DEFAULT '', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);"""
JOURNAL = """CREATE TABLE memory_attempts (attempt_id TEXT PRIMARY KEY, created_at REAL NOT NULL, kind TEXT NOT NULL,
  session_key TEXT NOT NULL, stages TEXT NOT NULL, emitted TEXT NOT NULL, trace_status TEXT NOT NULL);"""
BRIDGE = """CREATE TABLE bridge_receipts (op_id TEXT PRIMARY KEY, pair TEXT NOT NULL, kind TEXT NOT NULL, result TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE bridge_batches (batch_id TEXT PRIMARY KEY, pair TEXT NOT NULL, purpose TEXT NOT NULL, items TEXT NOT NULL,
  shown_at TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open');
CREATE TABLE bridge_approvals (pair TEXT NOT NULL, fact_id INTEGER NOT NULL, fingerprint TEXT NOT NULL, batch_id TEXT,
  decision TEXT NOT NULL, decided_at TEXT NOT NULL, decided_by TEXT NOT NULL, PRIMARY KEY (pair, fact_id, fingerprint, decision));"""
LEDGER = """CREATE TABLE executions (id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, status TEXT NOT NULL, claimed_at TEXT NOT NULL,
  error TEXT, delivery_outcome TEXT, scheduled_instant TEXT);"""
SECRET = "SECRET the safe opens with the third key"


class MemoryCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.sql("ALTER TABLE messages ADD COLUMN content TEXT")

    def config(self, memory: str = "", plugins: str = "") -> None:
        block = f"plugins:\n  hermes-memory-store:\n{plugins}" if plugins else ""
        (self.home / "config.yaml").write_text(f"model:\n  default: gpt-test\nmemory:\n{memory or '  nudge_interval: 10'}\n{block}", encoding="utf-8")

    def utc(self, ago: float) -> str:
        return datetime.fromtimestamp(self.now - ago, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def store(self, *extra, path="memory_store.db", schema=STORE, facts=()):
        """`facts`: (id, learnt so long ago, how often it was handed out)."""
        target = self.home / path
        target.parent.mkdir(exist_ok=True)
        db = sqlite3.connect(target)
        db.executescript(schema)
        for fid, ago, used in facts:
            db.execute("INSERT INTO facts(fact_id, content, retrieval_count, created_at) VALUES (?,?,?,?)", (fid, f"{SECRET} {fid}", used, self.utc(ago)))
            if "fact_versions" in schema:
                db.execute("INSERT INTO fact_versions(fact_id, seq, content, recorded_at, recorded_on) VALUES (?,1,?,?,'-')", (fid, f"{SECRET} {fid}", self.utc(ago)))
        for sql, args in extra:
            db.execute(sql, args)
        db.commit()
        db.close()

    def calls(self, tool: str, *agos: float) -> None:
        self.sql(*(("INSERT INTO messages(session_id, role, tool_name, timestamp) VALUES ('s','tool',?,?)", (tool, self.now - a)) for a in agos))

    def data(self) -> dict:
        return gen_memory_work.collect(self.cfg)

    def card(self) -> str:
        return text(gen_memory_work.card(self.data()))

    def rows(self) -> list[str]:
        return [text(r["html"]) for r in gen_memory_work.problems(self.data(), self.now)]

    def view(self) -> str:
        k = {"MSGS": 10, "MEMCALLS": 1, "FACTS": gen_memory.facts_total(self.cfg)}
        return build.view_memory(self.cfg, k, build.memory_facts(self.cfg), {}, {"sync_at": "03:00", "memwork": gen_memory_work.card(self.data())})


class HolographicTests(MemoryCase):
    def setUp(self):
        super().setUp()
        self.config("  provider: holographic")

    def tile(self, name: str) -> str:
        """The value of one number of the card."""
        html = gen_memory_work.card(self.data())
        return text(html.split(f'<div class="uml">{name}</div>', 1)[1].split("</div>", 1)[0])

    def test_a_week_and_a_month_of_work(self):
        self.store(("UPDATE fact_versions SET status='changed', closed_at=? WHERE fact_id=1", (self.utc(DAY),)),
                   ("INSERT INTO fact_versions(fact_id, seq, content, recorded_at, recorded_on) VALUES (1,2,?,?,'-')", (SECRET, self.utc(DAY))),
                   # ended: no new version, the last one is closed
                   ("INSERT INTO fact_versions(fact_id, seq, content, status, recorded_at, recorded_on, closed_at) VALUES (9,1,?,'ended',?,'-',?)",
                    (SECRET, self.utc(90 * DAY), self.utc(20 * DAY))),
                   ("INSERT INTO forgotten VALUES (7,?,'[]')", (self.utc(3 * DAY),)),
                   ("INSERT INTO fact_merges VALUES (6,1,1,?)", (self.utc(10 * DAY),)),
                   ("INSERT INTO fact_confirmations VALUES (1,?,'s','u','tool')", (self.utc(2 * HOUR),)),
                   facts=[(1, 40 * DAY, 3), (2, 20 * DAY, 0), (3, 2 * DAY, 1), (4, HOUR, 0)])
        self.assertEqual([self.tile(n) for n in ("Facts now", "Learnt", "Changed or ended", "Confirmed by people", "Merged as repeats", "Forgotten", "Never came in useful")],
                         ["4", "2 / 3", "1 / 2", "1 / 1", "0 / 1", "1 / 1", "2"])

    def test_an_old_plugin_is_not_said_to_have_done_nothing(self):
        """The provider that shipped with the core keeps no history: a dash, never "0 forgotten"."""
        self.store(schema=OLD_FACTS, facts=[(1, 2 * DAY, 1)])
        self.assertEqual(self.tile("Learnt"), "1 / 1")
        self.assertEqual((self.tile("Changed or ended"), self.tile("Forgotten")), ("—", "—"))
        self.assertIn("this version of the plugin does not record it", self.card())

    def test_a_day_is_the_owners_day(self):
        """The store writes UTC. A fact learnt at 01:00 by the owner's clock belongs to that day, not to the one before."""
        self.use({"timezone": {"offset_hours": 7}})
        zone = timezone(timedelta(hours=7))
        night = datetime.fromtimestamp(self.now - 2 * DAY, zone).replace(hour=1, minute=0)
        stamp = night.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.store(("UPDATE fact_versions SET recorded_at=? WHERE fact_id=1", (stamp,)), facts=[(1, 0, 0), (2, 12 * DAY, 0)])
        self.assertIn(f"{night:%d.%m}: 1 new fact", gen_memory_work.card(self.data()))

    def test_a_build_across_midnight(self):
        """One moment for the whole card: the day of the strip is the day the build began."""
        end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() - 1
        self.now = end
        self.store(facts=[(1, HOUR, 0), (2, 20 * DAY, 0)])
        with mock.patch("hermes_dashboard.gen_memory_work.time.time", return_value=end):
            last = self.data()["holo"]["learnt_days"][-1]
        self.assertEqual((last["n"], last["day"]), (1, datetime.fromtimestamp(end, timezone.utc).date()))

    def test_a_silent_journal_is_not_an_idle_memory(self):
        """The recall journal is off by default. The card counts the agent's calls and says what it does not see."""
        self.store(facts=[(1, DAY, 5)])
        self.calls("fact_store", HOUR, HOUR, 8 * DAY)          # the same moment twice: a copy left by compaction
        self.calls("fact_feedback", 2 * DAY)
        self.assertEqual(self.tile("The agent's calls to it"), "2 / 3")
        self.assertIn("What the plugin recalls by itself before a reply is not recorded: to see it, set experience: on", self.card())
        self.assertIn("30 days: 2 to look up or write, 1 to rate", self.card())

    def test_the_rows_of_a_journal_switched_off_are_not_todays_use(self):
        """Its rows stay up to 30 days: "used 0 times this week" would be said about a memory that works."""
        self.store(("INSERT INTO memory_attempts VALUES ('a',?,'prefetch','k','[]','[]','ok')", (self.now - 12 * DAY,)),
                   schema=STORE + JOURNAL, facts=[(1, DAY, 5)])
        self.calls("fact_store", HOUR)
        self.assertEqual(self.tile("The agent's calls to it"), "1 / 1")
        self.assertIn("set experience: on", self.card())
        self.assertNotIn("Memory used", self.card())

    def test_a_fact_older_than_the_history_was_not_learnt_yesterday(self):
        """The plugin writes the first version of an old fact when it first opens the store, dated by the last edit
        of the fact (history.py, _reconcile_history): the row of the fact alone knows when it was learnt."""
        self.store(("UPDATE fact_versions SET recorded_at=? WHERE fact_id=1", (self.utc(DAY),)),
                   # ended, so it has no row in `facts` any more: its first version is all there is
                   ("INSERT INTO fact_versions(fact_id, seq, content, status, recorded_at, recorded_on, closed_at) VALUES (9,1,?,'ended',?,'-',?)",
                    (SECRET, self.utc(2 * DAY), self.utc(HOUR))),
                   facts=[(1, 200 * DAY, 3), (2, 10 * DAY, 0)])
        self.assertEqual(self.tile("Learnt"), "1 / 2")

    def test_the_journal_counts_uses_and_tells_where_it_begins(self):
        self.config("  provider: holographic", "    experience: on\n")
        self.store(*[("INSERT INTO memory_attempts VALUES (?,?,?,'k','[]','[]','ok')", (str(i), self.now - ago, kind))
                     for i, (ago, kind) in enumerate([(HOUR, "prefetch"), (2 * HOUR, "prefetch"), (3 * DAY, "search")])],
                   schema=STORE + JOURNAL, facts=[(1, 60 * DAY, 5)])
        self.assertEqual(self.tile("Memory used"), "3 / 3")
        self.assertIn("2 by itself before a reply, 1 by a search of the agent", self.card())
        days = self.data()["holo"]["used"]["days"]
        self.assertIsNone(days[0], "before the first row of the journal nobody knows")
        self.assertEqual(sum(d["n"] for d in days if d), 3)

    def test_search_by_meaning_covers_a_part(self):
        self.config("  provider: holographic", "    embeddings: on\n")
        vector = "INSERT INTO fact_embeddings(fact_id, model, text_hash, vector, created_at) VALUES (?,?,'h',?,?)"
        self.store((vector, (1, "new", b"\1\1", self.utc(HOUR))), (vector, (2, "new", b"", self.utc(HOUR))),
                   (vector, (3, "old", b"\1\1", self.utc(30 * DAY))), facts=[(n, DAY, 1) for n in (1, 2, 3, 4)])
        self.assertIn("covers 1 of 4 facts", self.card(), "a refused text and a vector of the former model do not count")
        self.config("  provider: holographic")
        self.assertNotIn("Search by meaning", self.card())

    def test_the_bridge(self):
        say = "INSERT INTO bridge_approvals VALUES ('p',?,?,'b','send',?,'local')"
        self.store(("INSERT INTO bridge_receipts VALUES ('o','p','add','added',?)", (self.utc(3 * HOUR),)),
                   (say, (1, "f", self.utc(DAY))), (say, (1, "g", self.utc(HOUR))),
                   ("INSERT INTO bridge_batches VALUES ('b1','p','send',?,?,'open')", ('[[1,"a:1","f"],[2,"a:2","f"]]', self.utc(9 * DAY))),
                   ("INSERT INTO bridge_batches VALUES ('b0','p','send','[[1,\"a:3\",\"f\"]]',?,'expired')", (self.utc(20 * DAY),)),
                   schema=STORE + BRIDGE, facts=[(1, DAY, 1)])
        self.store(path="holographic-bridge/p.db", schema=STORE + BRIDGE, facts=[(1, DAY, 1), (2, DAY, 1)])
        card = self.card()
        for said in ("received: 2", "approved for sending: 1", "waiting for your approval: 2"):
            self.assertIn(said, card)
        self.assertEqual(self.tile("Facts now"), "1", "what came from the other side is no part of this store")
        self.assertIn("2 facts wait for you to allow", self.rows()[0])

    def test_a_store_of_ones_own_choice(self):
        self.config("  provider: holographic", '    db_path: "$HERMES_HOME/data/facts.db"\n')
        self.store(path="data/facts.db", facts=[(1, DAY, 1), (2, DAY, 1)])
        self.store(facts=[(n, DAY, 1) for n in range(1, 6)])   # the default file stayed from before
        self.assertEqual(self.tile("Facts now"), "2")
        self.assertEqual(gen_memory.facts_total(self.cfg), 2)
        self.assertIn("facts.db · 2", text(self.view()))

    def test_separate_stores_are_never_added_up_silently(self):
        self.config("  provider: holographic", "    scope: user\n")
        self.store(facts=[(1, DAY, 1)])                       # the common file: with a scope nobody reads it
        self.store(path="holographic-users/telegram-100.db", facts=[(1, DAY, 1), (2, DAY, 0)])
        self.store(path="holographic-users/telegram-200.db", facts=[(1, DAY, 0)])
        self.assertIn("2 separate stores, one per person — the numbers below are their sum", self.card())
        self.assertEqual(self.tile("Facts now"), "3")
        self.assertIn("in 2 separate stores, one per person", text(self.view()))
        self.assertNotIn("telegram", self.view(), "the name of the file holds the id of a person")

    def test_a_damaged_store_among_separate_ones(self):
        """One person's store is damaged: that is no "busy", and memory_store.db has nothing to do with it."""
        self.config("  provider: holographic", "    scope: user\n")
        folder = self.home / "holographic-users"
        self.store(path="holographic-users/telegram-100.db", facts=[(1, DAY, 1)])
        (folder / "telegram-200.db").write_bytes(b"\xff" * 300)
        for alone in (False, True):
            if alone:
                (folder / "telegram-100.db").unlink()
            data = self.data()
            self.assertEqual(gen_memory_work.unchecked(data), [])
            self.assertFalse(gen_memory_work.known(data))
            self.assertEqual(len(self.rows()), 1)
            page = self.rows()[0] + self.view()
            self.assertIn("holographic-users", page)
            self.assertNotIn("memory_store.db", page)
            self.assertNotIn("telegram", page)

    def test_a_store_that_is_not_there(self):
        """Holographic is on and there is no file: no "0 facts", and the owner is told."""
        self.assertIn("is not there", self.rows()[0])
        self.assertFalse(gen_memory_work.known(self.data()))
        self.assertIsNone(gen_memory.facts_total(self.cfg))
        self.assertNotIn("Facts now", self.card())
        self.assertIn('Holographic</div><div class="v">—', self.view())

    def test_a_store_that_cannot_be_read(self):
        for dirty in (b"", b"SQLite format 3\0" + b"\xff" * 300, SECRET.encode() * 40):
            (self.home / "memory_store.db").write_bytes(dirty)
            self.assertIn("cannot be read", self.rows()[0])
            self.assertIn("not working", self.card())
            self.assertNotIn("SECRET", self.view())

    def test_a_busy_store_is_not_a_damaged_one(self):
        self.store(facts=[(1, DAY, 1)])
        with mock.patch.object(gen_memory_work, "open_store", side_effect=sqlite3.OperationalError("database is locked")):
            data = self.data()
        self.assertEqual(gen_memory_work.problems(data, self.now), [])
        self.assertEqual(gen_memory_work.unchecked(data), ["the store of facts (it was busy)"])
        self.assertFalse(gen_memory_work.known(data))

    def test_no_fact_reaches_the_page(self):
        self.store(facts=[(1, DAY, 1)])
        self.assertNotIn("SECRET", self.view())
        self.assertNotIn(str(self.home), self.view())
        self.assertTrue(gen_memory_work.known(self.data()))

    def test_the_way_to_the_facts(self):
        self.store(facts=[(1, DAY, 1)])
        self.assertIn("views.memory_map", self.card())
        self.assertNotIn("#mmap", self.view())
        self.use({"views": {"memory_map": True}})
        self.assertIn('href="#mmap"', gen_memory_work.card(self.data()))
        self.assertNotIn("views.memory_map", self.card())


class DreamingTests(MemoryCase):
    """The night by the marks it leaves: the job, the ledger, dream.json, the diary, the prompt of the session."""

    def setUp(self):
        super().setUp()
        self.config("  provider: holographic")
        self.store(facts=[(1, DAY, 1)])
        skill = self.home / "plugins" / "hermes-dreaming" / "skills" / "dreaming" / "scripts"
        skill.mkdir(parents=True)
        (skill / "dream.py").write_text("raise SystemExit('the dashboard must not run it')", encoding="utf-8")
        (self.home / "plugins" / "hermes-dreaming" / "plugin.json").write_text('{"name": "hermes-dreaming", "version": "3.17.6"}', encoding="utf-8")
        self.night()

    def job(self, **kw):
        return {"id": "n1", "name": "Memory review", "enabled": True, "state": "scheduled", "script": "dream-precheck.py",
                "schedule": {"kind": "cron", "expr": "0 3 * * *"}, "last_status": "ok", "last_run_at": self.iso(5 * HOUR),
                "next_run_at": self.iso(-19 * HOUR), **kw}

    def night(self, ago=5 * HOUR, job=None, **stats):
        """A night that worked: dream.json as the pass writes it, and the job after it."""
        self.jobs(self.job(**(job or {})))
        self.report(ago, **stats)

    def report(self, ago, **stats):
        made = datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat(timespec="seconds")
        (self.home / "cache" / "dream.json").write_text(json.dumps(
            {"generated_at": made, "stats": {"facts": 1, "messages_window": 0, "promotions": 0, "conflicts": 0, **stats}, "alerts": [],
             "promotions": [{"fact_id": 1, "content": SECRET}], "diary": SECRET}, indent=2), encoding="utf-8")

    def ledger(self, *runs):
        """(ago, status, delivery)"""
        db = sqlite3.connect(self.home / "cron" / "executions.db")
        db.executescript(LEDGER)
        db.executemany("INSERT INTO executions(job_id, status, claimed_at, delivery_outcome, scheduled_instant, error) VALUES ('n1',?,?,?,?,?)",
                       [(st, self.iso(ago), out, self.iso(ago), "missed ×1 (skipped, catch-up off)" if st == "missed" else None) for ago, st, out in runs])
        db.commit()
        db.close()

    def prompt(self, ago, tail, sid="cron_n1_20261201_030000"):
        self.sql(("INSERT INTO messages(session_id, role, timestamp, content) VALUES (?,'user',?,?)",
                  (sid, self.now - ago, "Process the nightly dream JSON. If dream_error came instead of it, say so.\n" + tail)))

    def states(self):
        return [state for _day, state in self.data()["dream"]["nights"]]

    def test_a_good_night(self):
        self.night(new_facts_reviewed=7, promotions=2, conflicts=1, expired_events=3)
        card = self.card()
        for said in ("version 3.17.6", "New facts looked at 7", "Offered for MEMORY.md 2", "At odds with the notes 1", "Past events skipped 3", "next: "):
            self.assertIn(said, card)
        self.assertEqual(self.rows(), [])
        self.assertTrue(gen_memory_work.known(self.data()))
        self.assertNotIn("SECRET", gen_memory_work.card(self.data()))

    def test_a_night_that_broke_off_behind_an_ok(self):
        """The gate exits with 0 and wakes the agent with dream_error; cron says "ok" and dream.json is a day old."""
        self.report(29 * HOUR)
        self.prompt(5 * HOUR, '{"dream_error": "TimeoutExpired: ' + SECRET + '"}')
        self.assertEqual(len(self.rows()), 1)
        self.assertIn("The nightly memory review broke off", self.rows()[0])
        self.assertIn("the last night broke off", self.card())
        self.assertNotIn("SECRET", gen_memory_work.card(self.data()))
        self.assertEqual([s for s in self.states() if s], ["ran", "failed"])

    def test_it_is_seen_without_the_conversation_too(self):
        """state.db may not keep the session: a run a day newer than its result says the same."""
        self.report(29 * HOUR)
        self.assertEqual(len(self.rows()), 1)
        (self.home / "cache" / "dream.json").unlink()
        self.assertEqual(len(self.rows()), 1)

    def test_a_run_stopped_by_a_person_is_no_failure(self):
        self.report(29 * HOUR)
        self.jobs(self.job(last_status="cancelled"))
        self.assertEqual(self.rows(), [])

    def test_the_worker_session_of_new_hermes_is_found(self):
        self.sql("CREATE TABLE session_admissions(admission_id TEXT, seq INTEGER, principal_id TEXT, request_id TEXT, target_session_id TEXT)",
                 "INSERT INTO session_admissions VALUES ('a',1,'cron-owner','cron:n1:e1','local-1')",
                 "INSERT INTO session_admissions VALUES ('b',2,'cron-owner','cron:other:e2','local-2')")
        self.prompt(HOUR, '{"dream_error": "x"}', sid="local-2")
        self.assertEqual(self.rows(), [], "somebody else's job")
        self.prompt(HOUR, '{"dream_error": "x"}', sid="local-1")
        self.assertEqual(len(self.rows()), 1)

    def test_one_trouble_is_one_row(self):
        """What the cron row above already says about this job is not said twice."""
        self.report(29 * HOUR)
        for job in ({"last_status": "error"}, {"next_run_at": self.iso(20 * HOUR)}):
            self.jobs(self.job(**job))
            found = gen_attention.items(gen_attention.collect("ok", 1, 1, None, None, None, memwork=self.data()))
            self.assertEqual(len([r for r in found if r["view"] in ("cron", "mem")]), 1, job)

    def test_two_days_without_a_night(self):
        gone = {"last_run_at": self.iso(60 * HOUR)}
        self.night(60 * HOUR, gone)
        self.assertIn("does not run", self.rows()[0])
        for calm in ({"enabled": False, "state": "paused"}, {"schedule": {"kind": "cron", "expr": "0 3 * * 1"}}):
            self.night(60 * HOUR, dict(gone, **calm))
            self.assertEqual(self.rows(), [], calm)

    def test_nights_are_counted_only_where_something_proves_them(self):
        self.ledger((5 * HOUR, "completed", "delivered"), (5 * HOUR + DAY, "completed", "suppressed"), (5 * HOUR + 2 * DAY, "failed", None),
                    (5 * HOUR + 3 * DAY, "missed", None))
        old = datetime.fromtimestamp(self.now - 5 * HOUR - 6 * DAY, timezone.utc)
        (self.home / "memories" / "DREAMS.md").write_text(f"## Dream {old:%Y-%m-%d}\n{SECRET}\n\n## Dream 2026-1", encoding="utf-8")
        shift = 0 if self.states()[-1] else 1                  # the run of "5 hours ago" may be yesterday's by the calendar
        states = self.states()[::-1][shift:]
        self.assertEqual(states[:7], ["ran", "quiet", "failed", "missed", None, None, "ran"])
        self.assertEqual(set(states[7:]), {None})
        self.assertIn("had something to report: 2 · went well, nothing to report: 1 · broke off: 1 · did not run: 1", self.card())

    def test_the_diary_keeps_its_own_time_zone(self):
        """03:00 in Bangkok is still yesterday in the diary, whose zone is UTC unless dreaming.json names another."""
        self.use({"timezone": {"offset_hours": 7}})
        run = datetime.fromtimestamp(self.now - DAY, timezone.utc).replace(hour=20, minute=0)
        ago = self.now - run.timestamp()
        self.ledger((ago, "completed", "delivered"))
        (self.home / "cache" / "dream.json").unlink()
        (self.home / "memories" / "DREAMS.md").write_text(f"## Dream {run:%Y-%m-%d}\n", encoding="utf-8")
        self.assertEqual([s for s in self.states() if s], ["ran"], "one night, not two")

    def test_questions_that_wait(self):
        record = {"status": "open", "created": self.iso(9 * DAY), "keep": {"content": SECRET}}
        path = self.home / "cache" / "dream-proposals.json"
        path.write_text(json.dumps({"next_proposal": 4, "proposals": {"D-1": record, "D-2": dict(record, status="done"),
                                                                    "D-3": dict(record, created=self.iso(DAY))}}), encoding="utf-8")
        self.assertIn("2 questions about repeated facts wait for your answer, the oldest for 9 d 0 h", self.card())
        self.assertEqual(self.rows(), ["2 questions about the memory wait for your answer in the chat"])
        self.assertNotIn("SECRET", gen_memory_work.card(self.data()))
        path.write_text(path.read_text(encoding="utf-8").replace(record["created"], self.iso(DAY)), encoding="utf-8")
        self.assertEqual(self.rows(), [], "a week is given to answer")
        path.write_text('{"next_proposal": 4, "prop', encoding="utf-8")
        self.assertEqual(self.rows(), [])

    def test_a_damaged_file_set_aside(self):
        def aside(ago):
            stamp = datetime.fromtimestamp(self.now - ago, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            (self.home / "state-of-dream" / f"no.json.corrupt-{stamp}").write_text(SECRET, encoding="utf-8")
        (self.home / "state-of-dream").mkdir()
        (self.home / "dreaming.json").write_text('{"state": {"rejected": "state-of-dream/no.json"}}', encoding="utf-8")
        aside(20 * DAY)
        self.assertIn("A damaged file was set aside", self.card())
        self.assertEqual(self.rows(), [], "nobody removes such a copy, so after a week it only stays on the card")
        aside(DAY)
        self.assertIn("no.json", self.rows()[0])

    def test_extraction_and_the_second_opinion(self):
        self.jobs(self.job(), {"id": "x1", "name": "Pick facts", "enabled": True, "script": "dream-extract-precheck.py", "last_status": "ok",
                               "last_run_at": self.iso(6 * HOUR), "schedule": {"kind": "cron", "expr": "30 2 * * 1"}})
        (self.home / "cache" / "dream-extract-state.json").write_text(json.dumps(
            {"since_ts": self.now - 3 * DAY, "since_id": 5, "attempts": 2, "pending": {"generated_at": self.iso(DAY)}}), encoding="utf-8")
        (self.home / "dreaming.json").write_text('{"judge": {"mode": "shadow"}}', encoding="utf-8")
        (self.home / "cache" / "dream-judge-health.json").write_text(json.dumps(
            {"nights": [{"date": "2026-01-01", "degraded": False}, {"date": "2026-01-02", "degraded": True}]}), encoding="utf-8")
        card = self.card()
        self.assertIn("2 times without an answer", card)
        self.assertIn("could not judge enough on 1 of 2 nights", card)
        self.assertNotIn("broke off", card)
        self.prompt(6 * HOUR, '{"dream_error": "x"}', sid="cron_x1_20261201_023000")
        self.assertIn("Its last run broke off", self.card())
        self.assertEqual(self.rows(), [], "the night itself went well")

    def test_a_weekly_extraction_is_not_shown_a_week_late(self):
        """The plugin commits a piece only at the next run: until then the end of what was handed over is in `pending`."""
        self.jobs(self.job(), {"id": "x1", "name": "Pick facts", "enabled": True, "script": "dream-extract-precheck.py", "last_status": "ok",
                               "last_run_at": self.iso(5 * DAY), "schedule": {"kind": "cron", "expr": "30 2 * * 1"}})
        (self.home / "cache" / "dream-extract-state.json").write_text(json.dumps(
            {"since_ts": self.now - 12 * DAY, "since_id": 5, "at": self.iso(5 * DAY),
             "pending": {"generated_at": self.iso(5 * DAY), "since_ts": self.now - 5.5 * DAY, "since_id": 9}}), encoding="utf-8")
        card = self.card()
        self.assertIn("up to " + gen_memory_work.when(self.now - 5.5 * DAY), card)
        self.assertNotIn(gen_memory_work.when(self.now - 12 * DAY), card)

    def test_before_the_first_night_and_without_a_job(self):
        (self.home / "cache" / "dream.json").unlink()
        self.jobs(self.job(last_run_at=None, last_status=None))
        self.assertIn("waits for its first night", self.card())
        self.jobs()
        self.assertIn("not scheduled", self.card())
        self.assertEqual(self.rows(), [])
        self.assertFalse(gen_memory_work.known(self.data()))
        (self.home / "cron" / "jobs.json").write_text('{"jobs": [', encoding="utf-8")
        self.assertEqual(gen_memory_work.unchecked(self.data()), ["the nightly memory review"])

    def test_nothing_is_fine_while_the_night_is_not(self):
        """The "checked and fine" line may name the memory only when nothing is wrong with it, whoever reports the trouble."""
        def fine() -> bool:
            return gen_memory_work.known(self.data())
        self.assertTrue(fine())
        for trouble in ({"last_status": "error"}, {"next_run_at": self.iso(20 * HOUR)}, {"last_status": "delivery_failed"}):
            self.jobs(self.job(**trouble))
            self.assertFalse(fine(), trouble)
        extract = {"id": "x1", "name": "Pick facts", "enabled": True, "script": "dream-extract-precheck.py", "last_status": "ok",
                   "last_run_at": self.iso(6 * HOUR), "schedule": {"kind": "cron", "expr": "30 2 * * *"}}
        self.jobs(self.job(), extract)
        self.assertTrue(fine())
        self.prompt(6 * HOUR, '{"dream_error": "x"}', sid="cron_x1_20261201_023000")
        self.assertFalse(fine(), "the extraction broke off")

    def test_what_the_night_warned_about(self):
        path = self.home / "cache" / "dream.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        for kind, said in (("fact_store_unreadable", "facts were not looked at"), ("memory_loss", "The night left a warning")):
            path.write_text(json.dumps(dict(report, alerts=[{"kind": kind, "message": SECRET}])), encoding="utf-8")
            self.assertFalse(gen_memory_work.known(self.data()), kind)
            self.assertIn(said, self.card())
            self.assertNotIn("SECRET", gen_memory_work.card(self.data()))

    def test_a_damaged_dreaming_json(self):
        """The plugin refuses to run on it, and until the next night everything still looks well."""
        for dirty in ('{"timezone": "UTC",', "[]", ""):
            (self.home / "dreaming.json").write_text(dirty, encoding="utf-8")
            self.assertEqual(len(self.rows()), 1)
            self.assertIn("dreaming.json is damaged", self.rows()[0])
            self.assertIn("does not run", self.card())
            self.assertNotIn("works", text(gen_memory_work.card(dict(self.data(), holo=None))))
            self.assertFalse(gen_memory_work.known(self.data()))
        self.report(29 * HOUR)                                  # the night after: still one trouble, one row
        self.assertEqual(len(self.rows()), 1)

    def test_an_old_job_does_not_speak_for_the_new_one(self):
        """The night job was made again: the errors of the one switched off are its own."""
        (self.home / "cache" / "dream.json").unlink()
        self.prompt(30 * HOUR, '{"dream_error": "x"}', sid="cron_n0_20261201_030000")
        self.jobs(self.job(id="n0", enabled=False, state="paused"), self.job(last_run_at=None, last_status=None))
        self.assertEqual(self.rows(), [])
        self.assertIn("waits for its first night", self.card())
        self.assertIn("failed", self.states(), "the night itself stays on the strip")

    def test_a_state_db_that_cannot_be_opened(self):
        """The store and the night have files of their own: what they say must not be lost with the conversations."""
        with mock.patch.object(gen_memory_work, "connect_ro", side_effect=sqlite3.OperationalError("unable to open database file")):
            card = self.card()
        self.assertIn("Facts now 1", card)
        self.assertIn("last complete night", card)

    def test_every_language_can_say_it_all(self):
        """Each translated sentence is really put together: a lost {n} would leave the card out of the page."""
        self.ledger((5 * HOUR, "completed", "delivered"), (29 * HOUR, "failed", None))
        self.jobs(self.job(), {"id": "x1", "enabled": True, "script": "dream-extract-precheck.py", "last_run_at": self.iso(6 * HOUR)})
        (self.home / "cache" / "dream-extract-state.json").write_text(json.dumps({"since_ts": self.now - DAY, "attempts": 2}), encoding="utf-8")
        (self.home / "cache" / "dream-proposals.json").write_text(json.dumps(
            {"proposals": {"D-1": {"status": "open", "created": self.iso(9 * DAY)}}}), encoding="utf-8")
        self.calls("fact_store", HOUR)
        try:
            for lang in i18n.available():
                i18n.set_lang(lang)
                shown = self.view() + "".join(r["html"] for r in gen_memory_work.problems(self.data(), self.now))
                self.assertIsNone(re.search(r"\{\w*\}|\|", text(shown)), lang)
                self.assertEqual(shown.count("<div"), shown.count("</div>"), lang)
                if lang != "en":
                    for english in ("at work", "Facts now", "waits for your answer", "broke off", "Last used", "Nights"):
                        self.assertNotIn(english, shown, lang)
        finally:
            i18n.set_lang("en")


class ConfigurationTests(MemoryCase):
    """Every memory Hermes can have: the page draws what is there and nothing else."""

    def gone(self, html: str, *words: str) -> None:
        for word in words:
            self.assertNotIn(word, html)

    def test_only_the_built_in_files(self):
        for memory in ("", "  provider: built-in", '  provider: ""'):
            self.config(memory)
            html = self.view()
            self.gone(html, "Holographic", "Dreaming", "dreaming", "memory_store.db", "night")
            self.assertIn("2 layers", html)
            self.assertIn("MEMORY.md", html)
            self.assertIsNone(gen_memory.facts_total(self.cfg))
            data = self.data()
            self.assertEqual((gen_memory_work.problems(data, self.now), gen_memory_work.unchecked(data), gen_memory_work.known(data)), ([], [], False))
            self.assertIn("MEMORY.md", gen_memory.facts_tile(self.cfg, None, None, build.memory_facts(self.cfg)))

    def test_the_capability_map_names_the_memory_there_is(self):
        def card(memory: dict) -> dict:
            self.config("".join(f"  {k}: {v}\n" for k, v in memory.items()).rstrip("\n"))
            return gen_connectors.build_engine(self.cfg, {"memory": memory}, "en")[-1]

        for memory in ({}, {"provider": "built-in"}):
            c = card(memory)
            self.assertEqual(c["sv"], "MEMORY.md · USER.md")
            self.gone(c["nm"] + c["ds"], "SQLite", "FTS5", "dreaming", "default", "acts", "None")
        c = card({"provider": "mem0"})
        self.assertIn("Mem0", c["nm"])
        self.gone(c["sv"] + c["ds"], "SQLite", "FTS5", "dreaming")
        c = card({"provider": "holographic"})
        self.assertIn("Holographic", c["nm"])
        self.assertIn("SQLite", c["sv"])

    def test_the_view_without_state_db(self):
        """The counters fail together when state.db cannot be read; the files of the memory are still there."""
        self.config("  provider: holographic")
        self.store(facts=[(1, DAY, 1)])
        html = build.view_memory(self.cfg, {}, build.memory_facts(self.cfg), {}, {"sync_at": "—"})
        self.assertIn("MEMORY.md", html)
        self.assertIn('Transcripts</div><div class="v">—', html)

    def test_the_store_of_a_provider_no_longer_used(self):
        self.config("")
        self.store(facts=[(1, DAY, 1)])
        html = self.view()
        self.assertIn("memory_store.db is left over from Holographic", html)
        self.gone(html, "Holographic at work", "Holographic facts", "Facts now")
        self.assertIsNone(gen_memory.facts_total(self.cfg))
        self.assertEqual(self.rows(), [])

    def test_another_provider(self):
        self.config("  provider: honcho")
        self.calls("honcho_search", HOUR, 2 * DAY)
        self.calls("honchology", HOUR)
        html = self.view()
        self.assertIn("called its tools 2 times", html)
        self.assertIn("The facts live with Honcho", html)
        self.gone(html, "Holographic", "Dreaming", "Facts now")
        self.assertIn("Honcho", gen_memory.facts_tile(self.cfg, None, None, build.memory_facts(self.cfg)))
        self.config("  provider: openviking")
        self.calls("mcp__openviking__search", HOUR)
        self.calls("viking_read", HOUR)
        self.assertIn("called its tools 2 times", self.view())

    def test_a_provider_nobody_heard_of(self):
        """Its tools may have any name: no found call is no proof of no calls."""
        self.config("  provider: my-<b>notes")
        html = self.view()
        self.assertIn("my-&lt;b&gt;notes", html)
        self.gone(html, "called its tools", "<b>notes")

    def test_the_built_in_files_switched_off(self):
        self.config("  memory_enabled: false")
        html = text(self.view())
        self.assertIn("MEMORY.md off", html)
        self.assertNotIn("USER.md off", html)
        self.assertNotIn("HARD CEILING", html)
        self.config("  memory_enabled: false\n  user_profile_enabled: off")
        html = text(self.view())
        self.assertIn("1 layer ", html)
        self.assertIn("USER.md off", html)
        self.assertIn("switched off in config.yaml", html)
        self.gone(html, "DURABLE", "Memory calls")

    def test_the_limits_nobody_declared_are_the_cores(self):
        self.config("")
        (self.home / "memories" / "MEMORY.md").write_text("я" * 1100, encoding="utf-8")
        facts = build.memory_facts(self.cfg)
        self.assertEqual((facts["MEMLIM"], facts["USERLIM"], facts["MEMPCT"]), (2200, 1375, 50), "characters, not bytes")
        self.assertIn("1100 / 2200 chars · Hermes’ own limit", text(self.view()))
        self.config("  memory_char_limit: 4400")
        facts = build.memory_facts(self.cfg)
        self.assertEqual((facts["MEMPCT"], facts["MEMDEF"], facts["USERDEF"]), (25, False, True))

    def test_dreaming_alone(self):
        """The plugin works for MEMORY.md without Holographic, and may be installed as a plain skill."""
        self.config("")
        script = self.home / "skills" / "dreaming" / "scripts" / "dream.py"
        script.parent.mkdir(parents=True)
        script.write_text("", encoding="utf-8")
        html = self.view()
        self.assertIn('id="dreaming"', html)
        self.assertIn(">Dreaming</text>", html)
        self.gone(html, "Holographic")


if __name__ == "__main__":
    unittest.main()
