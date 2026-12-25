"""The cards of background tasks, answers, unused skills, advice and the quota forecast, together on the page.

Each card is tested in its own file; here is what only a whole build can show: every link leads to a card
that exists, one lost source costs one card, and a private text does not reach any page.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "tools"))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
import make_demo  # noqa: E402

from hermes_dashboard import gen_attention, i18n  # noqa: E402

CARDS = ("advice", "quota", "helpers", "answers", "skilluse")
MARK = "zebra-crossing-77"


class WholePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)

    def build(self, name, spoil=lambda home: None):
        home, out = self.root / name / "home", self.root / name / "out"
        make_demo.build_home(home)
        spoil(home)
        r = subprocess.run([sys.executable, "-m", "hermes_dashboard.build", "--config", str(home / "dashboard" / "dashboard.json"),
                            "--out", str(out)], env=dict(os.environ, HERMES_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8"),
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("[section]", r.stderr)
        return {p.name: p.read_text(encoding="utf-8") for p in out.glob("*.html")}, r.stderr

    def test_every_card_is_there_once_and_every_link_finds_its_card(self):
        def spoil(home):
            import sqlite3
            db = sqlite3.connect(home / "state.db")
            db.execute("UPDATE state_meta SET value = replace(value, '\"final_response\": \"demo\"', ?)",
                       ('"error": "%s", "final_response": "%s"' % (MARK, MARK),))
            changed = db.execute("SELECT count(*) FROM state_meta WHERE value LIKE ?", ("%" + MARK + "%",)).fetchone()[0]
            db.execute("UPDATE messages SET content = content || ? WHERE role = 'user'", (MARK,))
            db.commit()
            db.close()
            self.assertGreater(changed, 100, "the mark must really be in the data")
        pages, log = self.build("whole", spoil)
        for name in ("index.html", "index.ru.html"):
            page = pages[name]
            cost = page.split('id="v-cost"', 1)[1].split("</section>", 1)[0]
            for card in CARDS:
                self.assertEqual(cost.count(f'id="{card}"'), 1, (name, card))
            links = set(re.findall(r'data-go="(\w+)" data-at="(\w+)"', page))
            self.assertGreaterEqual({at for _view, at in links}, {"quota", "helpers"}, name)
            for view, at in links:
                section = page.split(f'id="v-{view}"', 1)[1].split("</section>", 1)[0]
                self.assertEqual(section.count(f'id="{at}"'), 1, (name, view, at))
        for name, page in pages.items():
            self.assertNotIn(MARK, page, name)
        self.assertNotIn(MARK, log)

    def test_a_lost_source_is_said_and_costs_only_its_card(self):
        def spoil(home):
            (home / "skills" / ".usage.json").write_text('{"receipt-ocr": {"use_co', encoding="utf-8")
            (home / "state.db").unlink()
            (home / "cache" / "quota.json").unlink()
        page = self.build("lost", spoil)[0]["index.html"]
        for card in ("answers", "skilluse", "helpers"):
            self.assertEqual(page.count(f'id="{card}"'), 1, card)
            self.assertIn('p-part">no data<', page.split(f'id="{card}"', 1)[1][:600], card)
        advice = page.split('id="advice"', 1)[1].split('<div class="sec"', 1)[0]
        self.assertIn("Not checked: subscription quota, background tasks, tool failures, step limit, unused skills.", advice)
        attention = page.split('id="attention"', 1)[1].split('id="tiles"', 1)[0]
        self.assertRegex(attention, "Not checked: .*subscription quota")


class QuotaRowTests(unittest.TestCase):
    def setUp(self):
        i18n.set_lang("en")
        self.now = 1_790_000_000.0

    def rows(self, quota):
        jobs = {"overdue": [], "failed": [], "undelivered": [], "earlier": []}
        return gen_attention.items({"now": self.now, "gateway": "ok", "disk": 1, "ram": 1, "jobs": jobs, "skipped": [], "scanner": None,
                                    "pending": None, "tools": None, "quota": quota})

    def window(self, key, runs_out, reset):
        return {"key": key, "label": key, "left": 40.0, "enough": runs_out is None, "since": self.now - 86400,
                "runs_out": None if runs_out is None else self.now + runs_out * 3600, "reset": self.now + reset * 3600}

    def test_only_a_quota_that_ends_before_its_reset_asks_for_attention(self):
        self.assertEqual(self.rows([self.window("weekly", None, 90)]), [])
        self.assertEqual(self.rows(None), [])
        row, = self.rows([self.window("weekly", 50, 90), self.window("session", 1, 3)])
        self.assertIn(", 2 h before it resets", row["html"], "the window that ends first")
        self.assertIn("quota (session)", row["html"], "a week and five hours are different news")
        self.assertEqual((row["view"], row["at"]), ("cost", "quota"))
        row, = self.rows([self.window("session", -1, 3)])
        self.assertIn("should have run out by now", row["html"], "a moment in the past is not a forecast")


if __name__ == "__main__":
    unittest.main()
