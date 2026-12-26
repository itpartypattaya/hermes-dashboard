"""What the two reviews of the periods and the look through the callers found: every test is a situation that went wrong."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_honest_numbers import DAY, text  # noqa: E402
from test_periods import PeriodCase, shown, usd  # noqa: E402

from hermes_dashboard import build, common, gen_cron, gen_models, gen_usage, usage_history  # noqa: E402


class Faults(PeriodCase):
    def bill(self, name="anthropic_cost.json", **cost):
        path = self.home / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict({"source": "admin_api", "data_through": self.utc(1)}, **cost)), encoding="utf-8")

    @staticmethod
    def utc(days: int) -> str:
        return (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()

    def test_the_cards_of_the_scheduled_jobs_outlive_the_first_history(self):
        """They opened state.db by themselves, without the history their query now reads, and vanished after one build."""
        self.session("cron_aaa_20261201_030000", "cron", ago=DAY, calls=4, input_tokens=700)
        self.usage("cron_aaa_20261201_030000", calls=4, first=DAY, input_tokens=700)
        before = text(gen_cron.job_telemetry_card()), gen_cron.cron_db_stats()
        self.assertIn("nightly dream", before[0])
        self.record()
        self.assertEqual((text(gen_cron.job_telemetry_card()), gen_cron.cron_db_stats()), before)

    def test_a_bill_nobody_can_read_does_not_cost_the_conversations(self):
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"][0]["cost_cache"] = "cache/broken.json"
        self.use(conf)
        self.talk("a", 40, 1.0)
        said = io.StringIO()
        for broken in ([{"date": self.utc(2), "usd": "unknown"}], ["x"], [{"date": "soon", "usd": 1}]):
            self.bill("cache/broken.json", buckets=broken, usd_30d=1)
            with contextlib.redirect_stderr(said):
                self.record()
        self.assertIn("broken.json", said.getvalue())
        self.forget("a")
        self.assertRegex("\n".join(self.kept()), r"claude-sonnet-5")

    def test_a_bill_from_the_far_future(self):
        """"9999-12-25" by a slip of the hand: millions of days without spending, and no usage is ever estimated again."""
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"][0]["cost_cache"] = "cache/cost.json"
        self.use(conf)
        self.bill("cache/cost.json", usd_30d=1, buckets=[{"date": self.utc(3), "usd": 1.0}], data_through=self.utc(-400))
        self.record()
        with contextlib.closing(sqlite3.connect(self.cfg.cache / usage_history.FILE)) as db:
            self.assertEqual(db.execute("SELECT count(*), max(date) FROM kept_bills").fetchone(), (4, self.utc(0)))

    def pages(self) -> tuple:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            build.build_all(self.cfg, out_dir=self.home / "out")
        return (self.home / "out" / "index.html").read_text(encoding="utf-8"), said.getvalue()

    def test_a_history_damaged_in_the_middle(self):
        """The first page of the file is whole, so it opens; every query fails. The page needs state.db only, and the next days are kept again."""
        for i in range(60):
            self.talk(f"t{i}", 1 + i, 0.5, chat_id="-1", chat_type="group", display_name="Garden club" * 20)
        self.record()
        path = self.cfg.cache / usage_history.FILE
        whole = path.read_bytes()
        self.assertGreater(len(whole), 4 * 4096)
        for broken in (whole[:4096] + b"\xff" * (len(whole) - 4096), whole[:8192] + b"x" * 100):
            with self.subTest(len=len(broken)):
                path.write_bytes(broken)
                page, said = self.pages()
                self.assertRegex(shown(page, 30), r"Paid fallback ≈\$(?:14\.50|15\.00)")
                self.assertRegex(shown(page, 0), r"Paid fallback ≈\$30\.00")
                self.assertIn("usage-history", said, "the log says that something was lost")
                aside = [p for p in path.parent.iterdir() if ".damaged" in p.name]
                self.assertIn(broken, [p.read_bytes() for p in aside], "put aside, not thrown away")
                self.assertNotIn("usage-history", self.pages()[1], "and the next build is an ordinary one")
                self.forget("t59")
                self.assertRegex(shown(self.pages()[0], 0), r"Paid fallback ≈\$30\.00")
                self.talk("t59", 60, 0.5)

    def test_a_busy_history_is_not_a_damaged_one(self):
        self.talk("a", 3, 1.0)
        self.record()
        path = self.cfg.cache / usage_history.FILE
        real = sqlite3.connect
        with contextlib.closing(real(path, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            with mock.patch.object(usage_history.sqlite3, "connect", lambda *a, **kw: real(*a, **dict(kw, timeout=0.1))), self.assertRaises(sqlite3.OperationalError):
                self.record()
            other.execute("ROLLBACK")
        self.assertEqual([p.name for p in path.parent.iterdir() if ".damaged" in p.name], [])

    def test_one_period_that_fails_leaves_the_others(self):
        self.talk("a", 3, 1.0)
        real, said = gen_usage.fixed_costs, io.StringIO()

        def odd(prim, plans, days):
            if not days:
                raise ZeroDivisionError("only over all time")
            return real(prim, plans, days)
        with mock.patch.object(gen_usage, "fixed_costs", odd), contextlib.redirect_stderr(said):
            page = "".join(gen_usage.build())
        self.assertRegex(shown(page, 30), r"Paid fallback ≈\$1\.00")
        self.assertRegex(shown(page, 7), r"Paid fallback ≈\$1\.00")
        self.assertIn("could not be counted", shown(page, 0))
        self.assertIn("only over all time", said.getvalue())

    def test_a_build_the_system_kills_in_the_middle_of_writing(self):
        """Not an exception that Python can tidy up after: the process is gone with the file open."""
        self.talk("a", 40, 1.0)
        self.record()
        before = self.kept()
        for i in range(300):
            self.session(f"b{i}", provider="anthropic", model="claude-sonnet-5", ago=41 * DAY, calls=1, display_name="x" * 9000)
        code = ("import os\nfrom hermes_dashboard import config, usage_history\nconfig.set_current(config.Config({}))\n"
                "usage_history._tools = lambda db: os._exit(9)\nusage_history.record()\n")
        ran = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent, env=dict(os.environ, HERMES_HOME=str(self.home)))
        self.assertEqual(ran.returncode, 9)
        self.assertRegex(shown("".join(gen_usage.build()), 30), "Economics", "a page that is built before the next note")
        self.assertEqual(self.kept(), before)
        self.record()
        self.assertGreater(len(self.kept()), len(before) + 299)

    def test_a_time_that_is_no_time(self):
        """Milliseconds where Hermes has seconds: SQLite has no day for it."""
        self.talk("a", 3, 1.0)
        self.session("ms", ago=0, calls=1)
        self.sql(("UPDATE sessions SET started_at = ? WHERE id = 'ms'", (time.time() * 1000,)))
        page = "".join(gen_usage.build())
        for days in (7, 30, 0):
            self.assertRegex(shown(page, days), r"Paid fallback ≈\$1\.00")

    def test_two_bills_with_one_file_name_are_two_bills(self):
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"] = [{"id": "anthropic", "label": "A", "cost_cache": "one/cost.json"}, {"id": "xai", "label": "B", "cost_cache": "two/cost.json"}]
        self.use(conf)
        self.talk("a", 3, 1.0)
        for name, money in (("one", 3.0), ("two", 8.0)):
            self.bill(f"{name}/cost.json", usd_30d=money, usd_7d=money, buckets=[{"date": self.utc(d), "usd": money if d == 3 else 0} for d in range(5, 0, -1)])
        self.record()
        page = shown("".join(gen_usage.build()), 0)
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 11.0)

    def test_a_bill_that_does_not_speak_of_the_week(self):
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"][0]["cost_cache"] = "cache/cost.json"
        self.use(conf)
        self.talk("a", 3, 1.0)
        self.bill("cache/cost.json", usd_30d=5.0)
        page = "".join(gen_usage.build())
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", shown(page, 7)), 1.0, msg="the estimate, not a real $0")
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", shown(page, 30)), 5.0)

    def test_a_row_hermes_has_corrected_is_not_kept_twice(self):
        self.talk("a", 40, 5.0)
        self.record()
        self.sql("UPDATE session_model_usage SET model = 'claude-sonnet-5-5' WHERE session_id = 'a'")
        self.record()
        self.forget("a")
        self.assertRegex(shown(gen_models.build(), 0), r"Total ≈\$5\.00 1 ")

    def test_money_from_before_the_subscription(self):
        """A key of Anthropic until autumn, a plan since: the last month shows a subscription, all time still has the old bill."""
        (self.home / "config.yaml").write_text("model:\n  default: glm-5.2\n  provider: zai\n", encoding="utf-8")
        self.use({})
        for sid, days, status, cost in (("old", 80, "estimated", 7.0), ("new", 3, "included", 0.0)):
            self.session(sid, provider="zai", model="glm-5.2", ago=days * DAY, calls=2, input_tokens=1000)
            self.usage(sid, "zai", "glm-5.2", calls=2, first=days * DAY, input_tokens=1000, estimated_cost_usd=cost, cost_status=status)
        self.assertEqual(common.primary()["billing"], "subscription")
        page = "".join(gen_usage.build()) + gen_models.build()
        part = shown(page, 0)
        self.assertAlmostEqual(usd(r"Economics · all time, since [\d.]+ (?:real money|incomplete) ≈ \$([\d.]+)", part), 7.0)
        self.assertAlmostEqual(usd(r"Total [^≈]*≈\$([\d.]+):", part), 7.0)
        self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+) 4 ", part), 7.0)
        self.assertIn("Paid share 50%", part)
        self.assertIn("Total ≈$0.00 2 ", shown(page, 30))

    def test_the_peak_is_a_day_of_the_chart(self):
        """Thirty days ago to the minute is one date more than the thirty columns."""
        self.talk("edge", 29.999, tokens=9_000_000)
        self.talk("a", 3, tokens=50_000)
        page = shown(gen_usage.build()[1], 30)
        first = (common.today() - timedelta(days=29)).isoformat()
        edge = datetime.fromtimestamp(self.now - 29.999 * DAY, common.tz()).date().isoformat()
        if edge >= first:
            self.skipTest("just after midnight the two dates are one")
        self.assertRegex(page, r"Peak · \d\d\.\d\d 50K")

    @unittest.skipUnless(os.name == "posix", "the bits of a file exist on posix only")
    def test_a_file_that_was_there_with_other_rights(self):
        path = self.cfg.cache / usage_history.FILE
        path.write_bytes(b"")
        path.chmod(0o644)
        self.talk("a", 3)
        self.record()
        self.assertEqual(path.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
