"""What the page says at a glance: how old it is, what is fine, how the last days went, how much room is left.

Each of these can lie quietly: a page nobody rebuilds looks healthy for ever, a check that was not made can end up among
the green ones, and a day Hermes has forgotten can look like a day without failures.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw
from test_attention import SKIPPED, LedgerCase  # noqa: E402
from test_honest_numbers import DAY, HOUR, HomeCase, Usage, text  # noqa: E402
from test_tool_failures import ToolCase, terminal  # noqa: E402

from hermes_dashboard import build, gen_attention, gen_chats, gen_cron_history, gen_tool_failures, render, sysinfo  # noqa: E402
from hermes_dashboard.common import tz  # noqa: E402
from hermes_dashboard.strip import day_strip  # noqa: E402

GB = 1024 ** 3


def good(html: str) -> list[str]:
    block = re.search(r'<div class="att-ok".*?</div>', html)
    return re.findall(r"<span>(.*?)</span>", block.group(0)) if block else []


class TheAgeOfThePage(HomeCase):
    def page(self, crontab=()) -> str:
        self.use({"i18n": {"languages": ["en"]}, "views": {"connectors": False, "config_map": False}})
        out = self.home / "public"
        with mock.patch.object(sysinfo, "crontab_lines", return_value=list(crontab)), contextlib.redirect_stderr(io.StringIO()):
            build.build_all(self.cfg, out_dir=out)
        return (out / "index.html").read_text(encoding="utf-8")

    def test_the_page_carries_the_moment_and_the_rhythm_of_its_build(self):
        """The reader's clock does the rest, so a page nobody rebuilds grows old by itself."""
        before = int(time.time())
        for line in ("$HOME/.hermes/hermes-dashboard/bin/hermes-dashboard build", "$HOME/.hermes/hermes-agent-dashboard/bin/hermes-agent-dashboard build", "dashboard-gen.sh"):
            page = self.page(["*/30 * * * * " + line])
            built, every = map(int, re.search(r"var built = (\d+), every = (\d+)", page).groups())
            self.assertTrue(before <= built <= time.time())
            self.assertEqual(every, 30, line)
        self.assertIn("every = 0", self.page(), "a rhythm nobody knows is not invented")

    def test_the_warning_is_hidden_until_the_page_is_old(self):
        page = self.page()
        self.assertRegex(page, r'<div class="stale" id="stale" hidden>')
        self.assertRegex(page, r'<div class="card full attn".*?data-fresh', "the age stands in the first block of the page")


    @unittest.skipUnless(shutil.which("node"), "the script of the page needs node to run")
    def test_an_abandoned_page_says_so_itself(self):
        """The real script with the clock moved: a page of a stopped build must not look healthy."""
        program = """
          const vm = require("vm"), src = require("fs").readFileSync(0, "utf8");
          const run = (minutes) => { const age = {classList: {toggle: (_c, on) => { age.old = on; }}}, note = {hidden: true};
            vm.runInNewContext(src, {Date: {now: () => (BUILT + minutes * 60) * 1000}, setInterval: () => 0, Math,
              document: {querySelectorAll: () => [age], getElementById: () => note}});
            return [age.textContent, age.old, note.hidden]; };
          console.log(JSON.stringify(AGES.map(run)));"""

        def at(every: int, *ages: int) -> list:
            js = program.replace("BUILT", "1000000").replace("AGES", json.dumps(ages))
            done = subprocess.run(["node", "-e", js], input=render.fresh_script(1000000, every), capture_output=True, text=True, encoding="utf-8", timeout=30)
            return json.loads(done.stdout)

        self.assertEqual(at(30, 0, 12, 90, 91, 4400), [["updated just now", False, True], ["updated 12 min ago", False, True],
                         ["updated 1 h ago", False, True], ["updated 1 h ago", True, False], ["updated 3 d 1 h ago", True, False]])
        self.assertEqual([hidden for _text, _old, hidden in at(0, 25 * 60, 27 * 60)], [True, False], "a daily build is not late after a day")


class TheRememberedLanguage(HomeCase):
    @unittest.skipUnless(shutil.which("node"), "the script of the page needs node to run")
    def test_each_page_opens_itself_in_the_language_the_reader_chose(self):
        """The capability map used to send its reader to the overview."""
        self.use({"i18n": {"default": "en", "languages": ["en", "ru"]}, "views": {"config_map": False}})
        out = self.home / "public"
        with contextlib.redirect_stderr(io.StringIO()):
            build.build_all(self.cfg, out_dir=out)
        program = """
          const vm = require("vm"), went = [];
          const location = {hash: "#cost", replace: (to) => went.push(to)}, localStorage = {getItem: (k) => /lang/.test(k) ? "ru" : null};
          for (const js of JSON.parse(require("fs").readFileSync(0, "utf8")))
            vm.runInNewContext(js, {location, localStorage, matchMedia: () => ({matches: false}), document: {documentElement: {dataset: {}, setAttribute() {}}}});
          console.log(JSON.stringify(went));"""
        for page, target in (("index.html", "index.ru.html#cost"), ("connectors.html", "connectors.ru.html#cost")):
            head = (out / page).read_text(encoding="utf-8").split("</head>")[0]
            done = subprocess.run(["node", "-e", program], input=json.dumps(re.findall(r"<script>(.*?)</script>", head, re.S)),
                                  capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(json.loads(done.stdout or "null"), [target], done.stderr)


class WhatIsFine(LedgerCase):
    def setUp(self):
        super().setUp()
        hw.keys(self.home, openai_codex=[""])

    def test_a_check_with_a_problem_is_not_among_the_fine_ones(self):
        self.ledger(("a", "completed", HOUR, {"sent": "delivered"}))
        quiet = good(self.attention())
        for name in ("Gateway", "Server disk", "Server memory", "Cron jobs", "Delivery to the chats", "Approvals"):
            self.assertIn(name, quiet)
        self.jobs(self.job("a", "morning brief", last_status="error"), self.job("b", "weekly digest"))
        self.assertNotIn("Cron jobs", good(self.attention()))
        self.assertIn("Delivery to the chats", good(self.attention()))
        self.jobs(self.job("a", "morning brief", last_status="delivery_failed", last_delivery_error="x"))
        self.assertNotIn("Delivery to the chats", good(self.attention()))
        self.assertNotIn("Server disk", good(self.attention(disk=96)))
        self.assertNotIn("Gateway", good(self.attention(gateway="no")))

    def test_what_nobody_checked_is_not_called_fine(self):
        self.assertNotIn("Cron jobs", good(self.attention()), "without the ledger skipped runs are unknown")
        self.ledger(("a", "completed", HOUR, {}))
        self.assertNotIn("Server memory", good(self.attention(ram=None)))
        self.assertNotIn("Gateway", good(self.attention(gateway="na")))
        self.assertNotIn("Command scanner", good(self.attention()), "it is not set up here")
        self.assertNotIn("Subscription quota", good(self.attention()), "there is no quota here")
        (self.home / "cron" / "jobs.json").write_text('{"jobs": [', encoding="utf-8")
        self.assertFalse({"Cron jobs", "Delivery to the chats"} & set(good(self.attention())))


    def test_the_line_and_the_tiles_agree(self):
        """At 85% the memory tile says "running out": the line below must not call it fine at that moment."""
        self.assertIn("Server memory", good(self.attention(ram=84)))
        self.assertNotIn("Server memory", good(self.attention(ram=90)))

    def test_a_quota_that_is_used_up_is_said_with_its_reset(self):
        window = {"label": "weekly window", "left": 0, "reset": self.now + 2 * DAY, "enough": False, "runs_out": None}
        data = gen_attention.collect("ok", 50, 50, None, {}, [], self.now, quota=[window])
        block = text(gen_attention.build(data))
        self.assertIn("The subscription quota is used up (weekly window); it resets on "
                      + datetime.fromtimestamp(self.now + 2 * DAY, tz()).strftime("%d.%m %H:%M"), block)

    def test_a_quota_is_fine_only_when_the_forecast_says_so(self):
        """An old snapshot, a quota that is used up and too little history are three ways of not knowing it is fine."""
        def shown(*enough):
            data = gen_attention.collect("ok", 50, 50, None, {}, [], self.now, quota=[{"label": "weekly window", "left": 50, "reset": None, "enough": e, "runs_out": None} for e in enough])
            return "Subscription quota" in good(gen_attention.build(data))

        self.assertTrue(shown(True, True))
        for windows in ((None,), (False,), (True, None), (True, False), ()):
            self.assertFalse(shown(*windows), windows)


class TheLastDays(LedgerCase):
    def strips(self) -> dict:
        html = gen_cron_history.card(gen_cron_history.read_ledger(), self.now)
        table = re.search(r'<table class="jtab">.*?</table>', html)
        rows = re.findall(r"<tr><td>(.*?)</td>.*?(<span class=\"dstrip\".*?</span>)</td><td>(\d+)</td><td><b[^>]*>(\d+%)</b>", table.group(0)) if table else []
        return {text(name): (re.findall(r"<i[^>]*>", strip), int(n), pct) for name, strip, n, pct in rows}

    def test_a_forgotten_day_is_not_a_quiet_one(self):
        """Hermes keeps the last 1000 runs. Before the first of them nothing is known, after it no run means no run."""
        self.ledger(("a", "completed", 3 * DAY, {}), ("a", "completed", 0, {}))
        days, total, _pct = self.strips()["morning brief"]
        self.assertEqual(len(days), 7)
        self.assertEqual([('class="na"' in d, 'class="z"' in d) for d in days],
                         [(True, False)] * 3 + [(False, False), (False, True), (False, True), (False, False)])
        self.assertEqual(total, 2)

    def test_one_failure_is_never_rounded_away(self):
        self.ledger(*[("a", "completed", 60 + n, {}) for n in range(300)], ("a", "failed", 30, {}), ("b", "completed", 60, {}))
        days, total, pct = self.strips()["morning brief"]
        self.assertEqual((total, pct), (301, "99%"))
        self.assertRegex(days[-1] + days[-2], r"--bad:(2[5-9]|[3-9]\d)%", "and the column shows it")
        self.assertEqual(self.strips()["weekly digest"][2], "100%")
        self.assertEqual(list(self.strips()), ["morning brief", "weekly digest"], "trouble comes first")

    def test_what_did_not_run_or_did_not_arrive_is_trouble_and_what_was_stopped_is_not(self):
        self.ledger(("a", "missed", HOUR, {"error": SKIPPED.format(n=3)}), ("a", "completed", HOUR, {"sent": "delivered"}),
                    ("b", "completed", HOUR, {"sent": "failed"}), ("b", "completed", HOUR, {}), ("b", "cancelled", HOUR, {}))
        rows = self.strips()
        self.assertEqual(rows["morning brief"][1:], (4, "25%"))
        self.assertEqual(rows["weekly digest"][1:], (2, "50%"))


    def test_a_skipped_run_stands_on_the_day_it_was_due(self):
        """The ledger writes "missed" when the scheduler wakes up, which can be days after the run was due."""
        self.ledger(("a", "completed", 5 * DAY, {}), ("a", "missed", HOUR, {"error": SKIPPED.format(n=1), "due": self.iso(3 * DAY)}))
        days, _n, _pct = self.strips()["morning brief"]
        self.assertEqual([k for k, d in enumerate(days) if "--bad:100%" in d], [3])


class ToolsByDay(ToolCase):
    def test_the_columns_add_up_and_end_today(self):
        self.repeat(terminal("x: command not found", 127), times=4, newest=0)
        row, = self.rows()
        self.assertEqual(sum(n for _day, n in row["by_day"]), 4)
        self.assertEqual(row["by_day"][-1], (datetime.fromtimestamp(self.now, tz()).date(), 1))
        self.assertEqual(row["by_day"][0][0], (datetime.fromtimestamp(self.now, tz()) - timedelta(days=14)).date())
        self.assertIn("on 4 days", text(gen_tool_failures.card([row])))


    def test_the_strip_does_not_take_a_class_that_is_in_use(self):
        """The first version was called `.ds`, as the descriptions of the capability map: they were squeezed to 22px."""
        name = re.search(r'class="([\w-]+)"', day_strip([None], "")).group(1)
        for source in (render.ASSETS.parent / "hermes_dashboard").glob("*.py"):
            if source.name != "strip.py":
                self.assertNotRegex(source.read_text(encoding="utf-8"), rf'class="[^"]*\b{name}\b', source.name)


class ALockedDatabase(HomeCase):
    def test_the_tabs_are_drawn_without_numbers(self):
        """The agent is writing, state.db answers "locked": every tab still opens, with a dash and not with a zero."""
        self.use({"i18n": {"languages": ["en"]}, "views": {"connectors": False, "config_map": False}})
        out, err = self.home / "public", io.StringIO()
        with mock.patch.object(build, "collect_kpis", side_effect=sqlite3.OperationalError("database is locked")), contextlib.redirect_stderr(err):
            build.build_all(self.cfg, out_dir=out)
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="v-over"', page)
        self.assertIn("Sessions · 7 days — ", text(page))


class RoomOnTheServer(HomeCase):
    def test_the_tiles_say_what_is_left_in_the_language_of_the_page(self):
        self.use({"i18n": {"languages": ["en", "ru"]}, "views": {"connectors": False, "config_map": False}})
        out = self.home / "public"
        with mock.patch("shutil.disk_usage", return_value=Usage(100 * GB, 90 * GB, 10 * GB)), \
                mock.patch.object(sysinfo, "loadavg", return_value="9.0 9.0 9.0"), mock.patch.object(sysinfo, "cores", return_value="4"), \
                contextlib.redirect_stderr(io.StringIO()):
            build.build_all(self.cfg, out_dir=out)
        en, ru = (text((out / name).read_text(encoding="utf-8")) for name in ("index.html", "index.ru.html"))
        self.assertIn("10 GB free of 100 used 90% · running out", en)
        self.assertIn("overloaded 9.0 9.0 9.0", en)
        self.assertIn("10 ГБ свободно из 100 занято 90% · заканчивается", ru)


class RequestsByChat(HomeCase):
    def test_a_renamed_chat_is_one_chat(self):
        """Every session keeps the title the chat had then. The page goes by the chat and shows its newest title."""
        for sid, title, ago, calls in (("a", "Garden club", 3 * DAY, 4), ("b", "Garden & pantry", DAY, 5), ("c", "Garden club", 2 * DAY, 6)):
            self.insert("sessions", id=sid, source="telegram", model="gpt-test", billing_provider="openai-codex", started_at=self.now - ago,
                        api_call_count=calls, chat_id="-100500", chat_type="group", display_name=title)
        self.insert("sessions", id="d", source="telegram", model="gpt-test", billing_provider="openai-codex", started_at=self.now - DAY,
                    api_call_count=2, chat_id="-100501", chat_type="group", display_name="Neighbours")
        rows = re.findall(r'class="blab">([^<]*)<.*?class="bval">([^<]*)<', gen_chats.card(30))
        self.assertEqual(rows, [("Garden &amp; pantry", "15 · 3 sess."), ("Neighbours", "2 · 1 sess.")])


class ColourOfAnEdge(unittest.TestCase):
    def test_a_plain_number_is_not_painted_as_healthy(self):
        """"40 sessions" is neither good nor bad. Green stands for a check that passed."""
        css = (render.ASSETS / "style.css").read_text(encoding="utf-8")
        plain = re.search(r"\n\.kpi::before\{[^}]*background:([^;}]+)", css).group(1)
        fine = re.search(r"\.kpi\.ok::before\{background:([^;}]+)", css).group(1)
        self.assertNotEqual(plain, fine)


if __name__ == "__main__":
    unittest.main()
