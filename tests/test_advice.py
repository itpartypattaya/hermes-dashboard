"""«What to change»: each rule fires on its threshold and not before, names the right setting, links to its card.

The inputs are what the collect() of the other cards returns; the settings come from a real config.yaml
and the jobs from a real cron/jobs.json of a synthetic home.
"""
from __future__ import annotations

import re
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_advice, gen_helpers  # noqa: E402

GOOD = {"helpers": {"rows": [], "separated": True}, "tools": [], "quota": [],
        "skills": {"unused": [], "total": 40, "tokens": 0, "since": 1.0, "early": False},
        "turns": {"turns": 50, "since": 1.0, "problems": {"failed": 0, "limit": 0, "interrupted": 0, "cut": 0}}}


class AdviceCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.session("jobs", source="cron", input_tokens=5_000, output_tokens=1_000)       # 60% of the subscription
        self.session("chat", input_tokens=3_000, output_tokens=1_000)

    def data(self, **changed) -> dict:
        return gen_advice.collect(**{**GOOD, **changed})

    def card(self, **changed) -> str:
        return gen_advice.card(self.data(**changed))

    def config(self, yaml: str):
        (self.home / "config.yaml").write_text(yaml, encoding="utf-8")

    @staticmethod
    def helpers(*rows) -> dict:
        full = [{"model": "claude-a", "owner": "Claude", "kind": "paid", "calls": 3, "in_tok": 1, "out_tok": 1, "pinned": False,
                 "setting": gen_helpers.setting_of(r["task"]), **r} for r in rows]
        return {"rows": full, "separated": True}

    def tool(self, kind, tool="terminal", loud=True, count=9, calls=30) -> dict:
        return {"tool": tool, "kind": kind, "code": 1 if kind == "exit_code" else None, "count": count, "days": 4,
                "first": self.now - 5 * DAY, "last": self.now - HOUR, "calls": calls, "loud": loud}

    def window(self, runs_out, reset=90, label="weekly window") -> dict:
        return {"key": "weekly", "label": label, "left": 40.0, "enough": runs_out is None, "since": self.now - DAY,
                "runs_out": None if runs_out is None else self.now + runs_out * HOUR,
                "reset": None if reset is None else self.now + reset * HOUR}

    @staticmethod
    def turns(limit) -> dict:
        return {"turns": 50, "since": 1_790_000_000.0, "problems": {"failed": 9, "limit": limit, "interrupted": 9, "cut": 9}}

    @staticmethod
    def skills(n, **kw) -> dict:
        return {"unused": [{"name": f"skill-{i}", "ours": True, "state": "active", "last": None, "created": None} for i in range(n)],
                "total": 40, "tokens": 1450, "since": 1.0, "early": False, **kw}

    def rules(self, **changed) -> list:
        return [i["rule"] for i in self.data(**changed)["items"]]


class HelperRule(AdviceCase):
    def test_a_dollar_is_the_threshold_and_a_task_is_counted_over_its_models(self):
        self.assertEqual(self.rules(helpers=self.helpers({"task": "vision", "usd": 0.99})), [])
        item, = self.data(helpers=self.helpers({"task": "vision", "usd": 0.4}, {"task": "vision", "usd": 0.6, "model": "claude-b"}))["items"]
        self.assertAlmostEqual(item["usd"], 1.0)
        self.assertEqual(item["models"], ["claude-b", "claude-a"])

    def test_it_names_the_dearest_task_its_money_and_its_settings(self):
        page = text(self.card(helpers=self.helpers({"task": "vision", "usd": 1.5}, {"task": "compression", "usd": 4.0})))
        self.assertIn("cheaper model for the task “Shortening long chats”", page)
        self.assertIn("≈$4.00 in 30 days on claude-a", page)
        self.assertIn("auxiliary.compression.provider and auxiliary.compression.model", page)
        self.assertIn("Other tasks above $1.00: 1.", page)
        self.assertNotRegex(page, r"(?i)\bsaves?\b", "a sum is known, a saving is not")

    def test_what_is_not_paid_or_has_no_model_of_its_own_is_left_alone(self):
        rows = self.helpers({"task": "vision", "usd": None, "kind": "subscription"}, {"task": "cache_warm", "usd": 9.0},
                            {"task": "prompt_suggestion", "usd": 9.0}, {"task": "plugin_fork:x", "usd": 9.0}, {"task": "voice_chat", "usd": 9.0})
        self.assertEqual(self.rules(helpers=rows), [])

    def test_the_subscription_is_offered_only_where_there_is_one(self):
        rows = self.helpers({"task": "vision", "usd": 2.0, "pinned": True})
        self.assertIn("within the subscription", text(self.card(helpers=rows)))
        conf = {"providers": {**self.conf["providers"], "primary": {"id": "openai", "label": "API", "billing": "usage"}}}
        self.use(conf)
        self.assertNotIn("subscription", text(self.card(helpers=rows)))

    def test_pictures_are_set_elsewhere(self):
        page = text(self.card(helpers=self.helpers({"task": "image_generation", "usd": 2.0, "pinned": None})))
        self.assertIn("image_gen.model", page)
        self.config("image_gen:\n  provider: openai\n  openai:\n    model: picture-1\n")
        page = text(self.card(helpers=self.helpers({"task": "image_generation", "usd": 2.0, "pinned": True})))
        self.assertIn("image_gen.openai.model", page, "the setting of the service wins over the common one")
        self.assertNotIn(".provider", page)


class ToolRule(AdviceCase):
    def test_every_kind_has_its_own_action_and_the_numbers(self):
        for kind, action in {"command_not_found": "Install the missing program", "no_access": "Give the agent access",
                             "auth": "Renew the key", "rate_limit": "less often", "network": "opens from the server",
                             "killed": "add memory", "timeout": "terminal.timeout"}.items():
            page = text(self.card(tools=[self.tool(kind)]))
            self.assertIn(action, page)
            self.assertIn("over 14 days: 9 of 30.", page)

    def test_silence_where_there_is_no_honest_advice(self):
        self.assertEqual(self.rules(tools=[self.tool("other"), self.tool("exit_code"), self.tool("timeout", "web_search"),
                                           self.tool("auth", loud=False)]), [])

    def test_a_failure_without_advice_does_not_hide_the_next_one(self):
        item, = self.data(tools=[self.tool("other", count=20), self.tool("auth", "mcp_mail"), self.tool("network")])["items"]
        self.assertEqual((item["kind"], item["tool"], item["more"]), ("auth", "mcp_mail", 1))


class OtherRules(AdviceCase):
    def test_the_step_limit(self):
        self.assertEqual(self.rules(turns=self.turns(2)), [], "failed and stopped answers are not the limit")
        self.config("agent:\n  max_turns: 90\n")
        page = text(self.card(turns=self.turns(3)))
        self.assertRegex(page, r"step limit since \d\d\.\d\d \d\d:\d\d: 3 of 50")
        self.assertIn("agent.max_turns (now 90)", page)
        self.config("agent:\n  max_turns: null\n")
        self.assertNotIn("now", text(self.card(turns=self.turns(3))))

    def test_unused_skills(self):
        self.assertEqual(self.rules(skills=self.skills(30, tokens=1_999)), [], "the skills card itself says it is not worth it")
        page = text(self.card(skills=self.skills(30, tokens=2_000)))
        self.assertIn("30 of them out of 40, and they take about 2 000 tokens", page)
        self.assertIn("hermes skills config", page)
        self.assertIn("skills.disabled", page)

    def test_the_quota_that_ends_before_its_reset(self):
        self.assertEqual(self.rules(quota=[self.window(None), self.window(50, None)]), [])
        page = text(self.card(quota=[self.window(50), self.window(20, 40, "session window")]))
        self.assertIn("Scheduled jobs take 60% of its tokens over 7 days (jobs: 2)", page, "the script-only job spends no quota")
        self.assertIn("quota (session window) ends on " + gen_advice._moment(self.now + 20 * HOUR), page, "the window that ends first")
        self.assertIn("cron.model with cron.model_provider", page)

    def test_nothing_to_move_past_the_reset_of_a_short_window(self):
        self.assertEqual(self.rules(quota=[self.window(1, 3)]), [])
        self.assertEqual(self.rules(quota=[self.window(1, 3), self.window(50)]), ["quota"])

    def test_a_moment_in_the_past_is_not_told_as_the_future(self):
        page = text(self.card(quota=[self.window(-1)]))
        self.assertIn("should have run out by now", page)
        self.assertNotIn(gen_advice._moment(self.now - HOUR), page)

    def test_jobs_that_spend_little_are_not_blamed_for_the_quota(self):
        self.session("long talk", input_tokens=20_000)
        self.assertEqual(self.rules(quota=[self.window(50)]), [])

    def test_the_quota_advice_is_silent_when_the_jobs_are_not_to_blame(self):
        self.config("cron:\n  model: cheap-one\n  model_provider: openrouter\n")
        self.assertEqual(self.rules(quota=[self.window(50)]), [], "all jobs already have another model")
        for empty in ("model: ''", "model: null", "model: ~", "model_provider: openai-codex"):
            self.config(f"cron:\n  {empty}\n")
            self.assertEqual(self.rules(quota=[self.window(50)]), ["quota"], empty)
        self.jobs({"id": "a", "provider": "anthropic", "model": "claude-a"}, {"id": "b", "no_agent": True}, {"id": "c", "enabled": False})
        self.assertEqual(self.rules(quota=[self.window(50)]), [])
        self.jobs({"id": "a", "provider": "openai-codex", "model": "gpt-test"})
        self.assertEqual(self.rules(quota=[self.window(50)]), ["quota"])


class CardTests(AdviceCase):
    def everything(self) -> dict:
        return {"helpers": self.helpers({"task": "vision", "usd": 2.0}), "tools": [self.tool("auth")], "turns": self.turns(3),
                "skills": self.skills(30, tokens=3_000), "quota": [self.window(50)]}

    def test_three_rows_the_rest_is_named(self):
        html = self.card(**self.everything())
        self.assertEqual(re.findall(r'<a class="att" href="#cost" data-go="cost" data-at="(\w+)"', html), ["quota", "helpers", "toolfail"])
        self.assertIn("…and 2 more: step limit, unused skills", text(html))
        self.assertEqual(html.count('id="advice"'), 1)

    def test_every_rule_leads_to_its_own_card(self):
        for rule, value in self.everything().items():
            at = {"tools": "toolfail", "turns": "answers", "skills": "skilluse"}.get(rule, rule)
            self.assertIn(f'data-at="{at}"', self.card(**{rule: value}), rule)

    def test_no_suggestions_is_not_praise(self):
        page = text(self.card())
        self.assertIn("No suggestions The page looks for:", page)
        self.assertNotIn("Not checked", page)
        self.assertNotIn("var(--ok)", self.card())

    def test_what_was_not_checked_is_named_once_and_changes_the_verdict(self):
        for rule, value, name in (("helpers", None, "background tasks"), ("helpers", {"rows": [], "separated": False}, "background tasks"),
                                  ("tools", None, "tool failures"), ("turns", None, "step limit"), ("quota", None, "subscription quota"),
                                  ("quota", [{**self.window(None), "enough": None}], "subscription quota"),
                                  ("skills", None, "unused skills"), ("skills", self.skills(0, early=True), "unused skills")):
            page = text(self.card(**{rule: value}))
            self.assertIn(f"Not checked: {name}.", page)
            self.assertIn("No suggestions in what could be checked", page)
        page = text(self.card(helpers=None, tools=None, turns=None, quota=None, skills=self.skills(30, tokens=3_000)))
        self.assertIn("Switch off the skills nobody opens", page)
        self.assertIn("Not checked: subscription quota, background tasks, tool failures, step limit.", page)
        self.assertIn("nothing to draw conclusions from", text(self.card(helpers=None, tools=None, turns=None, quota=None, skills=None)))

    def test_names_from_the_data_are_escaped(self):
        html = self.card(helpers=self.helpers({"task": "vision", "usd": 2.0, "model": "<img src=x>"}), tools=[self.tool("auth", "mcp_<i>x")])
        self.assertNotIn("<img", html)
        self.assertNotIn("<i>", html)
        self.assertIn("&lt;img src=x&gt;", html)


if __name__ == "__main__":
    unittest.main()
