"""One sum on the whole page: what the big number says, the sentence under it says too, each part is named once, and the shares
count every request that was paid for. It must not depend on who wrote the list of the reserves: the owner or Hermes."""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_honest_numbers import DAY  # noqa: E402
from test_periods import PERIODS, PeriodCase, shown, usd  # noqa: E402

from hermes_dashboard import common, gen_models, gen_usage  # noqa: E402

MAIN = {"id": "openai-codex", "label": "Primary", "billing": "subscription", "subscription_usd_month": 20, "ref_in_per_m": 1}
# the owner has listed everything that costs money; Hermes knows only the chain as it is today
BY_HAND = [{"id": "anthropic", "label": "Claude", "rank": 1}, {"id": "gemini", "label": "Gemini", "rank": 2}, {"id": "xai", "label": "Grok", "rank": 3}]


class OneSum(PeriodCase):
    def setUp(self):
        super().setUp()
        self.sql("ALTER TABLE sessions ADD COLUMN actual_cost_usd REAL")
        (self.home / "config.yaml").write_text(
            "model:\n  default: gpt-test\n  provider: openai-codex\nfallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n", encoding="utf-8")
        for sid, days in (("m1", 1), ("m20", 20), ("m90", 90)):
            self.answer(sid, days, "openai-codex", "gpt-test", 0.0, 10)
            self.answer("r" + sid, days, "anthropic", "claude-sonnet-5", 1.0, 2)
            self.answer("o" + sid, days, "gemini", "gemini-3.5-flash", 0.5, 3)         # was the reserve until yesterday, or was asked by hand

    def answer(self, sid, days, provider, model, cost, calls):
        status = "included" if provider == "openai-codex" else "estimated"
        self.session(sid, provider=provider, model=model, ago=days * DAY, calls=calls, input_tokens=100_000)
        self.usage(sid, provider, model, calls=calls, first=days * DAY, input_tokens=100_000, estimated_cost_usd=cost, cost_status=status)

    def pages(self, by_hand: bool, **more) -> dict:
        self.use({"providers": {"primary": dict(MAIN, subscription_since=(common.today().replace(day=1)).isoformat()),
                                **({"paid": BY_HAND} if by_hand else {}), **more}})
        page = "".join(gen_usage.build()) + gen_models.build()
        return {d: shown(page, d) for d in PERIODS}

    @staticmethod
    def economics(page: str) -> str:
        return re.search(r"Economics · .*?(?=Routing health|Who answered)", page)[0]

    @staticmethod
    def big(card: str) -> float:
        return usd(r"(?:real money|incomplete|estimate) ≈ \$([\d.]+)", card)

    def test_the_sentence_names_the_sum_of_the_big_number(self):
        for by_hand in (True, False):
            for days, page in self.pages(by_hand).items():
                with self.subTest(by_hand=by_hand, days=days):
                    card = self.economics(page)
                    self.assertAlmostEqual(usd(r"Total [^≈]*≈\$([\d.]+)", card), self.big(card), places=2)

    def test_every_part_is_named_once_and_they_add_up(self):
        for more in ({}, {"prices": [{"id": "zai", "per_month": 15}]}):
            page = self.pages(False, **more)[30]
            words = re.search(r"Total over 30 days ≈\$[\d.]+: (.*?)\. ", self.economics(page))[1]
            parts = [float(x) for x in re.findall(r"\$([\d.]+)", words)]
            self.assertEqual(parts, [20.0, 2.0, 1.0] + ([15.0] if more else []), words)
            self.assertAlmostEqual(sum(parts), self.big(self.economics(page)), places=2)
            said = self.economics(page).split("Total over 30 days", 1)[1]
            self.assertEqual(said.count("$2.00"), 1, "the reserve is not added a second time")

    def test_without_a_tariff_to_compare_with_the_total_is_said_too(self):
        self.use({"providers": {"primary": dict(MAIN, ref_in_per_m=0)}})
        card = self.economics(shown("".join(gen_usage.build()), 30))
        self.assertAlmostEqual(usd(r"Total [^≈]*≈\$([\d.]+)", card), self.big(card), places=2)

    def test_requests_without_a_price_are_beside_the_total_and_not_in_it(self):
        self.session("x", provider="xai", model="grok-5", ago=DAY, calls=4, input_tokens=10)
        self.usage("x", "xai", "grok-5", calls=4, first=DAY, input_tokens=10)
        card = self.economics(self.pages(False)[30])
        self.assertAlmostEqual(usd(r"Total [^≈]*≈\$([\d.]+)", card), self.big(card), places=2)
        self.assertAlmostEqual(self.big(card), 23.0, places=2)
        self.assertIn("Requests without a price, not in the money: 4.", card)

    def test_both_lists_give_one_page_of_sums(self):
        hand, hermes = self.pages(True), self.pages(False)
        for days in PERIODS:
            with self.subTest(days=days):
                for what in (lambda p: self.big(self.economics(p)), lambda p: usd(r"Total [^≈]*≈\$([\d.]+)", self.economics(p)),
                             lambda p: usd(r"Paid share (\d+)%", p), lambda p: usd(r"Routing health .*?(\d+)% free", p),
                             lambda p: usd(r"Total ≈\$([\d.]+) \d", p)):
                    self.assertEqual(what(hermes[days]), what(hand[days]))

    def test_the_share_counts_every_paid_request(self):
        """Thirty days: 20 requests on the subscription, 4 to the reserve, 6 to another paid model."""
        page = self.pages(False)[30]
        self.assertIn("Paid share 33%", page)
        self.assertIn("67% free", page)
        self.assertRegex(page, r"Of 30 requests over 30 days, the subscription and free tiers covered 20; .*4.*6")

    def test_another_model_that_costs_nothing_is_not_paid(self):
        self.answer("f", 2, "openrouter", "some/model:free", 0.0, 10)
        page = self.pages(False)[30]
        self.assertIn("Paid share 25%", page, "10 of 40")
        self.assertIn("covered 30;", page)
