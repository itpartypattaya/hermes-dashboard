"""One choice of the period for the whole Cost tab: 7 days, 30 days, all time.

What the owner must be able to rely on: the cards of a period agree with each other; a period with less data than its name
promises says since when there is data; what Hermes has deleted from its journal stays on the page; building again changes nothing.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import PROVIDERS  # noqa: E402
from test_honest_numbers import DAY, HOUR, USAGE_DDL, HomeCase, text  # noqa: E402

from hermes_dashboard import build, common, config, embedded, gen_chats, gen_helpers, gen_models, gen_usage, i18n, render, settings, usage_history  # noqa: E402

PERIODS = (7, 30, 0)        # 0: all time


def shown(html: str, days: int) -> str:
    """What the reader sees of the page while this period is chosen."""
    return text(re.sub(r'<div class="per" data-p="(\d+)">(.*?)</div><!--per-->', lambda m: m[2] if int(m[1]) == days else "", html, flags=re.S))


def usd(pattern: str, page: str) -> float:
    found = re.search(pattern, page)
    assert found, f"{pattern!r} is not in: {page[:3000]}"
    return float(found[1])


class PeriodCase(HomeCase):
    conf = {"providers": dict(PROVIDERS["providers"], primary={"id": "openai-codex", "label": "Primary", "billing": "subscription",
                                                              "subscription_usd_month": 20})}

    def setUp(self):
        super().setUp()
        self.sql("DELETE FROM messages", USAGE_DDL)

    def talk(self, sid: str, days: float, usd: float = 0.0, calls: int = 1, tokens: int = 1000, **kw):
        """A conversation `days` ago: on the subscription, or on a paid model when it cost something."""
        provider, model = ("anthropic", "claude-sonnet-5") if usd else ("openai-codex", "gpt-test")
        self.session(sid, provider=provider, model=model, ago=days * DAY, calls=calls, input_tokens=tokens, **kw)
        self.usage(sid, provider, model, calls=calls, first=days * DAY, input_tokens=tokens, estimated_cost_usd=usd,
                   cost_status="estimated" if usd else "included")

    def tab(self) -> str:
        return "".join(gen_usage.build()) + gen_models.build()

    def record(self):
        usage_history.record()

    def forget(self, *sids):
        """What `hermes sessions prune` and "Delete" in the list of chats do to state.db."""
        for sid in sids:
            self.sql(("DELETE FROM session_model_usage WHERE session_id = ?", (sid,)), ("DELETE FROM messages WHERE session_id = ?", (sid,)),
                     ("DELETE FROM sessions WHERE id = ?", (sid,)))

    def kept(self) -> list:
        with contextlib.closing(sqlite3.connect(self.cfg.cache / usage_history.FILE)) as db:
            return list(db.iterdump())

    def day(self, ago: float, fmt: str = "%d.%m.%Y") -> str:
        return datetime.fromtimestamp(self.now - ago * DAY, common.tz()).strftime(fmt)


class TheCardsOfAPeriodAgree(PeriodCase):
    def setUp(self):
        super().setUp()
        self.talk("p3", 3, 1.25, calls=2)
        self.talk("p20", 20, 2.5, calls=3)
        self.talk("p100", 100, 4.0, calls=5)
        self.talk("s2", 2, calls=10)
        self.talk("s90", 90, calls=20)
        self.usage("s2", "gemini", "gemini-3.5-flash", task="vision", calls=1, first=2 * DAY, input_tokens=1_000_000)      # by the tariff: $1.5

    def test_the_table_of_models_adds_up_to_the_paid_money_of_the_cards(self):
        page = self.tab()
        for days, want in ((7, 1.25 + 1.5), (30, 1.25 + 2.5 + 1.5), (0, 1.25 + 2.5 + 4.0 + 1.5)):
            with self.subTest(days=days):
                part = shown(page, days)
                self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+)", part), want, places=2)
                self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", part), want, places=2)

    def test_requests_and_tokens_belong_to_the_period(self):
        page = self.tab()
        for days, main, paid in ((7, 10, 3), (30, 10, 6), (0, 30, 11)):
            with self.subTest(days=days):
                part = shown(page, days)
                self.assertRegex(part, rf"Subscription \+ free — {main} Paid fallback — {paid}\b")
                self.assertRegex(part, rf"Total ≈\$[\d.]+ {main + paid} ")

    def test_background_tasks_follow_the_same_choice(self):
        self.usage("s90", "gemini", "gemini-3.5-flash", task="vision", calls=4, first=90 * DAY, input_tokens=2_000_000)
        page = gen_helpers.section({d: gen_helpers.collect(d) for d in PERIODS})
        for days, want in ((7, 1.5), (30, 1.5), (0, 4.5)):
            with self.subTest(days=days):
                self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+)", shown(page, days)), want, places=2)

    def test_the_charts_cover_the_period(self):
        page = self.tab()
        for days, most, title in ((7, 7, "Tokens by day · 7 days"), (30, 30, "Tokens by day · 30 days"), (0, 62, "Tokens by week · all time")):
            with self.subTest(days=days):
                self.assertIn(title, shown(page, days))
                parts = [m[2] for m in re.finditer(r'<div class="per" data-p="(\d+)">(.*?)</div><!--per-->', page, re.S) if int(m[1]) == days]
                columns = "".join(parts).count('<div class="stc')
                self.assertTrue(5 < columns <= most, columns)
                self.assertNotEqual(columns, 0)
        # a column of the oldest conversation is there: the first of the chart is not empty
        first = re.search(r'Tokens by week.*?<div class="(stc(?: z)?)"', page, re.S)[1]
        self.assertEqual(first, "stc")

    def test_every_part_says_which_period_it_is(self):
        page = self.tab()
        self.assertIn("Economics · 7 days", shown(page, 7))
        self.assertIn("Economics · 30 days", shown(page, 30))
        self.assertIn("Economics · all time", shown(page, 0))
        for days, others in ((7, ("30 days", "30d", "all time")), (30, ("7 days", "7d", "all time")), (0, ("7 days", "7d", "30 days", "30d"))):
            part = re.sub(r"7 days 30 days All time since [\d.]+", "", shown(page, days))        # the switch itself names all three
            for word in others:
                self.assertNotIn(word, part, f"{word} on the page of {days}")


class ThePeriodSaysWhereItsDataBegins(PeriodCase):
    def labels(self) -> dict:
        page = gen_usage.build()[0]
        return {int(d): text(label) for d, label in re.findall(r'<button type="button" data-period="(\d+)"[^>]*>(.*?)</button>', page)}

    def test_a_young_agent(self):
        self.talk("a", 12)
        self.assertEqual(self.labels(), {7: "7 days", 30: f"30 days since {self.day(12, '%d.%m')}", 0: f"All time since {self.day(12)}"})

    def test_an_old_agent_has_the_whole_month(self):
        self.talk("a", 1)
        self.talk("b", 200)
        self.assertEqual(self.labels(), {7: "7 days", 30: "30 days", 0: f"All time since {self.day(200)}"})

    def test_a_journal_that_was_cleaned_before_the_first_build(self):
        """`retention_days: 5` and no history of ours yet: a month cannot be shown, and the page must not pretend."""
        self.talk("a", 5)
        self.talk("watching", 40, calls=0)          # a group the agent only listened to is not usage
        self.assertEqual(self.labels()[30], f"30 days since {self.day(5, '%d.%m')}")
        self.assertEqual(self.labels()[7], f"7 days since {self.day(5, '%d.%m')}")

    def test_nothing_yet(self):
        self.assertEqual(self.labels(), {7: "7 days", 30: "30 days", 0: "All time"})

    def test_all_time_is_dated_in_the_cards_too(self):
        self.talk("a", 100, 1.0)
        self.assertIn(f"Economics · all time, since {self.day(100)}", shown(self.tab(), 0))


class WhatHermesDeletedStays(PeriodCase):
    def setUp(self):
        super().setUp()
        self.talk("new", 1, 1.0, calls=2, chat_id="-1", chat_type="group", display_name="Garden club", tool_call_count=3, message_count=9)
        self.talk("old", 95, 4.0, calls=5, chat_id="-2", chat_type="group", display_name="Neighbours", tool_call_count=2, message_count=7)
        self.talk("mid", 12, 2.0, calls=3, chat_id="-2", chat_type="group", display_name="Neighbours")
        for sid, days, tool in (("new", 1, "terminal"), ("old", 95, "web_search"), ("mid", 12, "web_search")):
            self.insert("messages", session_id=sid, role="tool", tool_name=tool, timestamp=self.now - days * DAY)

    def pages(self) -> dict:
        page = self.tab()
        return {d: shown(page, d) for d in PERIODS}

    def test_the_numbers_do_not_change_when_conversations_are_deleted(self):
        before = self.pages()
        self.record()
        self.assertEqual(self.pages(), before, "the history adds nothing to what the journal still has")
        self.forget("old", "mid")
        self.assertEqual(self.pages(), before)

    def test_without_the_history_they_would(self):
        """The test above is worth something only if deleting does change the numbers."""
        before = self.pages()
        self.forget("old", "mid")
        after = self.pages()
        self.assertNotEqual(after[0], before[0])
        self.assertNotEqual(after[30], before[30])

    def test_a_deleted_chat_keeps_its_name(self):
        self.record()
        self.forget("old", "mid")
        self.assertRegex(shown(gen_chats.build(), 0), r"Neighbours 8 · 2 sess\.")

    def test_the_overview_counts_the_same_usage(self):
        k = build.collect_kpis(self.cfg)
        self.record()
        self.forget("new")
        now = build.collect_kpis(self.cfg)
        self.assertEqual({x: now[x] for x in ("SESS7", "FALLBACK7", "TOK7_IN", "TOK7_CALLS")}, {x: k[x] for x in ("SESS7", "FALLBACK7", "TOK7_IN", "TOK7_CALLS")})

    def test_no_words_of_a_conversation_are_kept(self):
        self.sql("ALTER TABLE messages ADD COLUMN content TEXT", "UPDATE messages SET content = 'a very private sentence'")
        self.record()
        self.assertIn("Garden club", "\n".join(self.kept()))
        self.assertNotIn("private sentence", "\n".join(self.kept()))

    @unittest.skipUnless(os.name == "posix", "the bits of a file exist on posix only")
    def test_the_names_of_the_chats_are_for_the_owner_only(self):
        self.record()
        self.assertEqual((self.cfg.cache / usage_history.FILE).stat().st_mode & 0o077, 0)


class BuildingAgain(PeriodCase):
    def test_the_same_day_twice(self):
        self.talk("a", 3, 1.0)
        self.talk("b", 0.1)
        self.insert("messages", session_id="a", role="tool", tool_name="terminal", timestamp=self.now - 3 * DAY)
        self.record()
        path = self.cfg.cache / usage_history.FILE
        first, dump = path.read_bytes(), self.kept()
        self.record()
        self.assertEqual(self.kept(), dump)
        self.assertEqual(path.read_bytes(), first, "nothing happened, nothing is written")
        self.assertIn("claude-sonnet-5", "\n".join(dump))

    def test_a_chat_that_went_on_is_not_a_second_chat(self):
        self.talk("a", 40, 1.0, calls=2)
        self.record()
        self.sql("UPDATE sessions SET api_call_count = 7, input_tokens = 5000 WHERE id = 'a'",
                 "UPDATE session_model_usage SET api_call_count = 7, input_tokens = 5000, estimated_cost_usd = 3.5 WHERE session_id = 'a'")
        self.record()
        self.forget("a")
        self.assertRegex(shown(self.tab(), 0), r"Total ≈\$3\.50 7 5K")

    def test_a_build_that_was_killed_half_way(self):
        """The next build finds the history as it was before, and finishes the work."""
        self.talk("a", 40, 1.0)
        self.record()
        before = self.kept()
        self.talk("b", 41, 2.0)
        with mock.patch.object(usage_history, "_tools", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.record()
        self.assertEqual(self.kept(), before)
        self.record()
        self.forget("a", "b")
        self.assertRegex(shown(self.tab(), 0), r"Total ≈\$3\.00 ")

    def test_a_damaged_history_costs_the_history_and_not_the_page(self):
        self.talk("a", 3, 1.0)
        (self.cfg.cache / usage_history.FILE).write_bytes(b"this is not a database at all, but it is long enough to look at" * 20)
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            build.build_all(self.cfg, out_dir=self.home / "out")
        page = (self.home / "out" / "index.html").read_text(encoding="utf-8")
        self.assertRegex(shown(page, 30), r"Paid fallback ≈\$1\.00")
        self.assertIn("usage-history", said.getvalue())

    def test_an_empty_file(self):
        self.talk("a", 3, 1.0)
        (self.cfg.cache / usage_history.FILE).write_bytes(b"")
        self.assertRegex(shown(self.tab(), 30), r"Paid fallback ≈\$1\.00")
        self.record()
        self.forget("a")
        self.assertRegex(shown(self.tab(), 30), r"Paid fallback ≈\$1\.00")

    def test_a_build_writes_the_history(self):
        self.talk("a", 40, 1.0)
        with contextlib.redirect_stderr(io.StringIO()):
            build.build_all(self.cfg, out_dir=self.home / "out")
            self.forget("a")
            self.talk("b", 1)
            build.build_all(self.cfg, out_dir=self.home / "out")
        self.assertRegex(shown((self.home / "out" / "index.html").read_text(encoding="utf-8"), 0), r"Paid fallback ≈\$1\.00")


class AnOldHermes(HomeCase):
    """state.db before the table of usage and before the names of chats: fewer columns, the same promises."""

    def setUp(self):
        super().setUp()
        db = sqlite3.connect(self.home / "state.db")
        db.executescript("""DROP TABLE sessions; CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, model TEXT, started_at REAL, message_count INT,
            tool_call_count INT, input_tokens INT, output_tokens INT, billing_provider TEXT, api_call_count INT)""")
        db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("a", "telegram", "claude-sonnet-5", self.now - 60 * DAY, 2, 0, 1_000_000, 0, "anthropic", 4),
            ("b", "telegram", "claude-sonnet-5", self.now - 2 * DAY, 2, 0, 1_000_000, 0, "anthropic", 4)])
        db.commit()
        db.close()

    def test_all_time_survives_a_deletion(self):
        usage_history.record()
        self.sql("DELETE FROM sessions WHERE id = 'a'")
        page = "".join(gen_usage.build()) + gen_models.build()
        self.assertRegex(shown(page, 0), r"Total ≈\$6\.00 8 2\.0M")
        self.assertRegex(shown(page, 30), r"Total ≈\$3\.00 4 1\.0M")
        self.assertIn("Hermes records it since version 0.20", shown(page, 0))


class TheSubscription(PeriodCase):
    def pay(self, since: str = "", **kw) -> dict:
        primary = dict(self.conf["providers"]["primary"], subscription_since=since, **kw)
        self.use({"providers": dict(self.conf["providers"], primary=primary)})
        page = "".join(gen_usage.build())
        return {d: shown(page, d) for d in PERIODS}

    def setUp(self):
        super().setUp()
        self.talk("a", 100)
        self.talk("p", 3, 1.0)

    def months_ago(self, months: int) -> str:
        """The first of a month: that many full months and this one have been paid."""
        t = common.today()
        y, m = divmod(t.year * 12 + t.month - 1 - months, 12)
        return date(y, m + 1, 1).isoformat()

    def test_every_month_since_the_beginning_is_paid(self):
        page = self.pay(self.months_ago(6))[0]
        self.assertAlmostEqual(usd(r"Economics · all time, since [\d.]+ real money ≈ \$([\d.]+)", page), 7 * 20 + 1, places=2)

    def test_without_the_date_it_is_left_out_and_the_page_says_so(self):
        page = self.pay()[0]
        self.assertAlmostEqual(usd(r"Economics · all time, since [\d.]+ incomplete ≈ \$([\d.]+)", page), 1.0, places=2)
        self.assertIn("The subscription is not in this total: the day it began is not set", page)

    def test_a_month_is_still_the_monthly_price(self):
        for since in ("", self.months_ago(6)):
            self.assertAlmostEqual(usd(r"Economics · 30 days real money ≈ \$([\d.]+)", self.pay(since)[30]), 21.0, places=2)

    def test_a_week_has_its_share_of_the_month(self):
        page = self.pay()[7]
        self.assertAlmostEqual(usd(r"Economics · 7 days real money ≈ \$([\d.]+)", page), 1 + 20 * 7 / 30, places=2)

    def test_days_of_payment(self):
        for since, on, paid in (("2026-01-31", "2026-02-27", 1), ("2026-01-31", "2026-02-28", 2), ("2026-01-31", "2026-03-30", 2),
                                ("2026-03-18", "2026-12-26", 10), ("2026-03-18", "2026-12-17", 9), ("2026-03-18", "2026-03-18", 1),
                                ("2025-12-20", "2026-01-19", 1), ("2025-12-20", "2026-01-20", 2)):
            with self.subTest(since=since, on=on):
                self.assertEqual(gen_usage.payments(date.fromisoformat(since), date.fromisoformat(on)), paid)

    def test_a_second_subscription_has_no_date_and_is_named_as_left_out(self):
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["primary"]["subscription_since"] = self.months_ago(1)
        conf["providers"]["prices"] = [{"id": "zai", "per_month": 15}]
        self.use(conf)
        page = "".join(gen_usage.build())
        self.assertAlmostEqual(usd(r"Economics · all time, since [\d.]+ incomplete ≈ \$([\d.]+)", shown(page, 0)), 41.0, places=2)
        self.assertIn("Other subscriptions ($15 a month) are not in this total", shown(page, 0))
        self.assertAlmostEqual(usd(r"Economics · 30 days real money ≈ \$([\d.]+)", shown(page, 30)), 36.0, places=2)


class TheDateInTheSettings(HomeCase):
    PATH = "providers.primary.subscription_since"

    def test_it_stands_in_the_line_of_the_main_model(self):
        card = next(c for s in settings.SCHEMA for c in s["cards"] if c["id"] == "pay")
        self.assertIn(self.PATH, [f["path"] for f in card["fields"]])
        page = settings.render_field(self.cfg, next(f for f in card["fields"] if f["path"] == self.PATH), ["en"], [])
        self.assertIn('type="date"', page)

    def test_it_is_written_and_nothing_else_is(self):
        data = {"providers": {"primary": {"id": "openai-codex"}}, "mine": 1}
        self.assertEqual(settings.apply_form(data, {self.PATH: "2026-03-18"}), [])
        self.assertEqual(data, {"providers": {"primary": {"id": "openai-codex", "subscription_since": "2026-03-18"}}, "mine": 1})
        self.assertEqual(settings.apply_form(data, {self.PATH: ""}), [])
        self.assertEqual(data["providers"]["primary"]["subscription_since"], "")

    def test_what_is_not_a_date_is_refused(self):
        for bad in ("18.03.2026", "2026-13-01", "soon", (date.today() + timedelta(days=40)).isoformat()):
            with self.subTest(bad=bad):
                data = {}
                errors = settings.apply_form(data, {self.PATH: bad}) + config.Config(data).validate()
                self.assertTrue(any("subscription_since" in e for e in errors), errors)
                self.assertTrue(any("subscription_since" in e for e in config.Config({"providers": {"primary": {"subscription_since": bad}}}).validate()))


class TheRealBill(PeriodCase):
    """The provider's API gives thirty days. Older days are what the dashboard has kept itself."""

    def bill(self, days: dict, through: int = 1):
        """{days ago: $}"""
        utc = datetime.now(timezone.utc).date()
        path = self.home / "cache" / "anthropic_cost.json"
        path.write_text(json.dumps({"source": "admin_api", "usd_30d": sum(v for d, v in days.items() if d < 30), "usd_7d": sum(v for d, v in days.items() if d < 7),
                                    "data_through": (utc - timedelta(days=through)).isoformat(),
                                    "buckets": [{"date": (utc - timedelta(days=d)).isoformat(), "usd": v} for d, v in sorted(days.items(), reverse=True) if d < 30]}),
                        encoding="utf-8")

    def setUp(self):
        super().setUp()
        conf = json.loads(json.dumps(self.conf))
        conf["providers"]["paid"][0]["cost_cache"] = "cache/anthropic_cost.json"
        self.use(conf)
        self.talk("now", 5, 1.0)
        self.talk("before", 100, 4.0)       # older than any bill

    def paid(self, days: int) -> tuple:
        part = shown(self.tab(), days)
        return usd(r"Paid fallback ≈\$([\d.]+)", part), usd(r"Total ≈\$([\d.]+)", part)

    def test_kept_days_and_the_estimate_for_the_days_without_a_bill(self):
        self.bill({d: 0.5 for d in range(1, 30)})
        self.record()
        self.assertEqual(self.paid(7), (3.0, 3.0))
        self.assertEqual(self.paid(30), (14.5, 14.5))
        self.assertEqual(self.paid(0), (18.5, 18.5), "29 days of the bill and $4 estimated for the time before it")

    def test_a_day_that_left_the_window_of_the_api_is_not_lost_and_a_corrected_one_is_corrected(self):
        self.bill({29: 2.0, 1: 0.5})
        self.record()
        self.bill({2: 0.1, 1: 0.75})
        self.record()
        self.record()
        self.assertEqual(self.paid(0), (6.85, 6.85), "2.00 kept + 0.10 + 0.75 + 4 estimated")


class TheBillOfTheMainModel(PeriodCase):
    """The main model is paid by usage, and the provider says what it has cost."""

    def setUp(self):
        super().setUp()
        self.use({"providers": {"primary": {"id": "anthropic", "label": "Claude", "billing": "usage", "cost_cache": "cache/anthropic_cost.json"}}})
        self.talk("now", 5, 1.0)
        self.talk("before", 100, 4.0)       # older than any bill

    bill = TheRealBill.bill

    def economics(self, days: int) -> str:
        return re.search(r"Economics · .*?Who answered", shown(self.tab(), days))[0]

    def test_a_bill_is_not_called_an_estimate(self):
        self.bill({d: 0.5 for d in range(1, 30)})
        self.record()
        for days, usd in ((7, "3.00"), (30, "14.50")):
            card = self.economics(days)
            self.assertIn(f"real money ${usd}", card)
            self.assertNotIn("estimate", card)
        self.assertIn("estimate ≈ $18.50", self.economics(0), "the time before the bill is estimated")

    def test_one_estimated_part_makes_it_an_estimate(self):
        self.bill({d: 0.5 for d in range(1, 30)})
        self.session("other", provider="xai", model="grok-5", ago=2 * DAY, calls=1, input_tokens=10)
        self.usage("other", "xai", "grok-5", calls=1, first=2 * DAY, input_tokens=10, estimated_cost_usd=1.0, cost_status="estimated")
        self.record()
        self.assertIn("estimate ≈ $4.00", self.economics(7))


class ChatsOfThePeriod(PeriodCase):
    def test_the_chats_follow_the_choice(self):
        self.talk("a", 2, calls=4, chat_id="-1", chat_type="group", display_name="Garden club")
        self.talk("b", 15, calls=6, chat_id="-2", chat_type="group", display_name="Neighbours")
        self.talk("c", 80, calls=9, chat_id="-3", chat_type="group", display_name="Old school")
        page = gen_chats.build()
        for days, names in ((7, ["Garden club"]), (30, ["Neighbours", "Garden club"]), (0, ["Old school", "Neighbours", "Garden club"])):
            with self.subTest(days=days):
                part = "".join(m[2] for m in re.finditer(r'<div class="per" data-p="(\d+)">(.*?)</div><!--per-->', page, re.S) if int(m[1]) == days)
                self.assertEqual(re.findall(r'class="blab">([^<]*)<', part), names)

    def test_what_was_not_written_down_is_one_line(self):
        """Before 0.20 Hermes did not name the chat: over all time that is one line, not one for each messenger."""
        self.talk("a", 80, calls=4)
        self.session("w", "whatsapp", ago=81 * DAY, calls=3)
        self.talk("b", 2, calls=6, chat_id="-2", chat_type="group", display_name="Neighbours")
        rows = re.findall(r'class="blab">([^<]*)<.*?class="bval">([^<]*)<', gen_chats.build())
        self.assertIn(("no chat_id", "7 · 2 sess."), rows)


class TheSwitch(PeriodCase):
    def setUp(self):
        super().setUp()
        self.talk("a", 100, 1.0)

    def page(self, cfg=None) -> str:
        with contextlib.redirect_stderr(io.StringIO()):
            files = build.build_all(cfg or self.cfg, out_dir=self.home / "out")
        return next(f for f in files if f.name == "index.html").read_text(encoding="utf-8")

    def test_a_month_is_shown_until_another_is_chosen(self):
        css = render.read_style()
        page = self.page()
        self.assertRegex(css, r"\.per\{display:none\}")
        self.assertRegex(css, r':root:not\(\[data-period\]\) \.per\[data-p="30"\]')
        for days in PERIODS:
            self.assertIn(f'[data-period="{days}"] .per[data-p="{days}"]', css)
        self.assertIn('data-period="30" aria-pressed="true"', page)
        self.assertEqual(page.count('aria-pressed="true"'), page.count('class="pers"'))

    def test_a_separate_installation_remembers_it(self):
        page = self.page()
        self.assertIn("hd-period", page)
        self.assertLess(page.index("hd-period"), page.index("<style>"), "before anything is drawn, or the numbers jump")

    def test_one_page_has_no_element_twice(self):
        page = self.page()
        ids = re.findall(r'\sid="([^"]+)"', page)
        self.assertEqual(sorted(i for i in set(ids) if ids.count(i) > 1), [])

    def test_inside_hermes(self):
        folder = self.home / "plugin"
        folder.mkdir()
        cfg = embedded.load(folder)
        i18n.set_lang("en")
        page = self.page(cfg)
        self.assertIn('data-period="0"', page)
        self.assertNotIn("localStorage", re.sub(r"<style>.*?</style>", "", page[:page.index("<body")], flags=re.S), "the frame has no storage, asking for it is an error")
        self.assertTrue((cfg.cache / usage_history.FILE).is_file(), "in the folder of the plugin")
        self.assertFalse((self.home / "cache" / usage_history.FILE).exists(), "and not in the home of the agent")
        self.assertLess(len(page.encode("utf-8")), render.LONGEST_INSIDE)

    def test_the_advice_and_the_cards_with_a_window_of_their_own_are_not_under_it(self):
        page = self.page()
        self.assertLess(page.index('class="pers"'), page.index('<div class="per" data-p="30"'))
        self.assertIn("do not depend on the chosen period", text(page))


if __name__ == "__main__":
    unittest.main()
