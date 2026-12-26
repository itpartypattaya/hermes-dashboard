"""The reserve models are read from config.yaml, so nobody keeps a second list of them in dashboard.json.

Two things used to force one to: only an entry of providers.paid could name the file with the real bill, and only
providers.free could say that a key is free. Each case is an installation without either list.
"""
from __future__ import annotations

import json
import os
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_other_setups import SetupCase, text  # noqa: E402  (it puts the root of the repository on the path)
from hermes_dashboard import build, common, gen_banner, provider_status  # noqa: E402

CHAIN = """model:
  default: gpt-5.6-terra
  provider: openai-codex
fallback_providers:
- provider: anthropic
  model: claude-sonnet-5
- provider: gemini
  model: gemini-3.1-pro
- provider: gemini
  model: gemini-2.5-flash
"""
FREE = {"id": "gemini", "model": "gemini-2.5-flash", "free": True}


class Case(SetupCase):
    def setUp(self):
        super().setUp()
        for name in provider_status.ADMIN_KEYS:
            os.environ.pop(name, None)

    def prices(self, *entries, **providers):
        self.use({"providers": {"prices": list(entries), **providers}})
        self.assertEqual(self.cfg.validate(), [])


class AFreeKey(Case):
    """Hermes prices a call by its model and cannot see that the key costs nothing."""

    def test_one_model_of_a_provider_is_on_a_free_key(self):
        self.yaml(CHAIN)
        self.tables()
        self.answer("gemini", "gemini-3.1-pro", 0.5, calls=2)
        self.answer("gemini", "gemini-2.5-flash", 0.25, calls=7)
        self.assertEqual(self.total(), "≈$0.75", "nobody has said yet that a key is free")
        self.prices(FREE)
        self.assertEqual(self.total(), "≈$0.50")
        self.assertRegex(self.models, r"gemini-2\.5-flash Gemini free 7 ")
        self.assertRegex(self.models, r"gemini-3\.1-pro \S+( \S+)? ≈\$0\.50 2 ")
        chain = text(gen_banner.chain_card(self.cfg, gen_banner.state()))
        self.assertRegex(chain, r"claude-sonnet-5 .* usage .*gemini-3\.1-pro .* usage .*gemini-2\.5-flash .*\$0")

    def test_a_new_reserve_appears_by_itself(self):
        self.yaml(CHAIN)
        self.prices(FREE)
        self.yaml(CHAIN.replace("claude-sonnet-5", "claude-sonnet-9") + "- provider: xai\n  model: grok-7\n")
        self.use(self.cfg.given)
        paid, free = common.reserves()
        self.assertEqual([e["label"] for e in paid], ["Anthropic claude-sonnet-9", "Gemini gemini-3.1-pro", "xAI grok-7"])
        self.assertEqual([e["label"] for e in free], ["Gemini gemini-2.5-flash"])

    def test_a_free_key_outside_the_chain(self):
        """The same key names chats and reads pictures; no list of reserves mentions it."""
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        sid = self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included")
        self.answer("gemini", "gemini-2.5-flash", 0.25, calls=9, task="title", session=sid)
        self.answer("gemini", "gemini-9-flash", None, calls=4, i=1_000_000, o=0, source="cli")
        self.prices(FREE, {"id": "gemini", "in_per_m": 2})
        self.assertEqual(self.total(), "≈$2.00", "the tariff is for the model that is not free")
        self.assertRegex(self.models, r"gemini-2\.5-flash Gemini free 9 ")

    def test_the_main_model_on_a_free_key(self):
        self.yaml("model:\n  default: gemini-2.5-flash\n  provider: google\n")
        self.tables()
        self.answer("gemini", "gemini-2.5-flash", 0.25)
        for entry in (FREE, {"id": "gemini", "free": True}):
            self.prices(entry)
            self.assertEqual(common.primary()["billing"], "free")
            self.assertEqual(self.total(), "≈$0.00")
        self.prices({**FREE, "model": "gemini-3.1-pro"})
        self.assertEqual(self.total(), "≈$0.25", "another model is the free one")

    def test_a_model_of_the_same_provider_that_nobody_called_free(self):
        self.yaml(CHAIN)
        self.tables()
        self.answer("gemini", "gemini-2.5-flash-image", 0.25)
        self.prices(FREE)
        self.assertEqual(self.total(), "≈$0.25", "a longer name is another model")


    def test_a_free_key_says_nothing_about_the_other_models(self):
        """The key of one model is free; what the same provider answers with another one is money."""
        other = "- provider: gemini\n  model: gemini-2.5-flash\n"
        for head in ("model:\n  default: gemini-2.5-flash\n  provider: gemini\n",
                     "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n" + other,
                     "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n"):
            with self.subTest(head):
                (self.home / "state.db").unlink(missing_ok=True)
                self.yaml(head)
                self.tables()
                self.answer("gemini", "gemini-2.5-flash", 0.2, calls=3)
                self.answer("gemini", "gemini-3.1-pro", 0.5, calls=2, source="cli")
                self.prices(FREE)
                self.assertEqual(self.total(), "≈$0.50")
                self.assertRegex(self.models, r"gemini-3\.1-pro Gemini ≈\$0\.50 2 ")

    def test_a_tariff_is_not_charged_for_the_free_key(self):
        """Hermes knows no price for either model: the tariff is about the one that costs money."""
        for head in ("model:\n  default: gemini-9-pro\n  provider: gemini\n",
                     "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: gemini\n  model: gemini-9-pro\n"):
            with self.subTest(head):
                (self.home / "state.db").unlink(missing_ok=True)
                self.yaml(head)
                self.tables()
                sid = self.answer("gemini", "gemini-9-pro", None, i=1_000_000, o=0)
                self.answer("gemini", "gemini-2.5-flash", None, i=5_000_000, o=0, task="title", session=sid)
                self.prices(FREE, {"id": "gemini", "in_per_m": 2})
                self.assertEqual(self.total(), "≈$2.00")

    def test_the_banner_knows_that_the_key_is_free(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("gemini", "gemini-2.5-flash", 0.2)
        self.prices(FREE, paid=[{"id": "gemini", "label": "Gemini"}])
        self.assertEqual(self.total(), "≈$0.00")
        self.assertNotIn("paid model", text(gen_banner.build()))
        self.prices(FREE, paid=[{"id": "xai", "label": "Grok"}])
        self.cost()
        self.assertRegex(self.models, r"gemini-2\.5-flash Gemini free 1 ", "a list that does not name it, and the word that it is free")


class EveryStepOfTheChain(Case):
    """config.yaml has four entries, so there are four reserves, also when two of them are at one provider."""

    def steps(self) -> str:
        return text(gen_banner.chain_card(self.cfg, gen_banner.state()))

    def test_two_models_of_one_provider_are_two_reserves(self):
        self.yaml(CHAIN)
        self.tables()
        self.answer("gemini", "gemini-2.5-flash", 0.1)
        card = self.steps()
        self.assertRegex(card, r"reserve 1 Anthropic claude-sonnet-5 .* reserve 2 Gemini gemini-3\.1-pro takes over .* "
                               r"reserve 3 Gemini gemini-2\.5-flash takes over when the previous model fails · answering now")
        self.assertEqual(card.count("answering now"), 1)
        self.assertIn("claude-sonnet-5 → Gemini gemini-3.1-pro → Gemini gemini-2.5-flash", card)
        self.assertIn("The last answer came from a reserve model (Gemini gemini-2.5-flash,", text(gen_banner.build()))

    def test_the_order_is_that_of_config_yaml(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: gemini\n  model: gemini-3.1-pro\n"
                  "- provider: anthropic\n  model: claude-sonnet-5\n- provider: gemini\n  model: gemini-2.5-flash\n"
                  "- provider: gemini\n  model: gemini-2.5-flash\n")
        self.tables()
        self.assertRegex(self.steps(), r"reserve 1 Gemini gemini-3\.1-pro .* reserve 2 Anthropic .* reserve 3 Gemini gemini-2\.5-flash")
        self.assertNotIn("reserve 4", self.steps(), "the same model once more is not another step")

    def test_while_the_main_model_is_down_the_first_step_is_named(self):
        self.yaml(CHAIN.replace("anthropic", "gemini").replace("claude-sonnet-5", "gemini-9"))
        self.tables()
        with mock.patch.object(gen_banner, "primary_credential_problem", return_value=("cooldown", "")):
            self.assertIn("Meanwhile the reserve model answers (Gemini gemini-9).", text(gen_banner.build()))
            card = self.steps()
        self.assertEqual(card.count("next in line"), 1)
        self.assertRegex(card, r"Gemini gemini-9 takes over when the previous model fails · next in line")


class TheRealBill(Case):
    def bill(self, usd=50.0, days=1):
        through = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
        (self.home / "cache" / "anthropic_cost.json").write_text(json.dumps(
            {"source": "admin_api", "usd_30d": usd, "usd_7d": 9.0, "data_through": through}), encoding="utf-8")

    def started(self) -> int:
        with mock.patch.object(build.provider_status, "refresh"), mock.patch.object(
                build.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stderr="", stdout="")) as run:
            build.run_collectors(self.cfg)
        return sum("anthropic_cost" in str(c) for c in run.call_args_list)

    def test_the_bill_of_a_reserve_is_found_without_being_named(self):
        self.yaml(CHAIN)
        self.tables()
        self.answer("anthropic", "claude-sonnet-5", 2.0)
        self.assertEqual(self.total(), "≈$2.00")
        self.bill()
        self.assertEqual(self.total(), "≈$50.00")
        self.assertIn("real $ over 30 days", self.usage)
        self.bill(days=60)
        self.assertEqual(self.total(), "≈$2.00", "an old bill is not today's money")

    def test_the_collector_runs_when_there_is_something_to_collect(self):
        self.yaml(CHAIN)
        self.assertEqual(self.started(), 0, "neither a key nor a file")
        (self.home / "cache" / "cost_export.csv").write_text("usage_date_utc,cost_usd\n2026-01-01,1\n", encoding="utf-8")
        self.assertEqual(self.started(), 1, "an export somebody uploaded")
        (self.home / "cache" / "cost_export.csv").unlink()
        with mock.patch.dict(os.environ, {"ANTHROPIC_ADMIN_KEY": "made-up"}):
            self.assertEqual(self.started(), 1)
        export = self.home / "elsewhere.csv"
        with mock.patch.dict(os.environ, {"HERMES_DASHBOARD_ANTHROPIC_COST_CSV": str(export)}):
            self.assertEqual(self.started(), 0, "named, but not there")
            export.write_text("usage_date_utc,cost_usd\n2026-01-01,1\n", encoding="utf-8")
            self.assertEqual(self.started(), 1, "an export kept elsewhere")
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        with mock.patch.dict(os.environ, {"ANTHROPIC_ADMIN_KEY": "made-up"}):
            self.assertEqual(self.started(), 0, "the agent does not use this provider")

    def test_a_bill_is_not_added_to_an_estimate_of_the_same_calls(self):
        """The main model and a reserve of one account: the invoice covers both and does not say which is which."""
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\nfallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n")
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 3.0)
        self.answer("anthropic", "claude-sonnet-5", 2.0)
        self.bill()
        self.assertEqual(self.total(), "≈$5.00")
        self.use({"providers": {"primary": {"cost_cache": "cache/anthropic_cost.json"}}})
        self.assertEqual(self.total(), "≈$5.00", "also where the file is named by hand")

    def test_a_list_of_ones_own_still_wins(self):
        self.yaml(CHAIN)
        self.tables()
        self.answer("anthropic", "claude-sonnet-5", 2.0)
        self.bill()
        self.prices(paid=[{"id": "anthropic", "label": "Claude"}])
        self.assertEqual(self.total(), "≈$2.00", "it names no bill")


if __name__ == "__main__":
    unittest.main()
