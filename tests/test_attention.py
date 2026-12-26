"""What needs the owner: the "Needs attention" block, cron results that never arrived, runs
that were skipped, edits waiting for approval and tools that keep failing.

Every test states a situation the owner can be in and what the page has to say about it.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import (build, gen_approvals, gen_attention, gen_banner, gen_cron,  # noqa: E402
                              gen_cron_history, gen_events, gen_memory_map, gen_models, gen_security,
                              gen_tool_failures, gen_usage)

DAILY = {"kind": "cron", "expr": "0 9 * * *"}


class CronStatusTests(HomeCase):
    """`last_status` as Hermes v1.1.0 writes it (cron/jobs.py, _record_run_outcome)."""

    conf = dict(HomeCase.conf, cron={"watchdogs": [{"id": "j", "label": {"en": "Scanner"}, "schedule": {"en": "daily"}}]})

    def job(self, **kw):
        return {"id": "j", "name": "morning brief", "enabled": True, "schedule": DAILY,
                "last_run_at": self.iso(600), "next_run_at": self.iso(-20 * HOUR), "last_error": None,
                "last_delivery_error": None, **kw}

    def setUp(self):
        super().setUp()
        # without any event the feed is not drawn at all, and "it does not say No incidents" proves nothing
        (self.home / "git-autosync.log").write_text(self.iso(HOUR)[:19] + "Z push: ok\n", encoding="utf-8")

    def test_a_quiet_day_is_called_quiet(self):
        self.assertIn("No incidents", self.look(last_status="ok")[1])

    def look(self, **kw):
        """(cron card, event feed, watchdog tile class) for one job in this state."""
        self.jobs(self.job(**kw))
        tile = gen_security.build().split('<div class="kpi ', 1)[1].split('"', 1)[0]
        return text(gen_cron.efficiency_card()), text(gen_events.build()), tile

    def test_a_result_still_being_sent_is_not_a_failure(self):
        card, feed, tile = self.look(last_status="delivery_queued")
        self.assertIn("Jobs with problems 0", card)
        self.assertNotIn("morning brief", feed)
        self.assertEqual(tile, "ok")

    def test_a_run_a_person_stopped_is_not_a_failure(self):
        card, feed, tile = self.look(last_status="cancelled")
        self.assertIn("Jobs with problems 0", card)
        self.assertNotIn("morning brief", feed)
        self.assertNotEqual(tile, "no")

    def test_a_real_failure_still_is(self):
        for status in ("error", "blocked_config", "something_new"):
            card, feed, tile = self.look(last_status=status, last_error="boom")
            self.assertIn("Jobs with problems 1", card, status)
            self.assertIn("morning brief", feed, status)
            self.assertEqual(tile, "no", status)

    def test_a_result_that_never_arrived_is_a_problem_and_says_so(self):
        card, feed, tile = self.look(last_status="delivery_failed", last_delivery_error="chat -100777 not found")
        self.assertIn("Jobs with problems 1", card)
        self.assertIn("did not reach the chat", card)
        self.assertIn("did not reach the chat", feed)
        self.assertEqual(tile, "no")
        self.assertNotIn("-100777", card + feed)

    def test_an_older_core_leaves_ok_next_to_the_delivery_error(self):
        card, _feed, tile = self.look(last_status="ok", last_delivery_error="timed out")
        self.assertIn("did not reach the chat", card)
        self.assertEqual(tile, "no")

    def test_a_send_stuck_in_the_queue_is_a_problem(self):
        card, _feed, _tile = self.look(last_status="delivery_queued", last_run_at=self.iso(5 * HOUR))
        self.assertIn("stuck in the send queue", card)

    def test_an_old_send_error_under_silent_runs_has_no_false_time(self):
        """A silent run leaves the error of an earlier send in place; its own time is not the error's."""
        card, feed, tile = self.look(last_status="ok", last_delivery_error="timed out", last_run_silent=True)
        self.assertIn("nothing has been sent since", card)
        self.assertNotIn("morning brief", feed)
        self.assertNotIn("No incidents", feed)
        self.assertEqual(tile, "warn")

    def test_a_reminder_that_never_arrived_is_shown_although_the_job_is_over(self):
        once = {"schedule": {"kind": "once"}, "enabled": False, "state": "completed", "next_run_at": None,
                "last_status": "delivery_failed", "last_delivery_error": "x"}
        self.assertIn("did not reach the chat", self.look(**once)[0])
        self.assertIn("Jobs with problems 0", self.look(**once, last_run_at=self.iso(5 * DAY))[0])

    def test_a_paused_job_is_nobodys_problem(self):
        self.assertIn("Jobs with problems 0", self.look(enabled=False, state="paused", last_status="error")[0])

    def test_a_job_that_can_no_longer_be_scheduled_is_a_failure(self):
        card, feed, tile = self.look(last_status="ok", state="error", next_run_at=None, last_error="no croniter")
        self.assertIn("Jobs with problems 1", card)
        self.assertIn("finished with status error", feed)
        self.assertEqual(tile, "no")

    def test_a_broken_job_file_is_not_a_quiet_day(self):
        for broken in ('{"jobs": [{"id": "j", "na', "", "[]", '{"jobs": null}'):
            (self.home / "cron" / "jobs.json").write_text(broken, encoding="utf-8")
            feed = text(gen_events.build())
            self.assertIn("Config autosync", feed)
            self.assertNotIn("No incidents", feed, broken)
            self.assertIsNone(gen_cron.read_jobs(), broken)


# cron/executions.py and cron/incidents.py, v1.1.0
LEDGER_DDL = """
CREATE TABLE executions (id TEXT PRIMARY KEY, job_id TEXT NOT NULL, source TEXT NOT NULL, process_id TEXT NOT NULL,
  pid INTEGER NOT NULL, process_started_at INTEGER, status TEXT NOT NULL CHECK(status IN
  ('claimed','running','completed','failed','unknown','cancelled','missed')), handoff_pending INTEGER NOT NULL DEFAULT 0,
  handoff_started_at REAL, claimed_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT,
  delivery_outcome TEXT, scheduled_instant TEXT, progress_at TEXT);
CREATE TABLE cron_incidents (id TEXT PRIMARY KEY, job_id TEXT NOT NULL, error_sig TEXT NOT NULL, state TEXT NOT NULL,
  failure_type TEXT NOT NULL DEFAULT 'unknown', first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, acked_at TEXT,
  alerted_at TEXT, closed_at TEXT, error TEXT NOT NULL, output_file TEXT);
"""
SKIPPED = "missed ×{n} (skipped, catch-up off; next run 2026-01-01T09:00:00+00:00)"
LATE = "missed ×{n} (collapsed into one catch-up run)"
ONE_OFF = "missed ×{n} (one-shot past its grace window; catch-up off)"
SECRET = "SECRET-MARKER"


class LedgerCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.jobs(self.job("a", "morning brief"), self.job("b", "weekly digest"))

    def job(self, jid, name, **kw):
        return {"id": jid, "name": name, "enabled": True, "schedule": DAILY, "last_status": "ok",
                "last_run_at": self.iso(3 * HOUR), "next_run_at": self.iso(-20 * HOUR), **kw}

    def ledger(self, *runs, incidents=()):
        path = self.home / "cron" / "executions.db"
        path.unlink(missing_ok=True)
        db = sqlite3.connect(path)
        db.executescript(LEDGER_DDL)
        for n, (job, status, ago, kw) in enumerate(runs):
            db.execute("INSERT INTO executions(id,job_id,source,process_id,pid,status,claimed_at,finished_at,error,"
                       "delivery_outcome,scheduled_instant) VALUES (?,?,'builtin','p',1,?,?,?,?,?,?)",
                       (str(n), job, status, self.iso(ago), self.iso(ago), kw.get("error"), kw.get("sent"), kw.get("due")))
        for n, (job, state, kind, ago) in enumerate(incidents):
            db.execute("INSERT INTO cron_incidents(id,job_id,error_sig,state,failure_type,first_seen_at,last_seen_at,error)"
                       " VALUES (?,?,'s',?,?,?,?,?)", (str(n), job, state, kind, self.iso(ago), self.iso(ago), SECRET))
        db.commit()
        db.close()

    def history(self) -> str:
        return text(gen_cron_history.card(gen_cron_history.read_ledger(), self.now))

    def attention(self, gateway="ok", disk=50, ram=50, banner=False) -> str:
        return gen_attention.build(gen_attention.collect(
            gateway, disk, ram, gen_cron_history.read_ledger(), gen_approvals.collect(self.now),
            gen_tool_failures.collect(self.now), self.now), banner)


class RunHistoryTests(LedgerCase):
    def test_runs_are_counted_for_the_period_the_ledger_really_covers(self):
        self.ledger(("a", "completed", 39 * HOUR, {"sent": "delivered"}), ("a", "completed", HOUR, {"sent": "suppressed"}),
                    ("a", "failed", 5 * HOUR, {"error": SECRET}), ("b", "completed", 4 * HOUR, {"sent": "failed"}),
                    ("b", "unknown", 3 * HOUR, {"error": SECRET}), ("b", "cancelled", 2 * HOUR, {}))
        card = self.history()
        self.assertIn("6 runs · since " + gen_cron_history.when(self.now - 39 * HOUR), card)
        for part in ("Completed 3", "Failed or cut short 2", "Never ran 0", "Not delivered 1", "Stopped on request: 1"):
            self.assertIn(part, card)
        self.assertNotIn(SECRET, card)
        self.assertNotIn("7 days", card)

    def test_one_row_of_the_ledger_can_be_many_skipped_runs(self):
        self.ledger(("a", "missed", HOUR, {"error": SKIPPED.format(n=4)}), ("b", "missed", HOUR, {"error": LATE.format(n=9)}))
        card = self.history()
        self.assertIn("0 runs · since", card, "none of the thirteen happened")
        self.assertIn("Never ran 4", card)
        self.assertIn("made up for by one later run: 9", card)

    def test_a_muted_incident_is_not_called_over(self):
        self.ledger(("a", "completed", HOUR, {}), incidents=[
            ("a", "closed", "timeout", DAY), ("b", "resolved", "rate_limit", DAY), ("zzz", "alerted", "delivery_failed", DAY),
            ("a", "resolved", "auth", 40 * DAY)])
        card = self.history()
        self.assertRegex(card, "morning brief — ran out of time muted by hand")
        self.assertRegex(card, "weekly digest — request limit or quota over")
        self.assertRegex(card, "deleted job zzz — the result did not reach the chat still going on")
        self.assertNotIn("sign-in rejected", card)
        self.assertNotIn(SECRET, card)

    def test_no_ledger_is_said_aloud(self):
        self.assertIn("cannot be checked", self.history())
        (self.home / "cron" / "executions.db").write_bytes(b"not a database, " * 100)
        self.assertIn("cannot be checked", self.history())

    def test_a_ledger_of_an_older_core_is_read(self):
        db = sqlite3.connect(self.home / "cron" / "executions.db")
        db.execute("CREATE TABLE executions(id TEXT, job_id TEXT, status TEXT, claimed_at TEXT, finished_at TEXT, error TEXT)")
        db.execute("INSERT INTO executions VALUES ('1','a','failed',?,?,'x')", (self.iso(HOUR), self.iso(HOUR)))
        db.commit()
        db.close()
        self.assertIn("Failed or cut short 1", self.history())


class ApprovalTests(HomeCase):
    def staged(self, kind, ident, body):
        folder = self.home / "pending" / kind
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{ident}.json").write_text(body, encoding="utf-8")

    def record(self, ago):
        return json.dumps({"id": "x", "created_at": self.now - ago, "summary": SECRET, "payload": {"content": SECRET}})

    def test_the_queue_shows_how_many_and_how_long(self):
        (self.home / "config.yaml").write_text("memory:\n  write_approval: false\nskills:\n  write_approval: on\n", encoding="utf-8")
        self.staged("memory", "00000001", self.record(9 * DAY + HOUR))
        self.staged("memory", "00000002", self.record(HOUR))
        self.staged("skills", "00000003", self.record(3 * HOUR))
        card = text(gen_approvals.card(gen_approvals.collect(self.now)))
        self.assertIn("3 requests", card)
        self.assertIn("Memory edits 2 the oldest waits 9 d 1 h · approval is off", card)
        self.assertIn("Skill edits 1 the oldest waits 3 h · approval is on", card)
        self.assertNotIn(SECRET, card)

    def test_a_half_written_request_still_waits(self):
        self.staged("skills", "00000001", '{"id": "00000001", "crea')
        self.assertEqual(gen_approvals.total(gen_approvals.collect()), 1)

    def test_no_folder_means_nothing_waits(self):
        self.assertIn("nothing waits", text(gen_approvals.card(gen_approvals.collect())))

    def test_a_folder_nobody_may_enter_is_not_an_empty_queue(self):
        # Path.exists() answers False here on Python 3.14, and raises on the older ones
        with mock.patch.object(Path, "exists", return_value=False), \
                mock.patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            self.assertIsNone(gen_approvals.collect())

    def test_a_queue_that_cannot_be_read_is_not_empty(self):
        self.staged("memory", "00000001", self.record(HOUR))
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            data = gen_approvals.collect()
        self.assertIsNone(data)
        self.assertNotIn("nothing waits", text(gen_approvals.card(data)))


class AttentionTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.sql("ALTER TABLE messages ADD COLUMN content TEXT")
        (self.home / "logs").mkdir()
        (self.home / "logs" / "agent.log").write_text("2026-01-01 00:00:00 INFO started\n", encoding="utf-8")

    def order(self, html):
        return [text(x) for x in re.findall(r'<a class="att".*?</a>', html)]

    def test_a_quiet_home_with_everything_readable_is_green(self):
        self.ledger(("a", "completed", HOUR, {"sent": "delivered"}))
        block = self.attention()
        self.assertIn("Nothing needs your attention", block)
        self.assertIn("var(--ok)", block)
        self.assertNotIn("Not checked", block)

    def test_what_could_not_be_read_keeps_it_from_turning_green(self):
        self.ledger(("a", "completed", HOUR, {}))

        def cut(path, body=None):
            old = path.read_bytes()
            path.unlink() if body is None else path.write_text(body, encoding="utf-8")
            return old

        for rel, body, named in (("cron/executions.db", None, "executions.db"), ("cron/jobs.json", None, "jobs.json"),
                                 ("cron/jobs.json", '{"jobs": [', "jobs.json"), ("state.db", None, "state.db")):
            path = self.home / rel
            old = cut(path, body)
            block = self.attention()
            path.write_bytes(old)
            self.assertNotIn("var(--ok)", block, rel)
            self.assertNotIn("Nothing needs", block, rel)
            self.assertRegex(text(block), "Not checked: [^.]*" + re.escape(named.split(".")[0]), rel)
        hw.keys(self.home, openai_codex=[" benched for now (ask later)"])
        with mock.patch.dict(os.environ, {"HERMES_DASHBOARD_HERMES_CLI": "hermes"}):
            self.assertIn("hermes auth list", self.attention())
        self.assertIn("Gateway state", self.attention(gateway="na"))
        self.assertIn("server memory", self.attention(ram=None))

    def test_the_worst_comes_first_and_the_rest_is_named(self):
        self.jobs(self.job("a", "late one", next_run_at=self.iso(2 * DAY + 60)),
                  self.job("b", "broken one", last_status="error", last_error=SECRET),
                  self.job("c", "lost one", last_status="delivery_failed", last_delivery_error=SECRET),
                  self.job("d", "skipped one", last_run_at=self.iso(DAY)))
        self.ledger(("d", "missed", HOUR, {"error": SKIPPED.format(n=1)}))
        (self.home / "pending" / "memory").mkdir(parents=True)
        (self.home / "pending" / "memory" / "00000001.json").write_text(json.dumps({"created_at": self.now - 3 * DAY}), encoding="utf-8")
        block = self.attention(gateway="no", disk=88)
        rows = self.order(block)
        self.assertEqual(len(rows), 5)
        for row, part in zip(rows, ("Gateway is not running", "late one", "broken one", "lost one", "Server disk")):
            self.assertIn(part, row)
        self.assertIn("2 d 0 h ago", rows[1])
        self.assertIn("…and 2 more: skipped runs, approvals", text(block))
        self.assertNotIn(SECRET, block)

    def test_many_jobs_with_one_problem_take_one_row(self):
        self.jobs(*[self.job(str(i), f"job {i}", next_run_at=self.iso(DAY)) for i in range(12)])
        self.ledger()
        rows = self.order(self.attention())
        self.assertEqual(len(rows), 1)
        self.assertIn("12 cron jobs did not run on time", rows[0])

    def test_a_job_with_two_problems_is_listed_once(self):
        self.jobs(self.job("a", "only one", last_status="error", next_run_at=self.iso(DAY)))
        self.ledger()
        self.assertEqual(text(self.attention()).count("only one"), 1)

    def test_a_skipped_run_stays_until_the_job_runs_again(self):
        gap = ("a", "missed", 5 * HOUR + 60, {"error": SKIPPED.format(n=1)})
        self.ledger(gap)
        self.assertNotIn("skipped", text(self.attention()), "it has run three hours ago, after the gap")
        self.jobs(self.job("a", "morning brief", last_run_at=self.iso(DAY)))
        self.assertIn("morning brief skipped its run 5 h ago", text(self.attention()))
        self.ledger(("a", "missed", 5 * HOUR, {"error": LATE.format(n=3)}))
        self.assertNotIn("skipped its run", text(self.attention()), "one later run has made up for it")
        self.ledger(("a", "missed", 4 * DAY, {"error": SKIPPED.format(n=1)}))
        self.assertNotIn("skipped its run", text(self.attention()))

    def test_a_reminder_hermes_dropped_has_no_name_but_is_shown(self):
        """The core deletes a one-off it could not start in time: only the ledger still knows of it."""
        due = self.now - 2 * HOUR
        self.ledger(("gone", "missed", HOUR, {"error": ONE_OFF.format(n=1), "due": self.iso(2 * HOUR)}))
        row = text(self.attention())
        self.assertIn("A one-off job never ran", row)
        self.assertIn("it was due " + gen_cron_history.when(due), row)
        self.assertNotIn("gone", row)

    def test_several_dropped_reminders_share_one_correct_sentence(self):
        self.ledger(*[(f"gone{h}", "missed", h * HOUR, {"error": ONE_OFF.format(n=1), "due": self.iso(h * HOUR)}) for h in (1, 5)])
        row = text(self.attention())
        self.assertIn("2 one-off jobs never ran — the latest was due " + gen_cron_history.when(self.now - HOUR), row)
        self.assertNotIn("it was due", row)

    def test_a_regular_job_is_never_called_a_deleted_reminder(self):
        """It is missing from the list because a person deleted it, or because the list cannot be read."""
        self.ledger(("a", "missed", HOUR, {"error": SKIPPED.format(n=1)}), ("deleted", "missed", HOUR, {"error": SKIPPED.format(n=1)}))
        self.assertNotIn("one-off", text(self.attention()))
        (self.home / "cron" / "jobs.json").write_text('{"jobs": [', encoding="utf-8")
        block = text(self.attention())
        self.assertNotIn("one-off", block)
        self.assertIn("Not checked: cron jobs", block)

    def test_a_run_the_gateway_did_not_take_is_a_skipped_run(self):
        self.jobs(self.job("a", "morning brief", last_fire_error={"at": self.iso(HOUR + 60), "detail": SECRET}))
        self.ledger()
        block = self.attention()
        self.assertIn("morning brief skipped its run 1 h ago", text(block))
        self.assertNotIn(SECRET, block)

    def test_the_whole_page_agrees_that_a_run_was_skipped(self):
        """The block says "skipped its run"; the feed and the cron card beside it may not say all is well."""
        self.jobs(self.job("a", "morning brief", last_fire_error={"at": self.iso(HOUR), "detail": SECRET}))
        self.ledger(("a", "completed", 3 * HOUR, {}))
        (self.home / "git-autosync.log").write_text(self.iso(HOUR)[:19] + "Z push: ok\n", encoding="utf-8")
        page = self.build_pages()["index.html"]
        feed = text(page.split('id="events"', 1)[1].split('id="security"', 1)[0])
        card = text(page.split('id="cronjobs"', 1)[1].split('id="cronruns"', 1)[0])
        self.assertIn("morning brief skipped its run", feed)
        self.assertNotIn("No incidents", feed)
        self.assertIn("1 job skipped a run, see the run history below", card)
        self.assertNotIn("All enabled jobs report", card)
        self.assertNotIn(SECRET, page)

    def test_a_scanner_failure_is_news_for_two_days(self):
        self.use(dict(self.conf, security={"tirith_regex": "engine failed", "log_files": ["logs/agent.log"]}))
        self.ledger()
        (self.home / "logs" / "agent.log").unlink()
        self.assertIn("command scanner (no logs)", self.attention())

        def log(ago):
            stamp = gen_attention.time.strftime("%Y-%m-%d %H:%M:%S", gen_attention.time.localtime(self.now - ago))
            (self.home / "logs" / "agent.log").write_text(f"{stamp} WARN engine failed\n", encoding="utf-8")

        log(3 * HOUR)
        self.assertIn("command scanner failed", self.attention())
        log(4 * DAY)
        self.assertNotIn("command scanner failed", self.attention())

    def scanner_log(self, body):
        """Two logs, as on a server: the second one is always readable and clean."""
        self.use(dict(self.conf, security={"tirith_regex": "engine failed", "log_files": ["logs/agent.log", "logs/gateway.log"]}))
        (self.home / "logs" / "gateway.log").write_text("2026-01-01 00:00:00 INFO started\n", encoding="utf-8")
        self.ledger()
        (self.home / "logs" / "agent.log").write_text(body, encoding="utf-8")

    def test_a_log_in_a_closed_folder_is_not_a_missing_log(self):
        self.scanner_log("2026-01-01 00:00:00 INFO started\n")
        real_open, real_is_file = Path.open, Path.is_file

        def closed(path, *a, **kw):
            if path.name == "agent.log":
                raise PermissionError("denied")
            return real_open(path, *a, **kw)

        # is_file() as Python 3.14 answers it for a file in a folder it may not enter
        with mock.patch.object(Path, "is_file", lambda p: p.name != "agent.log" and real_is_file(p)), \
                mock.patch.object(Path, "open", closed):
            self.assertIsNone(gen_security.tirith_failures_7d())

    def test_a_gateway_that_never_finishes_starting_is_not_calm(self):
        self.ledger()
        block = self.attention(gateway="warn")
        self.assertIn("Gateway is starting", block)
        self.assertNotIn("Nothing needs", block)

    def test_a_run_the_gateway_refused_is_not_denied_by_the_history(self):
        self.ledger(("a", "completed", HOUR, {}))
        self.assertIn("nothing was lost", self.history())
        skipped = [{"name": "morning brief", "at": self.now - HOUR, "due": None}]
        card = text(gen_cron_history.card(gen_cron_history.read_ledger(), self.now, skipped))
        self.assertNotIn("nothing was lost", card)
        self.assertIn("Skipped and not in this history: morning brief", card)

    def test_a_run_still_going_is_not_a_finished_one(self):
        self.ledger(("a", "running", HOUR, {}))
        self.assertNotIn("Every run of this period finished", self.history())

    def test_the_feed_is_not_calm_when_skipped_runs_were_not_checked(self):
        (self.home / "git-autosync.log").write_text(self.iso(HOUR)[:19] + "Z push: ok\n", encoding="utf-8")
        cfg = self.use({"views": {"config_map": False}})
        for ledger in (False, True):
            if ledger:
                self.ledger(("a", "completed", HOUR, {}))
            feed = text(build.build_all(cfg, out_dir=self.home / "public")[0].read_text(encoding="utf-8")
                        .split('id="events"', 1)[1].split('id="security"', 1)[0])
            self.assertIn("Config autosync", feed)
            self.assertEqual("No incidents" in feed, ledger, feed)

    def test_a_log_that_cannot_be_opened_is_not_a_clean_log(self):
        self.scanner_log("2026-01-01 00:00:00 INFO started\n")
        self.assertIn("Nothing needs", self.attention())
        real = Path.open

        def denied(path, *a, **kw):
            if path.name == "agent.log":
                raise PermissionError(13, "Permission denied")
            return real(path, *a, **kw)

        with mock.patch.object(Path, "open", denied):
            block = self.attention()
        self.assertIn("command scanner (no logs)", block)
        self.assertNotIn("Nothing needs", block)

    def test_a_scanner_failure_on_a_line_without_a_date_has_the_time_of_its_record(self):
        """The tile and the block read the same log: red on one and green on the other is a contradiction."""
        def stamp(ago):
            return gen_attention.time.strftime("%Y-%m-%d %H:%M:%S", gen_attention.time.localtime(self.now - ago))

        self.scanner_log(f"{stamp(3 * HOUR + 60)} ERROR hook\n  engine failed\n")
        self.assertIn("commands ran unchecked 3 h ago", text(self.attention()))
        self.scanner_log(f"{stamp(9 * DAY)} ERROR hook\n  engine failed\n")
        self.assertEqual(gen_security.tirith_failures_7d(), (0, None), "nine days old is not of this week")
        self.scanner_log("engine failed\n")
        self.assertIn("command scanner failed", self.attention())

    def test_under_the_banner_the_block_does_not_say_all_is_well(self):
        self.ledger()
        block = self.attention(banner=True)
        self.assertNotIn("Nothing needs", block)
        self.assertIn("banner above", block)

    def test_names_are_text_not_markup(self):
        self.jobs(self.job("a", "<img src=x>", last_status="error"))
        self.ledger()
        self.assertNotIn("<img", self.attention())

    def test_every_link_leads_to_a_card_of_the_page(self):
        self.jobs(self.job("a", "late one", next_run_at=self.iso(2 * DAY)), self.job("d", "skipped one", last_run_at=self.iso(DAY)))
        self.ledger(("d", "missed", HOUR, {"error": SKIPPED.format(n=1)}))
        (self.home / "pending" / "skills").mkdir(parents=True)
        (self.home / "pending" / "skills" / "00000001.json").write_text("{}", encoding="utf-8")
        pages = self.build_pages()
        for name, page in pages.items():
            links = re.findall(r'data-go="(\w+)" data-at="(\w+)"', page)
            self.assertGreaterEqual(len(links), 3, name)
            for view, at in links + [("cost", "toolfail"), ("over", "tiles")]:
                section = page.split(f'id="v-{view}"', 1)[1].split("</section>", 1)[0]
                self.assertEqual(section.count(f'id="{at}"'), 1, (name, view, at))
            self.assertLess(page.index('id="attention"'), page.index('id="tiles"'), "the block is above the tiles")

    def build_pages(self):
        conf = self.home / "dashboard" / "dashboard.json"
        conf.parent.mkdir(exist_ok=True)
        conf.write_text(json.dumps({"i18n": {"default": "en", "languages": ["en", "ru"]}, "views": {"config_map": False}}), encoding="utf-8")
        out = self.home / "public"
        r = subprocess.run([sys.executable, "-m", "hermes_dashboard.build", "--config", str(conf), "--out", str(out)],
                           env=dict(os.environ, HERMES_HOME=str(self.home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8"),
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("[section]", r.stderr)
        return {p.name: p.read_text(encoding="utf-8") for p in out.glob("index*.html")}

    def test_a_crash_of_the_block_is_visible_on_the_page(self):
        (self.home / "git-autosync.log").write_text(self.iso(HOUR)[:19] + "Z push: ok\n", encoding="utf-8")
        with mock.patch.object(gen_attention, "collect", side_effect=RuntimeError("x")), mock.patch("sys.stderr"):
            files = build.build_all(self.use({"views": {"config_map": False}}), out_dir=self.home / "public")
        page = files[0].read_text(encoding="utf-8")
        self.assertIn("This block could not be built", page)
        self.assertIn("Config autosync", page)
        self.assertNotIn("No incidents", page, "nobody has checked for skipped runs")
        for card in ("approvals", "cronruns", "toolfail"):
            self.assertIn(f'id="{card}"', page, "the cards have their own data and do not depend on the block")

    def test_a_crash_of_one_source_is_named_and_costs_only_itself(self):
        self.ledger(("a", "completed", HOUR, {}))
        cfg = self.use({"views": {"config_map": False}})
        for module, name, named in ((gen_tool_failures, "collect", "tool failures"), (gen_banner, "build", "which model answers")):
            with mock.patch.object(module, name, side_effect=RuntimeError("x")), mock.patch("sys.stderr"):
                page = build.build_all(cfg, out_dir=self.home / "public")[0].read_text(encoding="utf-8")
            block = text(page.split('id="attention"', 1)[1].split('id="tiles"', 1)[0])
            self.assertRegex(block, "Not checked: [^.]*" + named)
            self.assertNotIn("Nothing needs", block)
            self.assertNotIn("could not be built", block)


class ModelSpendTests(HomeCase):
    """The table must add up to the cards beside it, whatever way the money was found."""

    def setUp(self):
        super().setUp()
        from test_honest_numbers import USAGE_DDL
        self.sql(USAGE_DDL)

    def call(self, sid, provider, model, calls=1, i=0, o=0, **kw):
        self.session(sid, provider=provider, model=model, calls=calls)
        self.usage(sid, provider, model, calls=calls, input_tokens=i, output_tokens=o, **kw)

    def table(self):
        db = gen_models.connect_ro()
        try:
            return gen_models.collect(db)
        finally:
            db.close()

    def assert_adds_up(self):
        rows, bills = self.table()
        paid = calls = 0.0
        db = gen_models.connect_ro()
        try:
            for p in self.cfg.get("providers.paid"):
                cond = gen_models.provider_cond(p)
                a30 = gen_usage.agg_where(db, 30, cond)
                answers = gen_usage.agg_where(db, 30, cond, helpers=False)
                _html, usd = gen_usage.paid_card(p, a30, 0, answers, answers, bill=gen_usage.invoice(db, p, 30))
                paid, calls = paid + usd, calls + a30["calls"]
        finally:
            db.close()
        self.assertAlmostEqual(sum(r["usd"] or 0 for r in rows) + sum(b["usd"] for b in bills), paid, places=6)
        self.assertEqual(sum(r["calls"] for r in rows if r["kind"] == "paid"), calls)
        return rows, bills, paid

    def test_priced_by_the_core_by_the_tariff_and_by_both(self):
        self.call("1", "anthropic", "claude-a", 3, 1000, 100, estimated_cost_usd=2.5, cost_status="estimated")
        self.call("2", "anthropic", "claude-b", 4, 1_000_000, 100_000)       # the core has no price for this one
        self.call("3", "anthropic", "claude-c", 1, 500_000, 0, estimated_cost_usd=0, cost_status="estimated")
        self.call("4", "gemini", "gemini-3.5-flash", 2, 2_000_000, 0)
        rows, _bills, paid = self.assert_adds_up()
        money = {r["model"]: r["usd"] for r in rows}
        self.assertAlmostEqual(money["claude-a"], 2.5)
        self.assertAlmostEqual(money["claude-b"], 4.5)
        self.assertEqual(money["claude-c"], 0, "the core says this one was free")
        self.assertAlmostEqual(paid, 2.5 + 4.5 + 3.0)

    def test_free_priced_rows_alone_go_by_the_tariff_as_the_card_does(self):
        self.call("1", "anthropic", "claude-a", 1, 1_000_000, 0, estimated_cost_usd=0, cost_status="estimated")
        self.call("2", "anthropic", "claude-b", 1, 1_000_000, 0)
        self.assertAlmostEqual(self.assert_adds_up()[2], 6.0)

    def test_the_real_bill_wins_and_the_difference_has_its_own_row(self):
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"][0]["cost_cache"] = "cache/bill.json"
        self.use(conf)
        self.call("1", "anthropic", "claude-a", 1, 1_000_000, 0)
        for real in (10.0, 1.0):
            (self.home / "cache" / "bill.json").write_text(json.dumps(
                {"source": "csv", "usd_30d": real, "usd_7d": 0, "data_through": self.iso(DAY)[:10]}), encoding="utf-8")
            _rows, bills, paid = self.assert_adds_up()
            self.assertAlmostEqual(paid, real)
            self.assertAlmostEqual(bills[0]["usd"], real - 3.0)
            self.assertIn(f"Total ≈${real:.2f} ", text(gen_models.build()))
            self.assertRegex(text(gen_usage.build()[0] + gen_usage.build()[1]), rf"Paid fallback ≈\${real:.2f}\b", "and so says Economics")
            self.assertIn("Difference with the real bill of Claude " + ("+$7.00" if real > 3 else "−$2.00"), text(gen_models.build()))

    def test_subscription_and_free_keys_are_not_money(self):
        self.call("1", "openai-codex", "gpt-test", 5, 9_000_000, 0, cost_status="included")
        self.call("2", "gemini", "gemini-2.5-flash", 2, 9_000_000, 0)
        self.call("3", "mystery", "m-1", 7, 9_000_000, 0, estimated_cost_usd=99, cost_status="estimated")
        self.session("4", provider=None, model=None, calls=1)
        page = text(gen_models.build())
        self.assertRegex(page, r"gpt-test Primary in the subscription 5 ")
        self.assertRegex(page, r"gemini-2.5-flash free key free 2 ")
        self.assertRegex(page, r"m-1 not described in the settings — 7 9.0M 0 0")
        self.assertRegex(page, r"model not named not described in the settings — 1 ")
        self.assertRegex(page, r"Total ≈\$0.00 15 27.0M 0 0")
        self.assertNotIn("$99", page)

    def test_a_chat_that_changed_models_is_split_between_them(self):
        self.session("1", calls=30)
        self.usage("1", calls=20, input_tokens=2000)
        self.usage("1", "anthropic", "claude-a", calls=10, input_tokens=1000, estimated_cost_usd=4.5, cost_status="estimated")
        self.usage("1", "anthropic", "claude-a", calls=2, input_tokens=10, task="vision", estimated_cost_usd=0.5)
        rows, _bills, paid = self.assert_adds_up()
        self.assertEqual({r["model"]: r["calls"] for r in rows}, {"gpt-test": 20, "claude-a": 12})
        self.assertAlmostEqual(paid, 5.0)

    def test_the_tail_is_folded_but_still_counted(self):
        for n in range(12):
            self.call(str(n), "anthropic", f"claude-{n:02d}", 20 - n, 1_000_000, 0)
        page = text(gen_models.build())
        self.assertIn("…4 more models", page)
        self.assertRegex(page, r"Total ≈\$36.00 174 12.0M 0 0")


class FactsCaptionTests(HomeCase):
    @staticmethod
    def snapshot(live, dim, ended=0, floor=0.3, limits=None):
        facts = ([{"id": n, "status": "current", "weak": []} for n in range(live)]
                 + [{"id": 100 + n, "status": "current", "weak": ["low_trust"]} for n in range(dim)]
                 + [{"id": 200 + n, "status": "ended"} for n in range(ended)])
        return {"SNAP": {"ranking": {"min_trust": floor} if floor is not None else None, "limits": limits}, "FACTS": facts}

    def caption(self, stored, snap):
        return build.facts_caption(stored, gen_memory_map.recallable(snap))

    def test_both_numbers_stand_on_the_tile(self):
        self.assertEqual(self.caption(20, self.snapshot(13, 7)), "stored; the agent can recall 13")
        self.assertEqual(self.caption(20, self.snapshot(13, 5, ended=2)), "stored; the agent can recall 13")
        self.assertEqual(self.caption(13, self.snapshot(13, 0)), "the agent can recall all of them")

    def test_nothing_is_promised_when_nobody_knows(self):
        cut = {"facts": {"shown": 13, "total": 90}}
        for snap in (None, self.snapshot(13, 7, floor=None), self.snapshot(13, 7, limits=cut), self.snapshot(30, 0)):
            self.assertEqual(self.caption(20, snap), "all that is stored; search may not find a part of it")
        self.assertEqual(self.caption(None, None), "holographic · SQLite")

    def test_two_stores_do_not_meet_in_one_caption(self):
        """The tile counts memory_store.db; a map of another store knows nothing about those facts."""
        (self.home / "config.yaml").write_text("memory:\n  provider: holographic\n", encoding="utf-8")
        db = sqlite3.connect(self.home / "memory_store.db")
        db.execute("CREATE TABLE facts(id INTEGER)")
        db.executemany("INSERT INTO facts VALUES (?)", [(n,) for n in range(20)])
        db.commit()
        db.close()
        for store, said in (("memory_store.db", True), (str(self.home / "memory_store.db"), True), ("other.db", False)):
            cfg = self.use({"views": {"config_map": False, "memory_map": True}, "memory_map": {"store": store}})
            with mock.patch.object(gen_memory_map, "load", return_value=(self.snapshot(13, 7), None)), mock.patch("sys.stderr"):
                page = build.build_all(cfg, out_dir=self.home / "public")[0].read_text(encoding="utf-8")
            self.assertEqual("the agent can recall 13" in page, said, store)


if __name__ == "__main__":
    unittest.main()
