"""«Background tasks»: every side call has a name, a price by the rule of the cards, and the setting that changes it.

The rows are written the way Hermes v1.1.0 writes them: agent/aux_accounting.py and
persistence/sqlite/conversation/_store/usage.py record_auxiliary_usage() (a price without a status, no
status at all), agent/background_review.py for the forks, agent/turn_usage.py for voice_chat and cache_warm.
"""
from __future__ import annotations

import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, USAGE_DDL, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_helpers, gen_models, gen_usage  # noqa: E402

MARK = "zebra-crossing-77"


class HelperCase(HomeCase):
    ddl = USAGE_DDL

    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.sql(self.ddl)
        self.session("chat", calls=5, input_tokens=1000)

    def helper(self, task, provider="anthropic", model="claude-a", calls=1, i=0, o=0, usd=0.0, **kw):
        self.usage("chat", provider, model, calls=calls, task=task, input_tokens=i, output_tokens=o, estimated_cost_usd=usd, **kw)

    def config(self, yaml: str):
        (self.home / "config.yaml").write_text("model:\n  default: gpt-test\n" + yaml, encoding="utf-8")

    def rows(self) -> dict:
        return {r["task"]: r for r in gen_helpers.collect()["rows"]}

    def page(self) -> str:
        return text(gen_helpers.card(gen_helpers.collect()))


class MoneyTests(HelperCase):
    def card_usd(self, p, helpers=True) -> float:
        db = gen_models.connect_ro()
        try:
            a = gen_usage.agg_where(db, 30, gen_models.provider_cond(p), helpers=helpers)
        finally:
            db.close()
        return gen_usage.paid_card(p, a, a, 0, a, a)[1]

    def paid_helpers(self) -> float:
        return sum(r["usd"] for r in gen_helpers.collect()["rows"] if r["kind"] == "paid")

    def test_the_paid_rows_are_exactly_what_the_cards_add_for_helpers(self):
        """Priced by the core, by the tariff, on two providers and next to paid answers of the chat itself."""
        self.usage("chat", "anthropic", "claude-a", calls=9, input_tokens=70_000, estimated_cost_usd=3.0, cost_status="estimated")
        self.helper("vision", calls=4, i=10_000, o=100, usd=0.75)
        self.helper("compression", model="claude-b", calls=2, i=1_000_000, o=100_000)       # the core knows no price
        self.helper("title_generation", "gemini", "gemini-3.5-flash", i=2_000_000)
        self.helper("vision", "gemini", "gemini-2.5-flash", calls=7, i=9_000_000)           # the free key
        self.helper("approval", "openai-codex", "gpt-test", calls=8, i=5_000)
        added = sum(self.card_usd(p) - self.card_usd(p, helpers=False) for p in self.cfg.get("providers.paid"))
        self.assertAlmostEqual(added, 0.75 + 4.5 + 3.0)
        self.assertAlmostEqual(self.paid_helpers(), added)

    def test_the_price_is_decided_for_the_provider_as_a_whole(self):
        """Alone, the picture has no price of the core and would go by the tariff; the card knows that the
        core does price this provider and calls the picture free."""
        self.usage("chat", "anthropic", "claude-a", calls=9, input_tokens=70_000, estimated_cost_usd=3.0, cost_status="estimated")
        self.helper("vision", i=1_000_000, cost_status="estimated")
        self.assertEqual(self.paid_helpers(), 0)
        self.assertAlmostEqual(self.card_usd(self.cfg.get("providers.paid")[0]), 3.0)

    def test_what_is_not_money_says_so(self):
        self.helper("title_generation", "openai-codex", "gpt-test", calls=3, cost_status="included")
        self.helper("vision", "gemini", "gemini-2.5-flash", calls=2)
        self.helper("compression", "mystery", "m-1", usd=99.0)
        rows = self.rows()
        self.assertEqual({t: (r["kind"], r["usd"]) for t, r in rows.items()},
                         {"title_generation": ("subscription", None), "vision": ("free", None), "compression": ("unknown", None)})
        page = self.page()
        self.assertRegex(page, r"Chat titles gives a new chat its name in the subscription ")
        self.assertRegex(page, r"Looking at pictures .{0,60} free auxiliary\.vision\.model")
        self.assertIn("m-1 not described in the settings", page)
        self.assertNotIn("$99", page)

    def test_only_side_calls_of_the_last_thirty_days(self):
        self.usage("chat", "anthropic", "claude-a", calls=9, input_tokens=70_000)
        self.helper("vision", calls=2, i=100, o=10, usd=0.5, first=29 * DAY)
        self.helper("compression", calls=2, usd=5.0, first=31 * DAY)
        row, = gen_helpers.collect()["rows"]
        self.assertEqual(row, {"task": "vision", "model": "claude-a", "owner": "Claude", "kind": "paid", "usd": 0.5, "calls": 2,
                               "in_tok": 100, "out_tok": 10, "setting": "auxiliary.vision.model", "pinned": True})

    def test_the_most_expensive_first_and_the_tail_is_folded_but_counted(self):
        for n in range(11):
            self.helper("compression", model=f"claude-{n:02d}", calls=20 - n, i=1000, usd=1.0 + n)
        page = self.page()
        self.assertLess(page.index("claude-10"), page.index("claude-09"))
        self.assertNotIn("claude-02", page)
        self.assertRegex(page, r"…and 3 more ≈\$6\.00 57 3K 0 Total ≈\$66\.00 165 11K 0")


class SettingTests(HelperCase):
    def test_every_recorded_task_names_its_real_setting(self):
        for task, setting in {
                "vision": "auxiliary.vision.model", "mcp": "auxiliary.mcp.model", "voice_chat": "auxiliary.voice_chat.model",
                "background_review": "auxiliary.background_review.model", "side_question": "auxiliary.side_question.model",
                "image_generation": "image_gen.model", "cache_warm": "prompt_caching.cache_ttl",
                "prompt_suggestion": "display.prompt_suggestions",
                "plugin_fork:diary": None, "plugin_side_question": None, "brand_new_task": None}.items():
            self.helper(task)
            self.assertEqual(self.rows()[task]["setting"], setting, task)

    def test_an_unknown_task_gets_a_dash_and_no_invented_setting(self):
        self.helper("brand_<b>new", calls=3)
        html = gen_helpers.card(gen_helpers.collect())
        self.assertNotIn("<b>new", html)
        self.assertRegex(text(html), r"brand_&lt;b&gt;new a task this dashboard does not know ≈\$0\.00 — claude-a")
        self.assertNotIn("auxiliary.brand", html)

    def test_a_plugin_is_called_by_its_name(self):
        self.helper("plugin_fork:diary")
        self.assertIn("Plugin diary", self.page())

    def test_set_or_following_the_main_model(self):
        self.helper("vision")
        for block, pinned in (("    provider: openrouter\n    model: ''\n", True), ("    provider: auto\n    model: flash\n", True),
                              ("    base_url: http://127.0.0.1:1/v1\n", True), ("    provider: auto\n    model: ''\n", False),
                              ("    timeout: 30\n", False)):
            self.config("auxiliary:\n  vision:\n" + block)
            self.assertIs(self.rows()["vision"]["pinned"], pinned, block)
            self.assertIn("auxiliary.vision.model " + ("set " if pinned else "not set: follows the main model "), self.page())

    def test_a_review_with_a_model_but_no_provider_still_follows_the_chat(self):
        """agent/background_review.py _resolve_review_runtime(): half of the pair is ignored."""
        self.helper("background_review")
        for block, pinned in (("    model: flash\n", False), ("    provider: auto\n    model: flash\n", False),
                              ("    provider: openrouter\n    model: flash\n", True)):
            self.config("auxiliary:\n  background_review:\n" + block)
            self.assertIs(self.rows()["background_review"]["pinned"], pinned, block)

    def test_tasks_that_always_run_on_the_model_of_the_chat(self):
        self.helper("cache_warm")
        self.assertIsNone(self.rows()["cache_warm"]["pinned"])
        self.assertIn("prompt_caching.cache_ttl always the model of the chat", self.page())

    def test_without_a_config_file_nothing_is_claimed_about_the_setting(self):
        self.helper("vision")
        (self.home / "config.yaml").unlink()
        self.assertIsNone(self.rows()["vision"]["pinned"])
        self.assertIn("config.yaml not found", self.page())
        self.assertNotIn("follows the main model", self.page())

    def test_voice_is_called_a_conversation(self):
        self.helper("voice_chat", calls=2)
        self.assertIn("Voice replies a conversation, not a background task", self.page())


class UncheckedTests(HelperCase):
    def test_no_database_a_broken_one_and_a_foreign_one(self):
        db = self.home / "state.db"
        for content in (None, b"not a database at all, " * 100, b""):
            db.unlink()
            if content is not None:
                db.write_bytes(content)
            self.assertIsNone(gen_helpers.collect(), content)
            page = self.page()
            self.assertIn("could not be checked", page)
            self.assertNotIn("$", page)
            if content is None:
                db.write_bytes(b"")

    def test_nothing_booked_is_a_checked_zero(self):
        self.assertEqual(gen_helpers.collect(), {"rows": [], "separated": True})
        self.assertIn("booked no background requests", self.page())

    def test_nothing_but_names_and_numbers_gets_out(self):
        self.sql(("UPDATE sessions SET display_name=?, chat_id=?", (MARK, MARK)))
        self.config(f"auxiliary:\n  vision:\n    provider: openrouter\n    model: flash\n    api_key: {MARK}\n    base_url: http://{MARK}/\n")
        self.helper("vision", billing_base_url=f"http://{MARK}/v1")
        data = gen_helpers.collect()
        self.assertTrue(data["rows"])
        self.assertNotIn(MARK, json.dumps(data) + gen_helpers.card(data))


class OldSchemaTests(HelperCase):
    # persistence/sqlite/_schema.py: the table of v20, before `task` joined it in v22
    ddl = USAGE_DDL.replace("task TEXT NOT NULL DEFAULT '',", "").replace(", billing_mode, task))", ", billing_mode))")

    def test_a_table_without_tasks_is_not_a_zero(self):
        self.usage("chat", "anthropic", "claude-a", calls=9, estimated_cost_usd=3.0)
        self.assertEqual(gen_helpers.collect(), {"rows": [], "separated": False})
        self.assertIn("does not keep background tasks apart", self.page())
        self.assertNotIn("booked no", self.page())

    def test_no_such_table_at_all(self):
        self.sql("DROP TABLE session_model_usage")
        self.assertEqual(gen_helpers.collect(), {"rows": [], "separated": False})


if __name__ == "__main__":
    unittest.main()
