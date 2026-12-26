"""A reserve model that was replaced stays a reserve for the time it was one. Hermes keeps no such dates: the dashboard notes the
chain at every build, and what was before its first note is said, not guessed."""
from __future__ import annotations

import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_honest_numbers import DAY, text  # noqa: E402
from test_periods import PERIODS, PeriodCase, shown, usd  # noqa: E402

from hermes_dashboard import build, common, gen_events, gen_models, gen_usage, usage_history  # noqa: E402

MAIN = {"id": "openai-codex", "label": "Primary", "billing": "subscription", "subscription_usd_month": 20}


class ReplacedReserve(PeriodCase):
    def setUp(self):
        super().setUp()
        self.sql("ALTER TABLE sessions ADD COLUMN actual_cost_usd REAL")
        self.use({"providers": {"primary": MAIN}})
        self.answer("m", 3, "openai-codex", "gpt-test", 0.0)

    def chain(self, *models) -> str:
        return "model:\n  default: gpt-test\n  provider: openai-codex\n" + ("fallback_providers:\n" if models else "") + "".join(
            f"- provider: {p}\n  model: {m}\n" for p, m in models)

    def config(self, *models):
        (self.home / "config.yaml").write_text(self.chain(*models), encoding="utf-8")

    def built(self, days_ago: float):
        """A build that ran then."""
        with mock.patch.object(usage_history.time, "time", return_value=self.now - days_ago * DAY):
            usage_history.record()

    def answer(self, sid, days, provider, model, cost, calls=2, source="telegram"):
        status = "included" if provider == "openai-codex" else "estimated"
        self.session(sid, source=source, provider=provider, model=model, ago=days * DAY, calls=calls, input_tokens=1000)
        self.usage(sid, provider, model, calls=calls, first=days * DAY, input_tokens=1000, estimated_cost_usd=cost, cost_status=status)

    def page(self, days: int = 30) -> str:
        return shown("".join(gen_usage.build()) + gen_models.build(), days)

    def replaced(self):
        """grok was the reserve from ten days ago until two days ago, claude is now."""
        self.config(("anthropic", "claude-sonnet-5"))
        self.built(20)
        self.config(("xai", "grok-5"))
        self.built(10)
        self.config(("anthropic", "claude-sonnet-5"))
        self.built(2)

    def test_what_it_cost_while_it_was_a_reserve_is_reserve_money(self):
        self.replaced()
        self.answer("during", 5, "xai", "grok-5", 1.5)
        self.answer("after", 1, "xai", "grok-5", 0.25)           # asked by hand when it was no reserve any more
        page = self.page()
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 1.5)
        self.assertAlmostEqual(usd(r"Other models ≈\$([\d.]+)", page), 0.25)
        self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+) \d", page), 1.75, msg="the table has each of them once")
        self.assertRegex(page, r"Former reserve · xAI grok-5")
        self.assertRegex(page, r"In the reserve chain until " + datetime.fromtimestamp(self.now - 2 * DAY, common.tz()).strftime(r"%d\.%m"))

    def test_the_switches_to_it_are_still_counted(self):
        self.replaced()
        self.answer("during", 5, "xai", "grok-5", 1.5)
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 1)
        self.assertRegex(self.page(), r"Former reserve · xAI grok-5.*?forced sessions — 1")
        self.assertIn("grok-5", text(gen_events.build()))

    def test_before_the_first_note_it_is_said_and_not_guessed(self):
        self.config(("anthropic", "claude-sonnet-5"))
        self.built(4)
        self.answer("long ago", 15, "xai", "grok-5", 1.5)
        page = self.page()
        self.assertAlmostEqual(usd(r"Other models ≈\$([\d.]+)", page), 1.5)
        day = datetime.fromtimestamp(self.now - 4 * DAY, common.tz()).strftime("%d.%m.%Y")
        self.assertIn(f"The list of reserve models is known since {day}", page)
        self.answer("yesterday", 1, "xai", "grok-5", 0.5)
        self.built(0)
        with mock.patch.object(gen_usage.time, "time", return_value=self.now + 4 * DAY):
            self.assertNotIn("The list of reserve models is known since", self.page(7), "the whole week is after the first note")

    def test_a_model_of_a_provider_that_is_still_a_reserve_is_counted_once(self):
        """claude-opus gave way to claude-sonnet of the same provider: the reserve of today covers the whole provider."""
        self.config(("anthropic", "claude-opus-4"))
        self.built(10)
        self.config(("anthropic", "claude-sonnet-5"))
        self.built(2)
        self.answer("during", 5, "anthropic", "claude-opus-4", 1.5)
        page = self.page()
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 1.5)
        self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+) \d", page), 1.5)

    def test_two_models_of_one_provider(self):
        """With two reserves of one provider each stands for its own model only, and the replaced one was lost."""
        self.config(("gemini", "gemini-3.5-flash"), ("gemini", "gemini-2.5-flash:free"))
        self.built(10)
        self.config(("gemini", "gemini-4-new"), ("gemini", "gemini-2.5-flash:free"))
        self.built(2)
        self.answer("during", 5, "gemini", "gemini-3.5-flash", 0.75)
        page = self.page()
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 0.75)
        self.assertNotRegex(page, r"Other models (?:≈|by the prices)")

    def test_a_reserve_that_cost_nothing(self):
        self.config(("openrouter", "some/model:free"))
        self.built(10)
        self.config(("anthropic", "claude-sonnet-5"))
        self.built(2)
        self.answer("during", 5, "openrouter", "some/model:free", 0.0)
        page = self.page()
        self.assertIn("Paid share 0%", page)
        self.assertNotRegex(page, r"Other models (?:≈|by the prices)")

    def test_a_reserve_that_came_back(self):
        self.replaced()
        self.config(("xai", "grok-5"))
        self.built(0.5)
        self.answer("during", 5, "xai", "grok-5", 1.5)
        page = self.page()
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 1.5)
        self.assertNotIn("Former reserve · xAI", page)

    def test_the_big_sum_does_not_depend_on_it(self):
        self.answer("during", 5, "xai", "grok-5", 1.5)
        self.config(("anthropic", "claude-sonnet-5"))
        sums = {d: usd(r"(?:real money|incomplete) ≈ \$([\d.]+)", self.page(d)) for d in PERIODS}
        self.replaced()
        for d in PERIODS:
            self.assertEqual(usd(r"(?:real money|incomplete) ≈ \$([\d.]+)", self.page(d)), sums[d])

    def test_the_money_stays_when_no_reserve_is_left(self):
        """The main model is not on a subscription, and the owner has taken the only reserve out of the chain."""
        self.config(("xai", "grok-5"))
        self.built(10)
        self.config()
        self.built(2)
        self.answer("during", 5, "xai", "grok-5", 1.5, calls=3)
        for billing in ("usage", "free", "local"):
            with self.subTest(billing):
                self.use({"providers": {"primary": {**MAIN, "billing": billing, "subscription_usd_month": 0}}})
                page = self.page()
                self.assertAlmostEqual(usd(r"Total ≈\$([\d.]+) \d", page), 1.5, msg="the table of models")
                self.assertAlmostEqual(usd(r"Economics · 30 days \w+ ≈ \$([\d.]+)", page), 1.5, msg="the big number")
                self.assertAlmostEqual(usd(r"Reserve models ≈\$([\d.]+)", page), 1.5)
                self.assertRegex(page, r"Main model — \d+ Reserve models — 3 ", "who answered then")
                self.assertIn("No reserve model is set", page, "and how it is today")

    def test_without_a_reserve_ever_the_card_says_so(self):
        self.config()
        self.built(10)
        self.use({"providers": {"primary": {**MAIN, "billing": "usage", "subscription_usd_month": 0}}})
        page = self.page()
        self.assertIn("Reserve models not configured", page)
        self.assertNotIn("Reserve models —", page)

    def test_the_copies_of_the_settings_that_hermes_keeps_are_read(self):
        """hermes_cli/config_backups.py: backups/config/config.yaml.good.<when it was read>, the last five."""
        folder = self.home / "backups" / "config"
        folder.mkdir(parents=True)

        def copy(days, reason, *models):
            (folder / f"config.yaml.{reason}.{time.strftime('%Y%m%d-%H%M%S', time.localtime(self.now - days * DAY))}").write_text(self.chain(*models), encoding="utf-8")
        copy(12, "good", ("xai", "grok-5"))
        copy(6, "good", ("anthropic", "claude-sonnet-5"))
        copy(9, "corrupt", ("deepseek", "v9"))
        (folder / "config.yaml.good.notatime").write_text("x", encoding="utf-8")
        self.config(("anthropic", "claude-sonnet-5"))
        usage_history.record()
        self.answer("during", 8, "xai", "grok-5", 1.5)
        self.answer("after", 3, "xai", "grok-5", 0.25)
        page = self.page()
        self.assertAlmostEqual(usd(r"Paid fallback ≈\$([\d.]+)", page), 1.5)
        self.assertAlmostEqual(usd(r"Other models ≈\$([\d.]+)", page), 0.25)
        self.assertNotIn("deepseek", "\n".join(self.kept()))
        self.assertIn(datetime.fromtimestamp(self.now - 12 * DAY, common.tz()).strftime("known since %d.%m.%Y"), self.page(0))

    def test_a_list_by_hand_is_taken_as_it_is(self):
        self.replaced()
        self.answer("during", 5, "xai", "grok-5", 1.5)
        self.use({"providers": {"primary": MAIN, "paid": [{"id": "anthropic", "label": "Claude"}]}})
        page = self.page()
        self.assertNotIn("Former reserve", page)
        self.assertNotIn("The list of reserve models is known since", page)

    def test_the_same_chain_writes_nothing(self):
        self.replaced()
        path = self.cfg.cache / usage_history.FILE
        usage_history.record()
        before = path.read_bytes()
        usage_history.record()
        self.assertEqual(path.read_bytes(), before)

    def test_no_key_or_address_of_the_settings_is_kept(self):
        (self.home / "config.yaml").write_text(self.chain() + "fallback_providers:\n- provider: custom\n  model: mine\n"
                                               "  base_url: https://user:pa55word@llm.example.test/v1?key=s3cret\n  api_key: sk-very-secret\n", encoding="utf-8")
        usage_history.record()
        dump = "\n".join(self.kept())
        self.assertIn("llm.example.test", dump)
        for word in ("pa55word", "s3cret", "sk-very-secret"):
            self.assertNotIn(word, dump)

    def test_it_is_not_asked_about_and_not_shown_in_the_chain_of_today(self):
        self.replaced()
        self.assertEqual([e["id"] for e in sum(common.reserves(self.cfg), [])], ["anthropic"])


if __name__ == "__main__":
    unittest.main()
