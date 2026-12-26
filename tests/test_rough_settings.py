"""What people write into dashboard.json by hand, and where the home of an agent may lie: the page is built all the same,
and the log of the build says what is wrong."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import scratch  # noqa: E402
from test_honest_numbers import HomeCase  # noqa: E402
from hermes_dashboard import build, common, config, gen_cron, gen_cron_history  # noqa: E402


class ASectionOfTheWrongKind(HomeCase):
    def test_it_is_named_and_the_defaults_stand_in(self):
        for data, named in (({"providers": []}, "providers"), ({"providers": {"primary": "codex"}}, "providers.primary"),
                            ({"agent": "Ada"}, "agent"), ({"views": [1]}, "views")):
            with self.subTest(data):
                cfg = config.Config(data)
                self.assertTrue([e for e in cfg.validate() if e.startswith(f"{named} must be")], cfg.validate())
                self.assertEqual(cfg.get(named), config.Config({}).get(named))

    def test_the_tab_of_money_is_there(self):
        self.use({"providers": {"primary": "codex"}})
        self.session("a", calls=3)
        from hermes_dashboard import gen_usage
        self.assertIn("Economics", "".join(gen_usage.build()))

    def test_a_zone_may_be_just_a_name(self):
        self.assertFalse([e for e in config.Config({"timezone": "Asia/Bangkok"}).validate() if "timezone" in e])


class AZoneNobodyKnows(HomeCase):
    def log(self, zone) -> str:
        path = self.home / "dashboard.json"
        path.write_text(json.dumps({"timezone": zone}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(build, "build_all", return_value=[path]):
            build.main(["--config", str(path)])
        return err.getvalue()

    def test_the_log_names_it(self):
        """Days and hours are then those of the machine, which may be another continent."""
        for zone in ({"name": "Asia/Bangok"}, "Asia/Bangok"):
            self.assertIn("Asia/Bangok", self.log(zone))

    def test_nothing_to_say_about_an_offset(self):
        self.assertNotIn("timezone", self.log({"name": "Home", "offset_hours": 7}))
        self.assertNotIn("timezone", self.log({}))


class TheHomeOfTheAgent(HomeCase):
    def test_any_name_of_its_folder(self):
        """"#" and "%41" mean something in the address SQLite is given."""
        self.session("a")
        with contextlib.closing(sqlite3.connect(self.home / "cron" / "executions.db")) as db:
            db.execute("CREATE TABLE executions(job_id, status, started_at, finished_at, error, claimed_at)")
            db.commit()
        here = scratch.folder("hd-names-")
        for name in ("plain", "with#hash", "pct%41dir", "дом агента"):
            with self.subTest(name):
                shutil.copytree(self.home, here / name)
                os.environ["HERMES_HOME"] = str(here / name)
                config.set_current(config.Config({}))
                self.assertEqual(common.scalar("SELECT count(*) FROM sessions"), 1)
                self.assertIsNotNone(gen_cron_history.read_ledger())

    def test_a_state_db_that_does_not_open(self):
        """Another user owns it: the jobs are still in jobs.json, and the section shows them."""
        real = sqlite3.connect

        def denied(path, *a, **kw):
            if "state.db" in str(path):
                raise sqlite3.OperationalError("unable to open database file")
            return real(path, *a, **kw)
        with mock.patch("sqlite3.connect", denied):
            self.assertEqual(gen_cron.cron_db_stats(), (-1, -1))
            self.assertEqual(gen_cron.job_telemetry_card(), "")


if __name__ == "__main__":
    unittest.main()
