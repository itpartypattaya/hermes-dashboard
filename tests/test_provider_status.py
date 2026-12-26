"""The quota, the balances and the state of the keys come from Hermes itself, never from its key files.

`hermes auth list` says which key rests or was rejected, `hermes usage --json` what is left. These tests run a command
that prints the core's own words, build from it, and read the page.
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import hermes_words as hw
from hermes_dashboard import build, gen_attention, gen_banner, gen_connectors, gen_usage, i18n, provider_status, quota_history
from test_other_setups import SetupCase, text

HOUR, DAY = 3600, 86400
CHAIN = ("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: openrouter\n  model: a/b\n"
         "- provider: gemini\n  model: gemini-2.5-flash\n")


def stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%d.%m %H:%M")


class StatusCase(SetupCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("HERMES_DASHBOARD_HERMES_CLI")        # this home has a hermes of its own
        for name in ("ANTHROPIC_ADMIN_KEY", "HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY"):
            os.environ.pop(name, None)
        i18n.set_lang("en")
        self.now = time.time()
        self.yaml(CHAIN)
        self.tables()

    def hermes(self, pools, codex=None, openrouter=None, gemini=None):
        nothing = (1, "", hw.no_usage("x", hw.NO_ENDPOINT))
        hw.install(self.home, {"auth list": pools if isinstance(pools, tuple) else (0, hw.auth_list(**pools), ""),
                               "usage --provider openai-codex --json": codex or nothing,
                               "usage --provider openrouter --json": openrouter or nothing,
                               "usage --provider gemini --json": gemini or nothing})

    def collect(self) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            build.run_collectors(self.cfg)
        return err.getvalue()

    def asked(self) -> list:
        notes = list(self.home.glob("asked-*.json"))
        self.saw = [json.loads(n.read_text(encoding="utf-8")) for n in notes]
        for n in notes:
            n.unlink()
        return sorted(asked for asked, _keys in self.saw)

    def banner(self) -> str:
        return text(gen_banner.build())

    def chain(self) -> str:
        return text(gen_banner.chain_card(self.cfg, gen_banner.state()))

    def balance(self) -> str:
        return text(gen_usage.balance_card())

    def attention(self) -> dict:
        return gen_attention.collect("ok", 10, 10, [], {}, [], self.now, quota_history.forecast())


class TheKeyOfTheMainModel(StatusCase):
    def test_a_quota_that_ran_out_between_two_readings(self):
        """The last reading said 6% were left; the quota ended after it, and from then on Hermes gives no numbers. The page
        still has to say that the main model is out, and until when — to the minute, though Hermes counts in hours."""
        reset = self.now + 29 * HOUR + 1500
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Weekly", 94.0, reset)]), ""))
        self.collect()
        self.assertEqual(self.banner(), "")
        self.hermes({"openai_codex": [hw.LIMIT.format(left="1d 5h")]}, codex=(1, "", hw.no_usage("openai-codex", hw.COOLING)))
        self.collect()
        self.assertIn("Codex is unavailable", self.banner())
        self.assertIn(stamp(reset), self.banner())
        self.assertIn("unavailable until " + stamp(reset), self.chain())

    def test_the_hour_does_not_wander_between_builds(self):
        """Hermes cuts "1d 5h 59m" to "1d 5h": counted anew at every build, the promised time would creep forward, and the
        page would call the model back an hour too early."""
        self.hermes({"openai_codex": [hw.LIMIT.format(left="1d 5h")]})
        self.collect()
        first = gen_banner.state()["reset"]
        self.assertIn(first, (stamp(self.now + 30 * HOUR), stamp(self.now + 30 * HOUR + 60)))
        with mock.patch.object(provider_status.time, "time", return_value=self.now + 1700):
            self.collect()
        self.assertEqual(gen_banner.state()["reset"], first)

    def test_one_key_that_works_is_enough(self):
        self.hermes({"openai_codex": [hw.LIMIT.format(left="8h 43m"), ""]})
        self.collect()
        self.assertEqual(self.banner(), "")
        self.hermes({"openai_codex": [hw.LIMIT.format(left="8h 43m"), hw.READY]})
        self.collect()
        self.assertEqual(self.banner(), "", "its time has come, Hermes tries it on the next call")

    def test_the_first_key_to_come_back_counts(self):
        self.hermes({"openai_codex": [hw.LIMIT.format(left="3d 2h"), hw.REJECTED, hw.LIMIT.format(left="43m 10s")]})
        self.collect()
        self.assertRegex(self.banner(), f"{re.escape(stamp(self.now + 43 * 60 + 10))}|{re.escape(stamp(self.now + 44 * 60 + 10))}")

    def test_a_rejected_key_asks_for_a_new_login(self):
        for words, reason in ((hw.REJECTED, "invalid_token"), (hw.SIGNED_OUT, "invalid_grant")):
            self.hermes({"openai_codex": [words]})
            self.collect()
            self.assertIn("credential was rejected", self.banner())
            self.assertIn(reason, self.banner())
            self.assertIn("sign in again", self.chain())

    def test_a_pause_without_an_end(self):
        self.hermes({"openai_codex": [hw.NO_TIME]})
        self.collect()
        self.assertIn("is unavailable", self.banner())
        self.assertNotIn("recovery", self.banner())

    def test_the_pause_ends_by_itself(self):
        """No new build has asked, but the hour has passed: the page must not go on calling the model out."""
        self.hermes({"openai_codex": [hw.LIMIT.format(left="43m 10s")]})
        self.collect()
        with mock.patch.object(gen_banner.time, "time", return_value=self.now + HOUR), \
                mock.patch.object(provider_status.time, "time", return_value=self.now + HOUR):
            self.assertEqual(self.banner(), "")

    def test_words_nobody_has_seen_are_not_good_news(self):
        self.hermes({"openai_codex": [" benched for now (ask later)"]})
        self.collect()
        self.assertEqual(self.banner(), "")
        self.assertIn("hermes auth list", str(gen_attention.unchecked(self.attention())))

    def test_the_list_failed_but_the_limits_say_why(self):
        self.hermes((1, "", "Traceback: boom\n"), codex=(1, "", hw.no_usage("openai-codex", hw.COOLING)))
        self.collect()
        self.assertIn("is unavailable", self.banner())

    def test_a_provider_without_a_key_in_hermes_raises_no_alarm(self):
        """A server of one's own or a key in the environment is not in the list, and nothing is wrong with it."""
        self.hermes({"gemini": [""]})
        self.collect()
        self.assertEqual(self.banner(), "")
        self.assertNotIn("hermes auth list", str(gen_attention.unchecked(self.attention())))


class NobodyToAsk(StatusCase):
    def unchecked(self) -> str:
        return str(gen_attention.unchecked(self.attention()))

    def test_no_hermes_command_is_said_aloud(self):
        with mock.patch.object(provider_status.shutil, "which", return_value=None), \
                mock.patch.object(provider_status.Path, "home", return_value=self.home / "nobody"):
            log = self.collect()
        self.assertIn("provider_status", log)
        self.assertIn("hermes auth list", self.unchecked())

    def test_an_answer_of_yesterday_is_no_answer(self):
        self.hermes({"openai_codex": [""]})
        self.collect()
        self.assertNotIn("hermes auth list", self.unchecked())
        with mock.patch.object(provider_status.time, "time", return_value=self.now + DAY):
            self.assertIn("hermes auth list", self.unchecked())

    def test_an_old_core_that_has_no_such_command(self):
        """`hermes usage` came with Hermes 0.21.4: without it the state of the key still works, and the log says what is missing."""
        hw.install(self.home, {"auth list": (0, hw.auth_list(openai_codex=[hw.REJECTED]), "")})
        self.assertIn("invalid choice", self.collect())
        self.assertIn("credential was rejected", self.banner())

    def test_a_command_that_hangs_costs_a_card_not_the_page(self):
        self.hermes({"openai_codex": [""]})
        with mock.patch.object(provider_status, "TIMEOUT_S", 0.01):
            self.assertIn("provider_status", self.collect())

    def test_switched_off_on_purpose(self):
        self.hermes({"openai_codex": [hw.REJECTED]})
        self.use({"paths": {"hermes_cli": "off"}})
        self.assertEqual(self.collect(), "")
        self.assertEqual(self.asked(), [])
        self.assertNotIn("hermes auth list", self.unchecked())


class WhatIsLeft(StatusCase):
    ROUTER = (0, hw.usage("openrouter", [("API key quota", 25.0, None)], plan=None, details=[
        "Credits balance: $7.42", "API key usage: $12.58 total \u2022 $0.31 today \u2022 $4.02 this month"]), "")

    def test_the_balance_of_a_reserve(self):
        self.hermes({"openai_codex": [""], "openrouter": [""]}, codex=(0, hw.usage(windows=[("Session", 40.0, self.now + HOUR)]), ""),
                    openrouter=self.ROUTER)
        self.collect()
        card = self.balance()
        self.assertRegex(card, r"OpenRouter .*\$7\.42")
        self.assertIn("$12.58", card)
        self.assertIn("75% free", card)

    def test_a_balance_without_any_window(self):
        """An OpenRouter key without a limit of its own has a balance and nothing else."""
        self.hermes({"openrouter": [""]}, openrouter=(0, hw.usage("openrouter", details=["Credits balance: $0.00"], plan=None), ""))
        self.collect()
        self.assertIn("$0.00", self.balance())

    def test_who_does_not_tell_is_not_shown_as_zero(self):
        self.hermes({"openai_codex": [""], "gemini": [""]})
        self.collect()
        self.assertRegex(self.balance(), r"Gemini .*does not tell")
        self.assertNotIn("$0", self.balance())

    def test_an_api_key_of_anthropic(self):
        self.yaml("model:\n  default: claude-opus-5\n  provider: anthropic\n" + CHAIN[CHAIN.index("fallback"):])
        self.hermes({"anthropic": [""]})
        answers = json.loads(next(self.home.rglob("answers.json")).read_text(encoding="utf-8"))
        answers["usage --provider anthropic --json"] = (0, hw.usage(
            "anthropic", plan=None, reason="Anthropic account limits are only available for OAuth-backed Claude accounts."), "")
        hw.install(self.home, answers)
        self.collect()
        self.assertRegex(self.balance(), r"Anthropic .*does not tell")

    def test_words_nobody_has_seen_are_shown_as_they_are(self):
        self.hermes({"openrouter": [""]}, openrouter=(0, hw.usage("openrouter", details=["Loyalty points: 12 <b>"], plan=None), ""))
        self.collect()
        self.assertIn("Loyalty points: 12 &lt;b&gt;", self.balance())

    def test_a_failure_keeps_the_last_balance_and_its_age(self):
        self.hermes({"openrouter": [""]}, openrouter=self.ROUTER)
        with mock.patch.object(provider_status.time, "time", return_value=self.now - 5 * HOUR):
            self.collect()
        self.hermes({"openrouter": [""]}, openrouter=(1, "", hw.no_usage("openrouter", "the fetch failed: ConnectError")))
        path = self.home / "cache" / provider_status.FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        data["providers"]["openrouter"]["snapshot"]["fetched_at"] = hw.time.strftime("%Y-%m-%dT%H:%M:%S+00:00", hw.time.gmtime(self.now - 5 * HOUR))
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("ConnectError", self.collect())
        self.assertIn("$7.42", self.balance())
        self.assertIn("5 h ago", self.balance())

    def test_the_page_speaks_the_language_of_the_reader(self):
        self.hermes({"openrouter": [hw.LIMIT.format(left="8h 43m")], "gemini": [""]}, openrouter=self.ROUTER)
        self.collect()
        from test_language import english
        for lang in ("ru", "zh"):
            i18n.set_lang(lang)
            self.assertEqual(english(gen_usage.balance_card()), [], lang)


class TheQuotaCard(StatusCase):
    def test_the_quota_needs_no_setting(self):
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Session", 40.0, self.now + HOUR)]), ""))
        self.collect()
        self.assertIn("60% free", gen_usage.quota_card())
        quota_history.record()
        self.assertTrue((self.home / "cache" / "dashboard-quota-history.csv").exists())

    def test_the_head_of_the_view_names_where_the_quota_came_from(self):
        """Without a file in the settings it named nothing, and with one it named a copy."""
        self.assertNotIn("live quota", build.view_cost(self.cfg, "", ""))
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Session", 40.0, self.now + HOUR)]), ""))
        for stated in ("", "cache/codex_quota.json"):
            self.use({"providers": {"primary": {"quota_cache": stated}}})
            self.collect()
            self.assertIn("live quota from cache/provider-status.json", text(build.view_cost(self.cfg, "", "")))

    def test_the_file_named_in_the_settings_is_still_written(self):
        """Scripts of the owner read it: its fields stay as they were."""
        self.use({"providers": {"primary": {"quota_cache": "cache/codex_quota.json"}}})
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Weekly", 40.0, self.now + DAY)]), ""))
        self.collect()
        data = json.loads((self.home / "cache" / "codex_quota.json").read_text(encoding="utf-8"))
        self.assertEqual((data["plan"], data["provider"]), ("Plus", "openai-codex"))
        window = data["windows"][0]
        self.assertEqual((window["key"], window["remaining_percent"], window["upstream_label"]), ("weekly", 60.0, "Weekly"))
        self.assertAlmostEqual(window["reset_in_h"], 24.0, delta=0.2)


class Asking(StatusCase):
    def test_only_the_models_in_use_are_asked_and_the_silent_ones_once_a_day(self):
        self.hermes({"openai_codex": [""]})
        self.collect()
        self.assertEqual(self.asked(), ["auth list", "usage --provider gemini --json", "usage --provider openai-codex --json",
                                        "usage --provider openrouter --json"])
        self.collect()
        self.assertEqual(self.asked(), ["auth list"], "they said they have nothing to tell")
        with mock.patch.object(provider_status.time, "time", return_value=self.now + 2 * DAY):
            self.collect()
        self.assertEqual(len(self.asked()), 4)

    def test_the_main_provider_named_in_dashboard_json_is_the_one_asked(self):
        """config.yaml may name another one: a rejected Codex key says nothing about Anthropic."""
        self.use({"providers": {"primary": {"id": "anthropic", "label": "Claude"}}})
        self.hermes({"openai_codex": [hw.REJECTED], "anthropic": [""]})
        self.collect()
        self.assertEqual(self.banner(), "")
        asked = self.asked()
        self.assertIn("usage --provider anthropic --json", asked)
        self.assertNotIn("usage --provider openai-codex --json", asked)

    def test_another_name_of_the_same_provider(self):
        """config.yaml says "claude", the records and the list of keys say "anthropic"."""
        self.yaml("model:\n  default: claude-opus-5\n  provider: claude\n")
        self.hermes({"anthropic": [hw.REJECTED]})
        self.collect()
        self.assertIn("credential was rejected", self.banner())

    def test_a_name_from_a_settings_file_is_not_an_option(self):
        self.use({"providers": {"primary": {"id": "openai-codex"}, "paid": [{"id": "--help"}, {"id": "a & b"}, {"id": "openrouter"}]}})
        self.hermes({"openai_codex": [""]})
        self.collect()
        self.assertEqual(self.asked(), ["auth list", "usage --provider openai-codex --json", "usage --provider openrouter --json"])

    def test_no_name_no_mail_and_no_key_is_kept(self):
        """The first column of the list is a name people give their keys, and often it is their mail."""
        self.hermes({"openai_codex": [hw.REJECTED]})
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-1", "ANTHROPIC_ADMIN_KEY": "sk-ant-admin"}):
            log = self.collect()
        kept = (self.home / "cache" / provider_status.FILE).read_text(encoding="utf-8")
        for place in (kept, log, gen_banner.build(), gen_usage.balance_card()):
            self.assertNotIn("example.com", place)
        self.assertEqual(len(self.asked()), 4)
        self.assertEqual([keys for _asked, keys in self.saw if keys], [], "Hermes finds its keys itself")


class TheRealBill(StatusCase):
    def bill(self, source: str):
        self.use({"providers": {"paid": [{"id": "anthropic", "cost_cache": "cache/anthropic_cost.json"}]}})
        (self.home / "cache" / "anthropic_cost.json").write_text(json.dumps({"source": source, "usd_30d": 5}), encoding="utf-8")

    def test_a_key_that_lives_only_in_the_file_of_hermes(self):
        """Until 0.12 the collector took it from .env. The bill must not just stop: the page and the log say what to do."""
        (self.home / ".env").write_text("ANTHROPIC_ADMIN_KEY=sk-ant-admin-secret\n", encoding="utf-8")
        self.hermes({"openai_codex": [""]})
        self.bill("admin_api")
        self.assertIn("ANTHROPIC_ADMIN_KEY", self.collect())
        self.assertIn("ANTHROPIC_ADMIN_KEY", str(gen_attention.unchecked(self.attention())))
        with mock.patch.dict(os.environ, {"ANTHROPIC_ADMIN_KEY": "sk-ant-admin"}):
            self.assertNotIn("ANTHROPIC_ADMIN_KEY", str(gen_attention.unchecked(self.attention())))

    def test_a_bill_from_a_file_needs_no_key(self):
        self.hermes({"openai_codex": [""]})
        self.bill("csv")
        self.assertNotIn("ANTHROPIC_ADMIN_KEY", self.collect())
        self.assertNotIn("ANTHROPIC_ADMIN_KEY", str(gen_attention.unchecked(self.attention())))


class TheOldCommand(StatusCase):
    """The path and the two modes of codex_quota.py are written down in other people's crontabs."""

    def run_it(self, mode: str, **env):
        script = ROOT / "hermes_dashboard" / "collectors" / "codex_quota.py"
        clean = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "HERMES_DASHBOARD_HERMES_CLI")}
        with tempfile.TemporaryDirectory() as elsewhere:
            return subprocess.run([sys.executable, str(script), mode], cwd=elsewhere, capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, env={**clean, "HERMES_HOME": str(self.home), **env})

    def test_the_alert_says_what_it_said(self):
        reset = self.now + 3 * DAY
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Session", 10.0, self.now + HOUR), ("Weekly", 93.0, reset)]), ""))
        (self.home / "dashboard").mkdir(exist_ok=True)      # the zone of stamp(); without it the alert names the hour of this machine
        (self.home / "dashboard" / "dashboard.json").write_text('{"timezone": {"name": "UTC", "offset_hours": 0, "label": "UTC"}}', encoding="utf-8")
        done = self.run_it("--alert")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "\u26a0\ufe0f Subscription quota almost exhausted (weekly window): 7% left. "
                         f"Resets {stamp(reset)}. Answers will soon go to the paid fallback \u2014 consider pausing heavy tasks.")

    def test_nothing_to_say_does_not_wake_the_agent(self):
        for codex in ((0, hw.usage(windows=[("Weekly", 50.0, self.now + DAY)]), ""), (1, "", hw.no_usage("openai-codex", hw.COOLING))):
            self.hermes({"openai_codex": [""]}, codex=codex)
            self.assertEqual(self.run_it("--alert").stdout.strip(), '{"wakeAgent": false}')

    def test_a_failure_keeps_the_last_file(self):
        self.hermes({"openai_codex": [""]}, codex=(0, hw.usage(windows=[("Weekly", 50.0, self.now + DAY)]), ""))
        self.assertEqual(self.run_it("--write-cache").returncode, 0)
        cache = self.home / "cache" / "codex_quota.json"
        kept = cache.read_text(encoding="utf-8")
        self.assertIn('"remaining_percent": 50.0', kept)
        self.hermes({"openai_codex": [""]}, codex=(1, "", hw.no_usage("openai-codex", hw.COOLING)))
        done = self.run_it("--write-cache")
        self.assertEqual((done.returncode, cache.read_text(encoding="utf-8")), (0, kept))
        self.assertIn("cooling down", done.stderr)


class Connections(StatusCase):
    def cards(self, settings: dict) -> dict:
        return {c["nm"]: c for c in gen_connectors.build_web(self.cfg, settings, "en")}

    def test_a_search_that_is_used_is_shown_without_its_key(self):
        """Both are there from the start (hermes_cli/config_defaults.py); that they work is shown by the calls."""
        self.assertEqual({n: c["status"] for n, c in self.cards({}).items()}, {"Web search": "on", "Browser": "on"})
        self.tool("web_search", 2)
        self.tool("browser_navigate", 1)
        self.assertEqual({n: c["status"] for n, c in self.cards({}).items()}, {"Web search": "ok", "Browser": "ok"})

    def test_a_cloud_browser_named_in_the_settings(self):
        cards = self.cards({"browser": {"cloud_provider": "browserbase", "engine": "auto"}})
        self.assertEqual((set(cards), cards["Browserbase"]["status"]), ({"Web search", "Browserbase"}, "on"))


class NoKeyFiles(StatusCase):
    def test_the_build_never_opens_them(self):
        """Watches the real build, whatever way a file is opened."""
        for name in (".env", "auth.json"):
            (self.home / name).write_text("ANTHROPIC_ADMIN_KEY=sk\n", encoding="utf-8")
        self.hermes({"openai_codex": [hw.REJECTED]}, openrouter=WhatIsLeft.ROUTER)
        program = ("import os, sys\n"
                   "def watch(event, args):\n"
                   "    if event == 'open' and os.path.basename(str(args[0])) in ('.env', 'auth.json'):\n"
                   "        os.write(2, b'OPENED ' + str(args[0]).encode() + b'\\n')\n"
                   "sys.addaudithook(watch)\n"
                   "from hermes_dashboard import build, config\n"
                   "cfg = config.load_config(); config.set_current(cfg)\n"
                   "build.build_all(cfg, None, __import__('pathlib').Path(sys.argv[1]))\n")
        env = {**os.environ, "HERMES_HOME": str(self.home), "PYTHONPATH": str(ROOT)}
        done = subprocess.run([sys.executable, "-c", program, str(self.home / "public")], env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=100)
        self.assertTrue((self.home / "public" / "index.html").exists(), done.stderr[-600:])
        self.assertNotIn("OPENED", done.stderr)

    def test_no_code_names_them(self):
        """A branch the build above did not take would slip by, so the names themselves are looked for in the code."""
        for path in sorted((ROOT / "hermes_dashboard").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            notes = {id(n.body[0].value) for n in ast.walk(tree)
                     if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes:
                    self.assertIsNone(re.search(r"(^|/)\.env$|auth\.json", node.value), f"{path.name}:{node.lineno}")

    def test_the_engine_imports_nothing_of_the_core_for_the_quota(self):
        for name in ("collectors/codex_quota.py", "provider_status.py"):
            code = (ROOT / "hermes_dashboard" / name).read_text(encoding="utf-8")
            self.assertNotRegex(code, r"(?m)^\s*(from|import) (agent|hermes_cli|hermes_bootstrap)\b", name)


if __name__ == "__main__":
    unittest.main()
