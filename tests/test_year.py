"""The calendar of a year: a cell is a day, its shade is how many answers the model gave on it.

What the owner must be able to rely on: a day is filled when the agent worked on it and not when the chat began; one answer is
one answer, however many copies Hermes keeps of it; what is not known does not look like a day without work.
"""
from __future__ import annotations

import contextlib
import io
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

from test_honest_numbers import DAY, text  # noqa: E402
from test_periods import PeriodCase, shown  # noqa: E402

from hermes_dashboard import build, common, gen_year, i18n, usage_history  # noqa: E402

CELL = re.compile(r'<i class="(a\d|no)"(?: title="([^"]*): (\d[^"]*)")?></i>')


class YearCase(PeriodCase):
    def setUp(self):
        super().setUp()
        for column in ("content", "tool_calls", "finish_reason", "reasoning", "display_kind"):
            self.sql(f"ALTER TABLE messages ADD COLUMN {column} TEXT")

    def answer(self, sid: str, days: float, finish: str | None = "stop", **kw):
        self.insert("messages", **{"session_id": sid, "role": "assistant", "timestamp": self.now - days * DAY, "content": "words",
                                   "finish_reason": finish, **kw})

    def card(self) -> str:
        self.cfg.memo = {}
        return gen_year.card()

    def days(self) -> dict:
        """{the date as the page writes it: how many answers}, the days without one left out."""
        return {d: int(n) for _shade, d, n in CELL.findall(self.card()) if d and int(n)}


class ADayIsTheDayOfTheAnswer(YearCase):
    def test_a_chat_of_three_weeks_fills_three_weeks(self):
        self.talk("long", 21, calls=22)
        for d in range(22):
            self.answer("long", d)
        self.record()
        self.assertEqual(self.days(), {self.day(d): 1 for d in range(22)})

    def test_the_day_is_the_owner_s(self):
        """23:30 and 00:30 of the owner are one day of UTC and two of theirs."""
        for hours in (7, -5, 5.5):
            with self.subTest(hours=hours):
                self.sql("DELETE FROM messages")
                (self.cfg.cache / usage_history.FILE).unlink(missing_ok=True)
                self.use(dict(self.conf, timezone={"offset_hours": hours}))
                night = datetime.now(timezone(timedelta(hours=hours))).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=3)
                for minutes in (-30, 30):
                    self.insert("messages", session_id="n", role="assistant", finish_reason="stop", timestamp=(night + timedelta(minutes=minutes)).timestamp())
                self.record()
                self.assertEqual(self.days(), {(night - timedelta(days=1)).strftime("%d.%m.%Y"): 1, night.strftime("%d.%m.%Y"): 1})

    def test_the_last_moment_of_a_day_is_that_day(self):
        """SQLite rounds a time to the next second when it makes a date of it."""
        midnight = datetime.now(common.tz()).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=3)
        self.insert("messages", session_id="n", role="assistant", finish_reason="stop", timestamp=midnight.timestamp() - 0.0002)
        self.record()
        self.assertEqual(self.days(), {(midnight - timedelta(days=1)).strftime("%d.%m.%Y"): 1})

    def test_another_zone_in_the_settings_moves_the_answers_and_adds_none(self):
        self.answer("a", 3)
        self.answer("a", 3.5)
        self.record()
        self.sql("DELETE FROM messages")
        for hours in (0, 12, -11):
            self.use(dict(self.conf, timezone={"offset_hours": hours}))
            self.record()
            zone = timezone(timedelta(hours=hours))
            want: dict = {}
            for d in (3, 3.5):
                day = datetime.fromtimestamp(self.now - d * DAY, zone).strftime("%d.%m.%Y")
                want[day] = want.get(day, 0) + 1
            self.assertEqual(self.days(), want, hours)


class OneAnswerIsCountedOnce(YearCase):
    def test_a_copy_left_by_the_compression_of_a_chat(self):
        self.answer("a", 2, "tool_calls", tool_calls='[{"id": 1}]', content="")
        self.answer("a", 2, "tool_calls", tool_calls='[{"id": 1}]', content="cut")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})

    def test_a_branch_of_a_chat(self):
        """/branch copies the answers into a new conversation, with their time."""
        for sid in ("a", "branch"):
            self.answer(sid, 2)
        self.answer("branch", 1)
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1, self.day(1): 1})

    def test_building_again(self):
        self.answer("a", 2)
        self.record()
        first = self.kept()
        self.record()
        self.assertEqual(self.kept(), first)
        self.assertEqual(self.days(), {self.day(2): 1})

    def test_a_deleted_chat_stays_and_one_that_goes_on_grows(self):
        self.answer("gone", 5)
        self.answer("on", 4)
        self.record()
        self.forget("gone")
        self.sql("DELETE FROM messages WHERE session_id = 'gone'")
        self.answer("on", 3)
        self.record()
        self.assertEqual(self.days(), {self.day(5): 1, self.day(4): 1, self.day(3): 1})


class WhatIsNotAnAnswer(YearCase):
    def test_what_people_wrote_and_what_a_tool_gave(self):
        self.answer("a", 2)
        self.answer("a", 2.01, None, role="user")
        self.answer("a", 2.02, None, role="tool")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})

    def test_a_message_hermes_wrote_down_after_sending_it(self):
        """gateway/mirror.py: the result of a job put into the chat it went to. No model has answered there."""
        self.answer("a", 2)
        self.answer("a", 1, None)
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})

    def test_the_hidden_mark_of_an_interruption(self):
        self.answer("a", 2, "interrupted", content="half an ans")
        self.answer("a", 1, "interrupted", content="", display_kind="hidden")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})

    def test_a_step_with_a_tool_and_a_thought_are_answers(self):
        self.answer("a", 3, None, tool_calls='[{"id": 1}]')
        self.answer("a", 2, None, reasoning="hm")
        self.answer("a", 1, None, tool_calls="[]")
        self.record()
        self.assertEqual(self.days(), {self.day(3): 1, self.day(2): 1})

    def test_a_time_that_is_none(self):
        self.answer("a", 2)
        for at in (None, "abc", "2026-12-01T10:00:00", self.now * 1000, self.now + 9 * DAY, 0, -5):
            self.insert("messages", session_id="a", role="assistant", finish_reason="stop", timestamp=at)
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})


class WhatIsNotKnown(YearCase):
    def test_before_the_data_is_not_a_day_without_work(self):
        self.answer("a", 10)
        self.answer("a", 7)
        self.record()
        shades = [m[0] for m in CELL.findall(self.card())]
        self.assertEqual(shades[-11:], ["a4", "a0", "a0", "a4"] + ["a0"] * 7)
        self.assertEqual(set(shades[:-11]), {"no"})
        self.assertGreaterEqual(len(shades), 365)
        page = text(self.card())
        self.assertIn(f"The first request here is of {self.day(10)}", page)
        self.assertIn("no data", page)

    def test_it_says_that_chats_deleted_earlier_are_missing(self):
        self.answer("a", 10)
        self.record()
        self.assertIn(f"Chats deleted in Hermes before {self.day(0)} are not counted", text(self.card()))

    def test_a_full_year_has_no_days_without_data(self):
        self.answer("a", 500)
        self.answer("a", 1)
        self.record()
        self.assertNotIn("no", [m[0] for m in CELL.findall(self.card())])
        self.assertNotIn("no data", text(self.card()))

    def test_no_answers_no_card(self):
        self.assertEqual(self.card(), "")
        self.record()
        self.assertEqual(self.card(), "")
        self.answer("a", 500)       # nothing in the year that is drawn
        self.record()
        self.assertEqual(self.card(), "")

    def test_no_journal_at_all(self):
        (self.home / "state.db").unlink()
        self.record()
        self.assertEqual(self.card(), "")


class TheShades(YearCase):
    def busy(self, *per_day):
        for d, n in enumerate(per_day, 1):
            for i in range(n):
                self.answer("a", d + i / 10000)
        self.record()

    def shade(self) -> dict:
        return {int(n): s for s, _d, n in CELL.findall(self.card()) if n}

    def test_a_busier_day_is_never_paler(self):
        self.busy(1, 2, 3, 5, 8, 13, 40, 90)
        shade = self.shade()
        order = [shade[n] for n in sorted(shade)]
        self.assertEqual(order, sorted(order))
        self.assertEqual((shade[0], shade[1], shade[90]), ("a0", "a1", "a4"))
        self.assertEqual(len(set(order)), 5)

    def test_the_busiest_day_is_the_brightest(self):
        for days in ((5,), (1, 1, 1, 100), (1, 2, 2, 3)):
            with self.subTest(days=days):
                self.sql("DELETE FROM messages")
                (self.cfg.cache / usage_history.FILE).unlink(missing_ok=True)
                self.busy(*days)
                self.assertEqual(self.shade()[max(days)], "a4")

    def test_one_huge_day_does_not_make_the_others_pale(self):
        self.busy(20, 30, 40, 50, 60, 70, 80, 900)
        shade = self.shade()
        self.assertGreater(len({shade[n] for n in (20, 30, 40, 50, 60, 70, 80)}), 2)

    def test_the_legend_has_a_place_for_every_number_and_no_empty_range(self):
        for days in ((5,), (5, 5, 5), (1, 2), (4, 4, 4, 9), (1, 2, 3, 4, 5, 6, 7, 8)):
            with self.subTest(days=days):
                self.sql("DELETE FROM messages")
                (self.cfg.cache / usage_history.FILE).unlink(missing_ok=True)
                self.busy(*days)
                html, shade = self.card(), self.shade()
                legend = re.findall(r'<span class="dot (a\d)"></span>([\d–+]+)', html)
                ranges = {}
                for name, words in legend:
                    low, _dash, high = words.partition("–")
                    ranges[name] = (int(low.rstrip("+")), int(high or 10 ** 9 if "+" in words else high or low))
                self.assertEqual(set(ranges), {s for s in shade.values()} | {"a0"})
                for n, name in shade.items():
                    self.assertTrue(ranges[name][0] <= n <= ranges[name][1], (n, name, ranges))
                tops = sorted(ranges.values())
                self.assertTrue(all(a[1] + 1 == b[0] for a, b in zip(tops, tops[1:])), tops)


class NotByColourAlone(YearCase):
    def test_the_numbers_and_the_months_can_be_read(self):
        for d in (0, 0.0001, 0.0002, 40):
            self.answer("a", d)
        self.record()
        page = text(self.card())
        self.assertRegex(page, r"Requests 4 Days with work 2 of 41 ")
        self.assertRegex(page, rf"Busiest day · {self.day(0, '%d.%m')} 3")
        months = re.findall(r"<tr><td>([^<]*)</td><td>(\d+)</td><td>(\d+)</td></tr>", self.card())
        ago = datetime.fromtimestamp(self.now - 40 * DAY, common.tz())      # 40 days are always another month
        self.assertEqual(months, [(datetime.now(common.tz()).strftime("%b %Y"), "3", "1"), (ago.strftime("%b %Y"), "1", "1")])

    def test_every_month_that_begins_in_the_calendar_has_its_name(self):
        for shift in range(0, 400, 3):
            end = datetime(2026, 1, 1).date() + timedelta(days=shift)
            with mock.patch.object(gen_year, "today", return_value=end), mock.patch.object(gen_year, "_counted", return_value=({end: 1}, end)):
                html = gen_year.card()
            start = end - timedelta(days=len(CELL.findall(html)) - 1)
            begun = [start + timedelta(days=i) for i in range((end - start).days + 1)]
            want = [(i // 7 + 1, d.strftime("%b")) for i, d in enumerate(begun) if d.day == 1 and i // 7 < 52]
            named = [(int(c), m) for c, m in re.findall(r'<b style="grid-column:(\d+)">([^<]+)</b>', html)]
            self.assertLessEqual(set(want), set(named), end)
            columns = [c for c, _m in named]
            self.assertTrue(all(b - a > 2 for a, b in zip(columns, columns[1:])), (end, named))

    def test_the_week_begins_as_in_the_language(self):
        self.answer("a", 1)
        self.record()
        self.addCleanup(i18n.set_lang, "en")
        for code, first in (("en", 6), ("ja", 6), ("zh-hant", 6), ("ru", 0), ("de", 0), ("fr", 0), ("es", 0), ("zh", 0), ("ar", 5)):
            # the list of missing words is that of the whole run: here only what this card asks for
            with self.subTest(lang=code), mock.patch.object(i18n, "_missing", set()):
                i18n.set_lang(code)
                cells = len(CELL.findall(self.card()))
                today = common.today()
                self.assertEqual(cells, 52 * 7 + (today.weekday() - first) % 7 + 1)
                rows = re.search(r'<div class="yrw"[^>]*>(.*?)</div>', self.card())[1].count("<b>")
                named = [i for i, b in enumerate(re.findall(r"<b>([^<]*)</b>", self.card())[:rows]) if b]
                self.assertEqual((rows, named), (7, sorted((d - first) % 7 for d in (0, 2, 4))), "Monday, Wednesday and Friday stand by their rows")
                self.assertEqual(i18n.missing(), set())


class OnThePage(YearCase):
    def built(self) -> str:
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            build.build_all(self.cfg, out_dir=self.home / "out")
        self.said = said.getvalue()
        return (self.home / "out" / "index.html").read_text(encoding="utf-8")

    def test_it_stands_once_and_whatever_period_is_chosen(self):
        self.talk("a", 3)
        self.answer("a", 3)
        page = self.built()
        self.assertEqual(page.count('class="yrg"'), 1)
        cost = page[page.index('id="v-cost"'):]
        cost = cost[:cost.index("</section>")]
        for days in (7, 30, 0):
            self.assertIn("The year by day", shown(cost, days))
        self.assertGreater(cost.index('class="yrg"'), cost.index("do not depend on the chosen period"))


class ABrokenCountCostsTheCalendarOnly(YearCase):
    def test_the_money_is_kept(self):
        self.talk("a", 40, 1.0)
        self.answer("a", 40)
        said = io.StringIO()
        with mock.patch.object(usage_history, "answers", return_value="SELECT no_such_column FROM agent.messages"), contextlib.redirect_stderr(said):
            self.record()
        self.assertIn("answers", said.getvalue())
        self.forget("a")
        self.assertRegex(shown(self.tab(), 0), r"Total ≈\$1\.00 ")

    def test_new_days_are_not_empty_when_the_count_could_not_be_kept(self):
        self.answer("a", 3)
        self.record()
        self.answer("a", 1)
        with mock.patch.object(usage_history, "_answers", side_effect=sqlite3.OperationalError("database is locked")), contextlib.redirect_stderr(io.StringIO()):
            self.record()
        self.assertEqual(self.days(), {self.day(3): 1, self.day(1): 1})

    def test_another_build_that_holds_the_history(self):
        """It takes the lock between the conversations and the answers: the bills behind them are written all the same."""
        class Busy(sqlite3.Connection):
            begun = 0

            def execute(self, sql, *args):
                Busy.begun += sql == "BEGIN IMMEDIATE"
                if sql == "BEGIN IMMEDIATE" and Busy.begun == 2:
                    raise sqlite3.OperationalError("database is locked")
                return super().execute(sql, *args)
        connect = sqlite3.connect
        with mock.patch.object(usage_history.sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "factory": Busy})), \
                mock.patch.object(usage_history, "bills", return_value=["bill.json"]), mock.patch.object(usage_history, "_bill") as bill, \
                contextlib.redirect_stderr(io.StringIO()):
            self.record()
        self.assertTrue(bill.called)

    def test_a_history_of_the_version_before(self):
        self.answer("a", 2)
        self.record()
        with contextlib.closing(sqlite3.connect(self.cfg.cache / usage_history.FILE)) as db:
            db.execute("DROP TABLE kept_answers")
            db.commit()
        self.assertEqual(self.days(), {self.day(2): 1}, "read from the journal")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})

    def columns(self, names: str):
        self.sql(f"CREATE TABLE fewer AS SELECT {names} FROM messages", "DROP TABLE messages", "ALTER TABLE fewer RENAME TO messages")

    def test_a_journal_of_an_old_hermes(self):
        self.answer("a", 2)
        self.answer("a", 1, None)
        self.columns("id, session_id, role, tool_name, timestamp, content, tool_calls, finish_reason, display_kind")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1})
        (self.cfg.cache / usage_history.FILE).unlink()
        self.columns("id, session_id, role, tool_name, timestamp, content")
        self.record()
        self.assertEqual(self.days(), {self.day(2): 1, self.day(1): 1}, "nothing says which of them the model wrote")


if __name__ == "__main__":
    unittest.main()
