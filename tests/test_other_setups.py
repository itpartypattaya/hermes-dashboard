"""The page of somebody whose agent is not a Codex subscription with a paid reserve and a Telegram chat.

Each case is an installation as Hermes v1.1.1 writes it: config.yaml in the core's own form, the tables of
persistence/sqlite/_schema_ddl.py, and in every row the provider, address and price status that the core books
for such a route (agent/usage_pricing.py). dashboard.json is absent unless the case is about it.
"""
from __future__ import annotations

import contextlib
import gc
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_dashboard import build, common, config, gen_banner, gen_events, gen_models, gen_usage, i18n, quota_history  # noqa: E402

HOUR, DAY = 3600, 86400

SESSIONS = """CREATE TABLE sessions (
    id TEXT PRIMARY KEY, runtime_revision INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL, user_id TEXT, session_key TEXT,
    chat_id TEXT, chat_type TEXT, thread_id TEXT, display_name TEXT, model TEXT, model_config TEXT, system_prompt TEXT,
    parent_session_id TEXT, started_at REAL NOT NULL, ended_at REAL, end_reason TEXT, message_count INTEGER DEFAULT 0,
    tool_call_count INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0, cache_write_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0,
    billing_provider TEXT, billing_base_url TEXT, billing_mode TEXT, estimated_cost_usd REAL, actual_cost_usd REAL,
    cost_status TEXT, cost_source TEXT, pricing_version TEXT, title TEXT, api_call_count INTEGER DEFAULT 0)"""
MESSAGES = """CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id), role TEXT NOT NULL, content TEXT,
    tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1)"""
USAGE = """CREATE TABLE session_model_usage (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, model TEXT NOT NULL,
    billing_provider TEXT NOT NULL DEFAULT '', billing_base_url TEXT NOT NULL DEFAULT '',
    billing_mode TEXT NOT NULL DEFAULT '', task TEXT NOT NULL DEFAULT '', api_call_count INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0, estimated_cost_usd REAL NOT NULL DEFAULT 0,
    actual_cost_usd REAL NOT NULL DEFAULT 0, cost_status TEXT, cost_source TEXT, first_seen REAL, last_seen REAL,
    PRIMARY KEY (session_id, model, billing_provider, billing_base_url, billing_mode, task))"""

URLS = {"openai-codex": "https://chatgpt.com/backend-api/codex", "anthropic": "https://api.anthropic.com",
        "openrouter": "https://openrouter.ai/api/v1", "openai-api": "https://api.openai.com/v1",
        "kimi-coding": "https://api.moonshot.ai/v1", "deepseek": "https://api.deepseek.com/v1",
        "minimax": "https://api.minimax.io/anthropic", "zai": "https://api.z.ai/api/paas/v4",
        "gemini": "https://generativelanguage.googleapis.com/v1beta", "xai": "https://api.x.ai/v1"}
OLLAMA = "http://localhost:11434/v1"


def text(html: str) -> str:
    html = re.sub(r"<(style|script)\b.*?</\1>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


class SetupCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(gc.collect)         # Windows does not delete a database somebody has not closed yet
        self.home = Path(tmp.name)
        (self.home / "cron").mkdir()
        (self.home / "cache").mkdir()
        (self.home / "cron" / "jobs.json").write_text('{"jobs": []}', encoding="utf-8")
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("MODEL_MAIN", "CODEX_SUB_USD_MO", "CODEX_WEEKLY_INPUT_BUDGET"):
            os.environ.pop(name, None)
        self.addCleanup(i18n.set_lang, "en")
        i18n.set_lang("en")
        self.now, self.count = time.time(), 0
        self.use({})

    # ── the installation ──
    def use(self, dashboard_json: dict):
        self.cfg = config.Config(dashboard_json)
        config.set_current(self.cfg)

    def yaml(self, text: str):
        (self.home / "config.yaml").write_text(text, encoding="utf-8")

    def db(self, *statements):
        with contextlib.closing(sqlite3.connect(self.home / "state.db")) as db:
            for st in statements:
                db.execute(*(st if isinstance(st, tuple) else (st,)))
            db.commit()

    def tables(self):
        self.db(SESSIONS, MESSAGES, USAGE)

    def answer(self, provider, model, cost=None, status=None, source="telegram", ago=HOUR, calls=1, i=1000, o=100, url=None,
               task="", chat="-1", old=False, session=None):
        """One conversation with this model, booked the way the core does it: `cost` None = it knows no price."""
        self.count += 1
        sid = session or f"s{self.count}"
        status = status or ("unknown" if cost is None else "estimated")
        origin = "none" if status in ("unknown", "included") else "official_docs_snapshot"
        url = URLS.get(provider, "") if url is None else url
        mode = "subscription_included" if status == "included" else None
        seen = self.now - ago
        if not session:
            self.db(("INSERT INTO sessions(id, source, chat_id, chat_type, display_name, model, started_at, input_tokens, output_tokens, "
                     "billing_provider, billing_base_url, billing_mode, estimated_cost_usd, cost_status, cost_source, api_call_count) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, source, chat, "dm", "Home", model, seen, i, o, provider, url, mode, cost or 0.0, status, origin, calls)))
        if not old:
            self.db(("INSERT INTO session_model_usage(session_id, model, billing_provider, billing_base_url, billing_mode, task, "
                     "api_call_count, input_tokens, output_tokens, estimated_cost_usd, cost_status, cost_source, first_seen, last_seen) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (sid, model, provider, url, mode or "", task, calls, i, o, cost or 0.0, status, origin, seen, seen)))
        return sid

    def tool(self, name: str, times: int = 1):
        for _n in range(times):
            self.db(("INSERT INTO messages(session_id, role, tool_name, timestamp) VALUES ('s1', 'tool', ?, ?)", (name, self.now - 60)))

    # ── what the owner sees ──
    def page(self, lang: str = "en") -> str:
        """The whole page as text, built the way cron builds it, only without the network."""
        log = io.StringIO()
        with mock.patch.object(build, "run_collectors"), contextlib.redirect_stderr(log):
            files = build.build_all(self.cfg, only_lang=lang, out_dir=self.home / "public")
        self.assertNotIn("failed", log.getvalue())
        self.html = files[0].read_text(encoding="utf-8")
        self.assertEqual(self.html.count("<div"), self.html.count("</div>"))
        return text(self.html)

    def cost(self) -> str:
        usage, analytics = gen_usage.build()
        self.usage, self.analytics, self.models = text(usage), text(analytics), text(gen_models.build())
        return f"{self.usage} {self.models} {self.analytics}"

    def total(self) -> str:
        """The money of "Economics", which has to be the total of "Spend by model" as well."""
        self.cost()
        economics = re.search(r"Economics · 30 days .*?(≈ \$[\d.]+|—) ", self.analytics).group(1).replace(" ", "")
        self.assertEqual(re.search(r"Total (≈\$[\d.]+|—) ", self.models).group(1), economics, "the two tables disagree")
        return economics


class MatrixTests(SetupCase):
    def test_anthropic_by_api_key(self):
        """The main model costs money: that money is the total, and nothing speaks of a subscription or a reserve."""
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 1.5, calls=10)
        self.answer("anthropic", "claude-opus-4-6", 0.5, source="cron", calls=2)
        self.assertEqual(self.total(), "≈$2.00")
        self.assertIn("Primary model · Anthropic claude-opus-4.6 usage billing ≈ $2.00 Hermes core estimate", self.usage)
        self.assertRegex(self.models, r"claude-opus-4-6 Anthropic ≈\$2\.00 12 ")
        self.assertIn("Who answered · 30 days requests: 12 100%", self.analytics)
        self.assertIn("No reserve model is set", self.analytics)
        for said in (self.usage.replace("If you pay a fixed subscription", ""), self.models, self.analytics):
            self.assertNotRegex(said, r"(?i)codex|subscription|paid fallback")

    def test_a_claude_subscription_is_told_by_the_owner(self):
        """Hermes books a sign-in with a Claude plan at the API price; the page says what to set, and obeys it."""
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: claude\n")
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 30.0, calls=10)
        self.cost()
        self.assertIn("If you pay a fixed subscription for it or use a free key, set providers.primary.billing", self.usage)
        self.use({"providers": {"primary": {"billing": "subscription", "subscription_usd_month": 100}}})
        self.cost()
        self.assertIn("Primary model · Anthropic claude-opus-4.6 subscription · $100/mo · tokens on top $0", self.usage)
        self.assertRegex(self.models, r"claude-opus-4-6 Anthropic in the subscription 10 .*Total ≈\$0\.00")
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$100 ")
        self.assertNotIn("If you pay a fixed", self.usage)

    def test_openrouter_with_free_models_and_a_reserve_on_the_same_provider(self):
        self.yaml("model:\n  default: anthropic/claude-opus-4.6\n  provider: openrouter\nfallback_providers:\n"
                  "- provider: openrouter\n  model: deepseek/deepseek-r2:free\n- provider: openrouter\n  model: openai/gpt-5.5\n")
        self.tables()
        self.answer("openrouter", "anthropic/claude-opus-4.6", 2.5, calls=10)
        self.answer("openrouter", "deepseek/deepseek-r2:free", 0.0, calls=4, ago=2 * HOUR)     # priced by the core at zero
        self.answer("openrouter", "openai/gpt-5.5", 0.25, ago=3 * HOUR)
        self.answer("openrouter", "mistral/large", None, source="cli", calls=3)                # a model with no price
        self.db("UPDATE session_model_usage SET actual_cost_usd = 2.75, cost_status = 'actual' WHERE model LIKE 'anthropic/%'")
        self.assertEqual(self.total(), "≈$3.00")
        self.assertRegex(self.models, r"claude-opus-4\.6 OpenRouter ≈\$2\.75 10 .*deepseek-r2:free OpenRouter free 4 .*"
                                      r"mistral/large OpenRouter price unknown 3 .*gpt-5\.5 OpenRouter gpt-5\.5 ≈\$0\.25 1 ")
        self.assertIn("Requests without a price, not in the money: 3.", self.models)
        self.assertIn("Main model — 13 Reserve models — 5", self.analytics, "no request is counted twice")
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 2)

    def test_a_price_reported_by_the_provider_is_money(self):
        """A provider plugin may report the price itself; the core stores it as an estimate with the status "actual"."""
        self.yaml("model:\n  default: grok-5\n  provider: grok\n")
        self.tables()
        self.answer("xai", "grok-5", 0.7, "actual")
        self.answer("xai", "grok-5-gift", 0.0, "actual", ago=2 * HOUR)
        self.assertEqual(self.total(), "≈$0.70")
        self.assertRegex(self.models, r"grok-5-gift xAI free 1 ")

    def test_a_price_lost_for_the_last_call_keeps_the_money_of_the_earlier_ones(self):
        """The status in a row is that of the last call, the money is of all of them."""
        self.yaml("model:\n  default: x/y\n  provider: openrouter\n")
        self.tables()
        self.answer("openrouter", "x/y", 5.0, "unknown", calls=9)
        self.assertEqual(self.total(), "≈$5.00")

    def test_openai_by_api_key(self):
        """`provider: openai` is not an id of the core: it answers through "custom", for which there is no price."""
        self.yaml("model:\n  default: gpt-5.5\n  provider: openai\n")
        self.tables()
        self.answer("custom", "gpt-5.5", None, url="https://api.openai.com/v1", calls=6)
        self.assertEqual(self.total(), "—")
        self.assertIn("Primary model · OpenAI gpt-5.5 price unknown — Hermes has no price for this model", self.usage)
        self.assertIn("put the tariff into providers.primary.ref_in_per_m and ref_out_per_m", self.usage)
        self.assertNotIn("$0", self.models)
        self.use({"providers": {"primary": {"ref_in_per_m": 1000, "ref_out_per_m": 10000}}})
        self.assertEqual(self.total(), "≈$2.00", "1000 tokens at $1000 and 100 at $10000 per million")
        self.yaml("model:\n  default: gpt-5.5\n  provider: openai-api\n")
        self.use({})
        self.answer("openai-api", "gpt-5.5", 0.3)
        self.cost()
        self.assertIn("Primary model · OpenAI gpt-5.5 usage billing ≈ $0.30", self.usage)

    def test_gemini_by_its_other_name_and_with_a_free_key(self):
        self.yaml("model:\n  default: gemini-3.1-pro\n  provider: google\n")
        self.tables()
        self.answer("gemini", "gemini-3.1-pro", 0.9, calls=5)
        self.assertEqual(self.total(), "≈$0.90")
        self.assertIn("Primary model · Gemini gemini-3.1-pro usage billing", self.usage)
        self.use({"providers": {"primary": {"billing": "free"}}})
        self.assertEqual(self.total(), "≈$0.00")
        self.assertIn("gemini-3.1-pro $0 per token", self.usage)

    def test_a_model_on_ones_own_server(self):
        """Four ways to name it in config.yaml; in the records it is "custom" with an address."""
        for head in (f"model:\n  default: qwen3:30b\n  provider: custom\n  base_url: {OLLAMA}\n",
                     f"model:\n  default: qwen3:30b\n  provider: ollama\n  base_url: {OLLAMA}\n",
                     f"model:\n  default: qwen3:30b\n  provider: custom:home-box\ncustom_providers:\n- name: home-box\n  base_url: {OLLAMA}\n",
                     f"model:\n  default: qwen3:30b\n  provider: home-box\nproviders:\n  home-box:\n    base_url: {OLLAMA}\n"):
            with self.subTest(head):
                (self.home / "state.db").unlink(missing_ok=True)
                self.yaml(head)
                self.assertEqual(common.primary()["billing"], "local", "known before the first answer")
                self.tables()
                self.answer("custom", "qwen3:30b", None, url=OLLAMA, calls=10)
                self.assertEqual(self.total(), "≈$0.00")
                self.assertIn("qwen3:30b own server · nobody bills per token", self.usage)
                self.assertRegex(self.models, r"qwen3:30b \S+( \S+)? own server 10 ")
                self.assertNotIn("price unknown", self.usage + self.models + self.analytics)
                self.assertNotIn("without a price, not in the money", self.usage + self.models + self.analytics)

    def test_the_address_decides_what_is_ones_own_server(self):
        for url, own in ((OLLAMA, 1), ("http://192.168.1.7:8000/v1", 1), ("http://[::1]:1234", 1), ("http://ollama:11434", 1),
                         ("http://100.64.0.9:11434/v1", 1), ("http://studio.local:1234/v1", 1), ("https://api.example.com/v1", 0),
                         ("https://8.8.8.8/v1", 0), ("moa://local", 0), ("", 0), (None, 0), ("http://[bad", 0)):
            self.assertEqual(common.own_server(url), own, url)

    def test_a_model_the_core_has_no_price_for(self):
        self.yaml("model:\n  default: brand-new-1\n  provider: zai\n")
        self.tables()
        self.answer("zai", "brand-new-1", None, calls=7)
        self.assertEqual(self.total(), "—")
        self.assertRegex(self.models, r"brand-new-1 Z\.AI price unknown 7 ")
        self.assertIn("Without a price 7", self.analytics)
        self.assertIn("Hermes does not know what the main model costs.", self.analytics)
        self.assertNotIn("$0", self.models)

    def test_the_main_model_was_changed_a_week_ago(self):
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.tables()
        self.answer("xai", "grok-5", 4.0, calls=20, ago=10 * DAY)
        self.answer("anthropic", "claude-opus-4-6", 1.0, calls=5)
        self.assertEqual(self.total(), "≈$5.00")
        self.assertIn("Primary model · Anthropic claude-opus-4.6 usage billing ≈ $1.00", self.usage)
        self.assertRegex(self.usage, r"Other models by the prices Hermes knows ≈ \$4\.00 .*xAI grok-5\. They are not the main model")
        self.assertIn("20% of the requests went to the main model", self.analytics)
        self.assertEqual(gen_banner.state()["active"], "primary")

    def test_a_quota_of_the_former_provider_is_not_shown_for_the_new_one(self):
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.tables()
        self.use({"providers": {"primary": {"quota_cache": "cache/codex_quota.json"}}})
        snap = {"fetched_at": datetime.now(timezone.utc).isoformat(), "plan": "plus", "provider": "openai-codex",
                "windows": [{"key": "session", "label": "session window", "remaining_percent": 4.0, "reset_at": None}]}
        for provider, shown in (("openai-codex", False), ("anthropic", True)):
            (self.home / "cache" / "codex_quota.json").write_text(json.dumps({**snap, "provider": provider}), encoding="utf-8")
            self.assertEqual("4% free" in gen_usage.quota_card(), shown, provider)
            self.assertEqual(quota_history.forecast() is not None, shown, provider)

    def test_messengers_other_than_telegram(self):
        """A forced switch in Discord is one, a run from the command line or the desktop app is not."""
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n")
        self.tables()
        for n, source in enumerate(("discord", "whatsapp", "slack", "cli", "desktop", "oneshot")):
            self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", source=source, ago=2 * HOUR, chat=str(n))
            self.answer("anthropic", "claude-sonnet-5", 0.1, source=source, chat=str(n))
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 3)
        self.cost()
        self.assertIn("forced sessions — 3 , deliberate, outside the interactive sources — 3", self.usage)
        self.assertRegex(self.usage, r"Discord 1 WhatsApp 1 Slack 1|Session sources · 30 days (?=.*Discord 1)(?=.*WhatsApp 1)(?=.*Desktop app 1)")
        self.assertIn("Codex did not answer — a session went to the reserve model Anthropic claude-sonnet-5", text(gen_events.build()))
        self.assertIn("The last answer came from a reserve model (Anthropic claude-sonnet-5", text(gen_banner.build()))
        chats = self.analytics[self.analytics.index("Requests by chat"):]
        self.assertIn("6 requests in 6 sessions", chats, "the runs of one's own are not chats")

    def test_no_messenger_at_all(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", source="cli", chat=None)
        self.cost()
        self.assertIn("Requests by chat · 30 days Nobody wrote to the agent through a messenger", self.analytics)
        self.assertEqual(gen_banner.build(), "")

    def test_a_state_db_from_before_the_usage_table(self):
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.db("""CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, model TEXT, started_at REAL NOT NULL,
                   message_count INTEGER DEFAULT 0, tool_call_count INTEGER DEFAULT 0, input_tokens INTEGER DEFAULT 0,
                   output_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0,
                   billing_provider TEXT, estimated_cost_usd REAL, cost_status TEXT, api_call_count INTEGER DEFAULT 0)""", MESSAGES)
        insert = ("INSERT INTO sessions(id, source, model, started_at, input_tokens, output_tokens, billing_provider, "
                  "estimated_cost_usd, cost_status, api_call_count) VALUES (?,?,?,?,?,?,?,?,?,?)")
        self.db((insert, ("a", "telegram", "claude-opus-4-6", self.now - HOUR, 10, 1, "anthropic", 1.25, "estimated", 3)),
                (insert, ("b", "cli", "claude-opus-4-6", self.now - HOUR, 10, 1, "anthropic", None, "unknown", 1)))
        self.assertEqual(self.total(), "≈$1.25")
        self.assertIn("Requests without a price, not in the money: 1.", self.usage)
        self.assertIn("does not say which chat a request came from", self.analytics)
        self.page()

    def test_a_new_empty_install(self):
        """No config.yaml and no state.db, then both without a single answer."""
        page = self.page()
        self.assertIn("Usage data unavailable (state.db).", page)
        self.assertNotRegex(page, r"(?i)codex|anthropic")
        self.yaml("model:\n  default: ''\n  provider: auto\n")
        self.tables()
        self.cost()
        self.assertNotIn("Total", self.models)
        self.assertIn("No model was asked anything in the last 30 days.", self.models)
        self.assertIn("no answers yet", self.usage)
        self.assertIn("set providers.primary.id", self.usage)
        self.page()

    def test_the_provider_is_auto(self):
        """Hermes picks by the keys it finds; its records name the one that answers with the model of config.yaml."""
        self.yaml("model:\n  default: anthropic/claude-opus-4.6\n  provider: auto\n")
        self.tables()
        self.answer("xai", "grok-5", 1.0, calls=9)
        self.answer("anthropic", "claude-opus-4-6", 2.0, calls=2, ago=2 * HOUR)
        self.cost()
        self.assertIn("Primary model · Anthropic anthropic/claude-opus-4.6 usage billing ≈ $2.00", self.usage)
        self.assertRegex(self.usage, r"Other models .*xAI grok-5")
        self.yaml("model: grok-5\n")
        self.assertEqual((common.primary_id(), common.primary_model()), ("xai", "grok-5"), "the short form of `model:`")


class ChainTests(SetupCase):
    HEAD = "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n"

    def chain(self, tail: str) -> list:
        self.yaml(self.HEAD + tail)
        paid, free = common.reserves()
        return [(e["id"], e["billing"], e["label"]) for e in sorted(paid + free, key=lambda e: e["rank"])]

    def test_every_form_the_core_accepts(self):
        """hermes_cli/fallback_config.py: a list, a lone mapping, the older key, and both keys together."""
        sonnet = [("anthropic", "usage", "Anthropic claude-sonnet-5")]
        for tail in ("fallback_providers:\n- model: claude-sonnet-5\n  provider: anthropic\n",                  # as Hermes writes it
                     "fallback_providers:\n  - provider: \"claude\"   # by its other name\n    model: 'claude-sonnet-5'\n",
                     "fallback_providers:\n  -\n    provider: anthropic\n    model: claude-sonnet-5\nstt:\n  provider: openai\n",
                     "fallback_providers: [{provider: anthropic, model: claude-sonnet-5}]\n",
                     "fallback_providers: {provider: anthropic, model: claude-sonnet-5}\n",
                     "fallback_providers:\n  provider: anthropic\n  model: claude-sonnet-5\n",
                     "fallback_model:\n  provider: anthropic\n  model: claude-sonnet-5\n",
                     "fallback_providers: []\nfallback_model:\n- provider: anthropic\n  model: claude-sonnet-5\n",
                     "fallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n  extra_body:\n    provider: nobody\n"
                     "    model: nothing\n  stops:\n  - model: x\nfallback_model:\n  provider: anthropic\n  model: claude-sonnet-5\n"):
            with self.subTest(tail):
                self.assertEqual(self.chain(tail), sonnet)

    def test_what_the_core_drops_is_not_a_reserve(self):
        for tail in ("", "fallback_providers: []\n", "fallback_providers:\n", "fallback_providers: ''\nfallback_model: {}\n",
                     "fallback_providers:\n- anthropic\n- claude-sonnet-5\n", "fallback_providers:\n- provider: anthropic\n",
                     "auxiliary:\n  vision:\n    fallback_providers:\n    - provider: anthropic\n      model: claude-sonnet-5\n",
                     "fallback_providers:\n- provider: openai-codex\n  model: gpt-5.6-terra\n"):       # the main model itself
            with self.subTest(tail):
                self.assertEqual(self.chain(tail), [])
        self.tables()
        self.assertIn("no reserve model is set: while it is unavailable, the agent is silent",
                      text(gen_banner.chain_card(self.cfg, gen_banner.state())))
        self.assertEqual(gen_banner.fallback_words(0, 0), ("na", "—", "no reserve model is set"))

    def test_a_config_cut_in_the_middle_of_a_write(self):
        self.assertEqual(self.chain("fallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n- provider: gem"),
                         [("anthropic", "usage", "Anthropic claude-sonnet-5")])

    def test_each_reserve_says_how_it_is_paid_for_in_its_order(self):
        self.assertEqual(self.chain(
            "fallback_providers:\n- provider: openrouter\n  model: a/b:free\n- provider: custom:home\n  model: qwen3\n"
            "- provider: openrouter\n  model: a/c\n- provider: anthropic\n  model: claude-sonnet-5\n- provider: anthropic\n"
            f"  model: claude-haiku-5\ncustom_providers:\n- name: home\n  base_url: {OLLAMA}\n"),
            [("openrouter", "free", "OpenRouter b:free"), ("custom", "local", "home qwen3"), ("openrouter", "usage", "OpenRouter c"),
             ("anthropic", "usage", "Anthropic claude-sonnet-5, claude-haiku-5")])
        self.tables()
        self.answer("openrouter", "a/b:free", 0.0)
        card = text(gen_banner.chain_card(self.cfg, gen_banner.state()))
        self.assertRegex(card, r"Codex gpt-5\.6-terra .* subscription reserve 1 OpenRouter b:free .*\$0 reserve 2 home qwen3 .* own server "
                               r"reserve 3 OpenRouter c .* usage reserve 4 Anthropic")

    def test_a_primary_that_is_down(self):
        """What the banner promises has to be true: the reserve is named, and without one nobody answers."""
        def down(**entry):
            (self.home / "auth.json").write_text(json.dumps({"credential_pool": {"anthropic": [entry]}}), encoding="utf-8")
        head = "model:\n  default: claude-opus-4.6\n  provider: anthropic\n"
        later = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        self.tables()
        for tail, said, active in (("", "No reserve model is set, so meanwhile nobody answers.", ""),
                                   ("fallback_providers:\n- provider: xai\n  model: grok-5\n", "Meanwhile the reserve model answers (xAI grok-5).", "xai"),
                                   (f"fallback_providers:\n- provider: ollama\n  model: qwen3\n  base_url: {OLLAMA}\n",
                                    "Meanwhile the reserve model answers (Ollama qwen3).", "free")):
            self.yaml(head + tail)
            for entry in ({"last_status": "exhausted", "last_error_reset_at": later}, {"last_status": "dead"}):
                down(**entry)
                banner = text(gen_banner.build())
                self.assertIn(said, banner)
                self.assertIn("Anthropic", banner)
                self.assertNotRegex(banner, "(?i)paid")
                self.assertEqual(gen_banner.state()["active"], active)

    def test_dashboard_json_wins(self):
        """Its list replaces the chain: a provider missing there is named, but its money is nobody's statement."""
        self.yaml(self.HEAD + "fallback_providers:\n- provider: xai\n  model: grok-5\n")
        self.tables()
        self.answer("anthropic", "claude-sonnet-5", None, i=1_000_000, o=0)
        self.answer("xai", "grok-5", 9.0)
        self.use({"providers": {"primary": {"id": "openai-codex", "label": "Mine", "billing": "subscription"},
                                "paid": [{"id": "anthropic", "label": "Claude", "in_per_m": 3.0, "out_per_m": 15.0}]}})
        self.assertRegex(self.cost(), r"Paid fallback · Claude PAID · usage billing ≈ \$3\.00")
        self.assertRegex(self.models, r"grok-5 not described in the settings — 1 .*Total ≈\$3\.00")
        self.assertIn("Another 1 went to other models", self.analytics)
        self.assertEqual(gen_banner.state()["active"], "anthropic")

    def test_a_reserve_without_a_price_is_not_zero_dollars(self):
        """Listed by hand without a tariff, or taken from config.yaml, for a model the core does not price."""
        self.yaml(self.HEAD + "fallback_providers:\n- provider: zai\n  model: glm-9\n")
        self.tables()
        self.answer("zai", "glm-9", None, calls=3)
        for conf in ({}, {"providers": {"paid": [{"id": "zai", "label": "GLM"}]}}):
            self.use(conf)
            self.cost()
            self.assertRegex(self.usage, r"(Reserve model · Z\.AI glm-9|Paid fallback · GLM) price unknown — Hermes has no price for this model")
            self.assertRegex(self.models, r"glm-9 \S+( glm-9)? price unknown 3 ")
            self.assertNotIn("$0.00/$0.00", self.usage)
            self.assertIn("Requests without a price, not in the money: 3.", self.analytics)


class PriceSettingTests(SetupCase):
    """GLM, Kimi, Qwen, MiniMax, DeepSeek and the rest: plans and tariffs the core has no price for, some of them in yuan."""

    def conf(self, *prices, rate=0, **providers):
        self.use({"providers": {"prices": list(prices), "cny_per_usd": rate, **providers}})
        self.assertEqual(self.cfg.validate(), [])

    def test_a_coding_plan_is_told_by_its_address(self):
        """One provider bills by tokens at one address and serves a prepaid plan at another; Hermes records the address."""
        self.yaml("model:\n  default: m-1\n  provider: zai\n")
        for url, plan in (("https://api.z.ai/api/coding/paas/v4", True), ("https://open.bigmodel.cn/api/coding/paas/v4", True),
                          ("https://api.kimi.com/coding", True), ("https://api.kimi.com/coding/v1", True),
                          ("https://api.stepfun.com/step_plan/v1", True), ("https://coding-intl.dashscope.aliyuncs.com/v1", True),
                          ("https://coding.dashscope.aliyuncs.com/v1", True),
                          ("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", True),
                          ("https://api.lkeap.cloud.tencent.com/plan/anthropic", True), ("https://api.z.ai/api/paas/v4", False),
                          ("https://open.bigmodel.cn/api/paas/v4", False), ("https://api.moonshot.cn/v1", False),
                          ("https://dashscope.aliyuncs.com/compatible-mode/v1", False), ("https://api.minimaxi.com/anthropic", False),
                          ("https://tokenhub.tencentmaas.com/v1", False), ("", False)):
            with self.subTest(url):
                self.assertEqual(common.on_plan(url), plan)
                (self.home / "state.db").unlink(missing_ok=True)
                self.tables()
                self.answer("zai", "m-1", None, url=url, calls=4)
                self.assertEqual(common.primary()["billing"], "subscription" if plan else "", "SQL and Python have to agree")

    def test_a_glm_plan_as_the_main_model(self):
        self.yaml("model:\n  default: glm-5.2\n  provider: glm\n")
        self.tables()
        self.answer("zai", "glm-5.2", None, url="https://api.z.ai/api/coding/paas/v4", calls=8)
        self.cost()
        self.assertIn("Primary model · Z.AI glm-5.2 subscription · tokens on top $0", self.usage)
        self.assertIn("The price of the subscription is not set", self.usage)
        self.assertRegex(self.models, r"glm-5\.2 Z\.AI in the subscription 8 ")
        self.assertNotIn("price unknown", self.usage + self.models)
        self.conf({"id": "zai", "per_month": 30})
        self.cost()
        self.assertIn("subscription · $30/mo · tokens on top $0", self.usage)
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$30\.00 ")

    def test_a_plan_in_yuan(self):
        self.yaml("model:\n  default: kimi-k3\n  provider: kimi\n")
        self.tables()
        self.answer("kimi-coding", "kimi-k3", None, url="https://api.kimi.com/coding", calls=8)
        self.conf({"id": "kimi-coding", "currency": "CNY", "per_month": 210}, rate=7)
        self.cost()
        self.assertIn("Primary model · Kimi kimi-k3 subscription · $30/mo", self.usage)
        self.assertRegex(self.analytics, r"≈ \$30\.00 ")
        self.conf({"id": "kimi-coding", "currency": "CNY", "per_month": 210})
        self.cost()
        self.assertNotRegex(self.usage + self.analytics, r"\$210|\$30\b")
        self.assertIn("Prices in yuan are not counted until providers.cny_per_usd is set.", self.analytics)

    def test_a_tariff_for_what_hermes_cannot_price(self):
        """DeepSeek has a price in Hermes, Kimi and GLM do not: the setting fills the gap and never replaces a known price."""
        self.yaml("model:\n  default: kimi-k3\n  provider: moonshot\nfallback_providers:\n- provider: deepseek\n  model: deepseek-v4-pro\n"
                  "- provider: zai\n  model: glm-5.2\n")
        self.tables()
        self.answer("kimi-coding", "kimi-k3", None, i=1_000_000, o=100_000)
        self.answer("deepseek", "deepseek-v4-pro", 0.8, i=1_000_000, o=100_000)
        self.answer("zai", "glm-5.2", None, i=1_000_000, o=0)
        self.assertEqual(self.total(), "≈$0.80")
        self.assertIn("Without a price 2", self.analytics)
        self.conf({"id": "kimi-coding", "currency": "CNY", "in_per_m": 14, "out_per_m": 70}, {"id": "zai", "in_per_m": 0.6},
                  {"id": "deepseek", "in_per_m": 99}, rate=7)
        self.assertEqual(self.total(), "≈$4.40", "3.00 for Kimi, 0.80 by Hermes, 0.60 for GLM")
        self.assertIn("Without a price 0", self.analytics)
        self.assertRegex(self.usage, r"Reserve model · Z\.AI glm-5\.2 PAID · usage billing ≈ \$0\.60")
        self.assertRegex(text(gen_banner.chain_card(self.cfg, {})), r"Kimi kimi-k3 .* \$2\.00/1M .*glm-5\.2 .* \$0\.60/1M")

    def test_a_plan_next_to_the_main_model_is_money_too(self):
        """MiniMax serves its plan and its API at one address, and Hermes prices both as the API: only the owner can tell."""
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\nfallback_providers:\n- provider: minimax\n  model: minimax-m2.7\n")
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 2.0, calls=5)
        self.answer("minimax", "minimax-m2.7", 0.5, calls=3)
        self.assertEqual(self.total(), "≈$2.50")
        self.conf({"id": "minimax", "per_month": 20})
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days estimate ≈ \$22\.00 .*Subscriptions \$20/mo")
        self.assertRegex(self.models, r"minimax-m2\.7 MiniMax in the subscription 3 .*Total ≈\$2\.00")

    def test_a_plan_beside_without_a_price_is_named(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: zai\n  model: glm-5.2\n")
        self.tables()
        self.answer("zai", "glm-5.2", None, url="https://api.z.ai/api/coding/paas/v4", calls=3)
        self.cost()
        self.assertIn("Subscriptions without a price, not in the total: Z.AI. The setting is providers.prices.", self.analytics)
        self.assertRegex(text(gen_banner.chain_card(self.cfg, {})), r"glm-5\.2 takes over when the previous model fails subscription")

    def test_a_plan_and_an_api_of_one_provider(self):
        """Calls at the address of the plan are inside it, the rest go by the tariff."""
        self.yaml("model:\n  default: glm-5.2\n  provider: zai\n")
        self.tables()
        self.answer("zai", "glm-5.2", None, url="https://api.z.ai/api/coding/paas/v4", calls=8, i=9_000_000, o=0)
        self.answer("zai", "glm-5.2", None, calls=2, i=1_000_000, o=0)
        self.conf({"id": "zai", "per_month": 30, "in_per_m": 0.6, "out_per_m": 2})
        self.cost()
        self.assertRegex(self.models, r"glm-5\.2 Z\.AI in the subscription 8 .*glm-5\.2 Z\.AI ≈\$0\.60 2 .*Total ≈\$0\.60")
        self.assertRegex(self.analytics, r"≈ \$30\.60 .*Subscriptions \$30/mo")

    def test_an_endpoint_of_ones_own_is_named_by_its_host(self):
        """Every such endpoint is "custom" in the records; the price belongs to one of them."""
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("custom", "qwen3-coder", None, url="https://api.siliconflow.cn/v1", i=1_000_000, o=0, source="cli")
        self.answer("custom", "ernie-5", None, url="https://qianfan.baidubce.com/v2", i=1_000_000, o=0, source="cli")
        self.conf({"id": "api.siliconflow.cn", "currency": "CNY", "in_per_m": 7}, rate=7)
        self.cost()
        self.assertRegex(self.models, r"qwen3-coder api\.siliconflow\.cn ≈\$1\.00 1 ")
        self.assertRegex(self.models, r"ernie-5 qianfan\.baidubce\.com price unknown 1 ")

    def test_the_lists_of_dashboard_json_are_completed_not_replaced(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("kimi-coding", "kimi-k3", None, i=1_000_000, o=0, source="cli")
        self.answer("xai", "grok-5", 9.0, source="cli")
        self.conf({"id": "kimi-coding", "in_per_m": 0.5}, paid=[{"id": "anthropic", "label": "Claude", "in_per_m": 3.0, "out_per_m": 15.0}])
        self.cost()
        self.assertRegex(self.models, r"grok-5 not described in the settings — 1 ")
        self.assertRegex(self.models, r"kimi-k3 Kimi ≈\$0\.50 1 ")
        self.assertIn("Total ≈$0.50", self.models)
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$0\.50 ")

    def test_dollars_and_yuan_are_not_added_up_without_a_rate(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("zai", "glm-5.2", None, i=1_000_000, o=0, source="cli")
        self.answer("kimi-coding", "kimi-k3", None, i=1_000_000, o=0, source="cli")
        both = ({"id": "zai", "currency": "USD", "in_per_m": 0.6}, {"id": "kimi-coding", "currency": "CNY", "in_per_m": 14},
                {"id": "minimax", "currency": "USD", "per_month": 20}, {"id": "stepfun", "currency": "CNY", "per_month": 70})
        self.conf(*both)
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days incomplete ≈ \$20\.60 ")
        self.assertRegex(self.models, r"glm-5\.2 Z\.AI ≈\$0\.60 1 ")
        self.assertRegex(self.models, r"kimi-k3 Kimi price unknown 1 ")
        self.assertIn("Subscriptions without a price, not in the total: StepFun.", self.analytics)
        self.assertIn("Prices in yuan are not counted until", self.analytics)
        self.conf(*both, rate=7)
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$32\.60 ", "20 + 10 a month, 0.60 + 2.00 by tariff")
        self.assertNotIn("Prices in yuan are not counted until", self.analytics)

    def test_a_price_for_a_provider_that_never_answered(self):
        """A plan is paid for whether or not it is used; a tariff without a single request costs nothing."""
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=3)
        self.conf({"id": "minimax", "per_month": 20}, {"id": "deepseek", "in_per_m": 5})
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$20\.00 .*Other subscriptions: \$20 a month\.")
        self.assertRegex(self.models, r"Total ≈\$0\.00 3 ")
        self.assertNotRegex(self.usage + self.models, "(?i)minimax|deepseek")

    def test_a_price_that_is_not_a_number_is_not_a_price(self):
        """dashboard.json is edited by hand: the page stands, and the money is called unknown, not zero and not a guess."""
        self.yaml("model:\n  default: glm-5.2\n  provider: zai\n")
        self.tables()
        self.answer("zai", "glm-5.2", None, calls=4)
        for price in ({"in_per_m": "0,6"}, {"in_per_m": "inf"}, {"in_per_m": -3}, {"per_month": "thirty"}, {"currency": "EUR", "in_per_m": 5}):
            with self.subTest(price):
                self.use({"providers": {"prices": [{"id": "zai", **price}]}})
                self.assertEqual(self.total(), "—")
                self.assertRegex(self.models, r"glm-5\.2 Z\.AI price unknown 4 ")
        self.page()

    def test_a_wrong_price_is_named_when_saved(self):
        bad = config.Config({"providers": {"prices": [{"per_month": "a lot", "currency": "EUR"}], "cny_per_usd": "seven"}}).validate()
        for key in ("prices[0].id", "prices[0].per_month", "prices[0].currency", "cny_per_usd"):
            self.assertTrue(any(key in e for e in bad), key)


class DoubtfulNumbersTests(SetupCase):
    """Two cards must not disagree, and what is not known must not read as zero."""

    CODEX = "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n"

    def prices(self, *entries, **providers):
        self.use({"providers": {"prices": list(entries), **providers}})

    def test_a_reserve_that_serves_a_plan_and_an_api(self):
        """The tokens inside the plan are paid by its monthly price: the card and the total must not count them again."""
        self.yaml(self.CODEX + "fallback_providers:\n- provider: zai\n  model: glm-5.2\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=10)
        self.answer("zai", "glm-5.2", None, url="https://api.z.ai/api/coding/paas/v4", calls=8, i=9_000_000, o=0)
        self.answer("zai", "glm-5.2", None, calls=2, i=1_000_000, o=0)
        self.prices({"id": "zai", "per_month": 30, "in_per_m": 0.6})
        self.cost()
        self.assertRegex(self.usage, r"Reserve model · Z\.AI glm-5\.2 PAID · usage billing ≈ \$0\.60 ")
        self.assertIn("Total ≈$0.60 20 ", self.models)
        self.assertRegex(self.analytics, r"Economics · 30 days real money ≈ \$30\.60 ")
        self.assertIn("Of 20 requests over 30 days, the subscription and free tiers covered 18; paid fallbacks — only 2", self.analytics)

    def test_a_main_model_that_has_not_answered_is_not_free(self):
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.tables()
        for conf in ({}, {"providers": {"primary": {"billing": "usage"}}}):
            self.use(conf)
            self.cost()
            self.assertIn("Main model — Reserve models", self.analytics)
            self.assertIn("The main model has not answered in these 30 days.", self.analytics)
            self.assertNotIn("costs nothing", self.analytics)

    def test_an_unknown_price_beside_a_subscription(self):
        self.yaml(self.CODEX)
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=3)
        self.answer("zai", "glm-5.2", None, calls=4, source="cli")
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days incomplete — ")
        self.assertIn("Requests without a price, not in the money: 4.", self.analytics)
        self.use({"providers": {"primary": {"subscription_usd_month": 20, "ref_in_per_m": 1.25, "ref_out_per_m": 10}}})
        self.cost()
        self.assertRegex(self.analytics, r"Economics · 30 days incomplete ≈ \$20\.00 .*Requests without a price, not in the money: 4\.")

    def test_a_group_without_a_single_price_is_not_zero(self):
        """The tiles of "Economics" are read on their own, without the small print below them."""
        self.yaml(self.CODEX + "fallback_providers:\n- provider: zai\n  model: glm-5.2\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=3)
        self.answer("zai", "glm-5.2", None, calls=4)
        self.use({"providers": {"primary": {"subscription_usd_month": 20, "ref_in_per_m": 1.25, "ref_out_per_m": 10}}})
        self.cost()
        self.assertRegex(self.analytics, r"30 days incomplete ≈ \$20\.00 .*Paid fallback price unknown .*not in the money: 4\.")
        self.assertNotIn("paid fallback ≈$0.00", self.analytics)
        self.use({})
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\nfallback_providers:\n- provider: zai\n  model: glm-5.2\n")
        self.answer("anthropic", "claude-opus-4-6", 2.0)
        self.answer("deepseek", "new-one", None, source="cli")
        self.cost()
        self.assertIn("Reserve models price unknown Other models price unknown", self.analytics)
        self.assertIn("set their price in providers.prices", self.usage)

    def test_a_tariff_in_one_list_and_a_plan_in_the_other(self):
        """`paid` has the tariff of the API, `prices` the month of the plan: the address says which of them a call belongs to."""
        self.yaml(self.CODEX)
        self.tables()
        self.answer("zai", "glm-5.2", None, url="https://api.z.ai/api/coding/paas/v4", calls=8, i=9_000_000, o=0)
        self.answer("zai", "glm-5.2", None, calls=2, i=1_000_000, o=0)
        self.prices({"id": "zai", "per_month": 30}, primary={"subscription_usd_month": 20},
                    paid=[{"id": "zai", "label": "GLM", "in_per_m": 1, "out_per_m": 2}])
        self.cost()
        self.assertRegex(self.usage, r"Paid fallback · GLM PAID · usage billing ≈ \$1\.00 ")
        self.assertRegex(self.models, r"Total ≈\$1\.00 10 ")
        self.assertRegex(self.analytics, r"≈ \$51\.00 ")

    def test_nobody_knows_the_main_model(self):
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 2.0)
        self.cost()
        self.assertIn("It is not known which model is the main one.", self.analytics)
        self.assertNotIn("costs nothing", self.analytics)

    def test_a_job_that_names_its_own_model_did_not_fall_back(self):
        """Hermes never lends the reserve chain to a job with a provider or a model of its own (cron/scheduler.py)."""
        self.yaml(self.CODEX + "fallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n")
        jobs = [{"id": "j1", "name": "digest", "enabled": True, "provider": "anthropic", "model": "claude-sonnet-5"},
                {"id": "j11", "name": "plain", "enabled": True, "provider": None, "model": None}]
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", ago=3 * HOUR)

        def job(sid, ago):
            self.answer("anthropic", "claude-sonnet-5", 0.1, source="cron", ago=ago)
            self.db(("UPDATE sessions SET id = ? WHERE id = ?", (sid, f"s{self.count}")),
                    ("UPDATE session_model_usage SET session_id = ? WHERE session_id = ?", (sid, f"s{self.count}")))
        job("cron_j1_20261226_100000", HOUR)
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 0)
        self.assertEqual(gen_banner.build(), "")
        self.assertNotIn("did not answer", text(gen_events.build()))
        self.db("CREATE TABLE session_admissions (seq INTEGER PRIMARY KEY, principal_id TEXT, target_session_id TEXT, request_id TEXT)",
                "INSERT INTO session_admissions(principal_id, target_session_id, request_id) VALUES ('cron-owner', 'local-9f', 'cron:j1:e1')")
        job("local-9f", HOUR / 2)                                   # the name of a cron session since Hermes 0.22.1
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 0)
        job("cron_j11_20261226_110000", 600)                        # this one runs on the main model, so it did fall back
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 1)
        self.assertIn("reserve model", text(gen_banner.build()))
        self.yaml(self.CODEX + "fallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\ncron:\n  model: claude-sonnet-5\n"
                  "  model_provider: claude\n")                    # one model for all jobs
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 0)

    def test_the_tiles_add_up_to_the_total(self):
        self.yaml(self.CODEX)
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=3)
        self.answer("xai", "grok-5", 4.0, source="cli")
        self.prices({"id": "minimax", "per_month": 10}, primary={"subscription_usd_month": 20})
        self.cost()
        self.assertRegex(self.analytics, r"≈ \$34\.00 spent · subscriptions and paid models Subscription \$20/mo Paid fallback ≈\$0\.00 "
                                         r".*Other models ≈\$4\.00 Other subscriptions \$10/mo ")

    FLOW, DEEP = "https://api.siliconflow.cn/v1", "https://api.deepinfra.com/v1/openai"
    OWN = f"custom_providers:\n- name: flow\n  base_url: {FLOW}\n- name: deep\n  base_url: {DEEP}\n"

    def test_two_endpoints_of_ones_own_are_two_reserves(self):
        """Both are "custom" in the records and differ by the address only."""
        self.yaml(self.CODEX + "fallback_providers:\n- provider: custom:flow\n  model: qwen3\n- provider: custom:deep\n  model: qwen3\n" + self.OWN)
        self.tables()
        self.answer("custom", "qwen3", None, url=self.FLOW, i=1_000_000, o=0)
        self.answer("custom", "qwen3", None, url=self.DEEP, i=1_000_000, o=0, ago=2 * HOUR)
        self.prices({"id": "api.siliconflow.cn", "in_per_m": 1}, {"id": "api.deepinfra.com", "in_per_m": 5})
        self.assertRegex(self.cost(), r"Reserve model · flow qwen3 .*?≈ \$1\.00 .*Reserve model · deep qwen3 .*?≈ \$5\.00 ")
        self.assertRegex(self.models, r"Total ≈\$6\.00 2 ")
        self.assertRegex(self.analytics, r"≈ \$6\.00 ")
        card = text(gen_banner.chain_card(self.cfg, gen_banner.state()))
        self.assertEqual(card.count("answering now"), 1)
        self.assertRegex(card, r"flow qwen3 takes over when the previous model fails · answering now")
        self.assertIn("(flow qwen3,", text(gen_banner.build()))

    def test_one_model_at_home_and_in_the_cloud(self):
        head = f"model:\n  default: qwen3\n  provider: custom\n  base_url: {OLLAMA}\n"
        self.yaml(head + "fallback_providers:\n- provider: custom:flow\n  model: qwen3\n" + self.OWN)
        self.tables()
        self.answer("custom", "qwen3", None, url=OLLAMA, calls=9, i=9_000_000, o=0)
        self.answer("custom", "qwen3", None, url=self.FLOW, calls=2, i=1_000_000, o=0)
        self.prices({"id": "api.siliconflow.cn", "in_per_m": 1})
        self.assertEqual([e["label"] for e in common.reserves()[0]], ["flow qwen3"])
        self.assertEqual(self.total(), "≈$1.00")
        self.assertRegex(self.usage, r"Primary model · Own server qwen3 own server")
        self.yaml(head + self.OWN)                             # and the same without a reserve: the cloud was chosen by hand
        self.assertEqual(self.total(), "≈$1.00")
        self.assertIn("Main model — 9 Other models — 2", self.analytics)
        self.yaml(self.CODEX + self.OWN)                       # neither is the main one
        self.cost()
        self.assertRegex(self.models, r"qwen3 Own server own server 9 .*qwen3 api\.siliconflow\.cn ≈\$1\.00 2 .*Total ≈\$1\.00")

    def test_the_banner_and_the_chain_name_the_same_model(self):
        """A paid model next to a free one at the same provider, both described in dashboard.json."""
        self.yaml("model:\n  default: a/b:free\n  provider: openrouter\n")
        self.use({"providers": {"primary": {"id": "openrouter", "label": "Free", "billing": "free"},
                                "paid": [{"id": "openrouter", "label": "Paid one", "model_like": "x/%", "in_per_m": 1, "out_per_m": 1}],
                                "free": [{"id": "gemini", "label": "Key A", "model": "g-1"}, {"id": "gemini", "label": "Key B", "model": "g-2"}]}})
        self.tables()
        self.answer("openrouter", "x/y", 0.5)
        self.assertIn("The last answer came from a paid model (Paid one", text(gen_banner.build()))
        self.assertRegex(text(gen_banner.chain_card(self.cfg, gen_banner.state())), r"Paid one usage-billed API · answering now")
        self.answer("gemini", "g-2", 0.0, ago=60)
        card = text(gen_banner.chain_card(self.cfg, gen_banner.state()))
        self.assertRegex(card, r"Key B free key · last resort · answering now")
        self.assertEqual(card.count("answering now"), 1)

    def test_the_codex_variables_are_about_codex(self):
        """budgets.env keeps the price and the budget of the Codex plan; another plan has its own."""
        os.environ.update(CODEX_SUB_USD_MO="20", CODEX_WEEKLY_INPUT_BUDGET="25000000")
        for provider, shown in (("openai-codex", True), ("kimi-coding", False)):
            (self.home / "state.db").unlink(missing_ok=True)
            self.yaml(f"model:\n  default: m\n  provider: {provider}\n")
            self.tables()
            self.answer(provider, "m", 0.0, "included")
            self.use({})
            self.cost()
            self.assertEqual("subscription · $20/mo" in self.usage, shown, provider)
            self.assertEqual("25.0M" in self.usage, shown, provider)
            self.assertEqual("$20/mo" in text(gen_banner.chain_card(self.cfg, gen_banner.state())), shown, provider)

    def test_a_host_the_way_people_and_programs_write_it(self):
        self.yaml(self.CODEX)
        self.tables()
        self.answer("custom", "m-1", None, url="https://API.my-box.example.com:8443/v1", i=1_000_000, o=0, source="cli")
        for name in ("api.my-box.example.com", "API.My-Box.example.com", "https://api.my-box.example.com:8443/v1", "api.my-box.example.com:8443"):
            self.prices({"id": name, "in_per_m": 2})
            self.cost()
            self.assertIn("Total ≈$2.00", self.models, name)
            self.prices({"id": name, "per_month": 9})
            self.cost()
            self.assertRegex(self.models, r"m-1 \S+ in the subscription", name)
        self.prices({"id": "api.my_box.example.com", "per_month": 9})
        self.cost()
        self.assertRegex(self.models, r"m-1 \S+ price unknown", "_ is a letter here, not any letter")


class RoughInputTests(SetupCase):
    """What a person writes by hand and what a failing disk leaves."""

    HEAD = "model:\n  default: claude-opus-4.6\n  provider: anthropic\n"

    def test_a_database_that_cannot_be_read(self):
        """Cut in half by a full disk, or locked: the page stands and says that there is no data."""
        self.yaml(self.HEAD)
        (self.home / "state.db").write_bytes(b"SQLite format 3\0" + b"\x10\0\x02\x02" + b"garbage" * 600)
        self.assertIsNone(build.collect_kpis(self.cfg)["SESS7"])
        self.assertIn("System overview", self.page_with_failures())
        self.assertEqual(common.primary()["billing"], "")

    def page_with_failures(self) -> str:
        with mock.patch.object(build, "run_collectors"), contextlib.redirect_stderr(io.StringIO()):
            return text(build.build_all(self.cfg, only_lang="en", out_dir=self.home / "public")[0].read_text(encoding="utf-8"))

    def test_an_address_with_a_typo(self):
        self.yaml("model:\n  default: m-1\n  provider: custom\n  base_url: http://[bad\nfallback_providers:\n- provider: custom\n"
                  "  model: m-2\n  base_url: http://[worse\n")
        self.tables()
        self.answer("custom", "m-1", None, url="http://[bad")
        self.assertIn("m-1 Own address price unknown", re.sub(r" +", " ", self.models if self.cost() else ""))
        self.page()

    def test_null_in_dashboard_json_is_the_same_as_nothing(self):
        self.yaml(self.HEAD)
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 1.5)
        self.use({"providers": {"prices": None, "paid": None, "free": None, "cny_per_usd": None, "primary": None, "fallback_sources": None},
                  "sources": None, "usage": {"oauth_groups": None, "tool_groups": None}, "chats": {"names": None}})
        self.assertEqual(self.cfg.validate(), [])
        self.assertEqual(self.total(), "≈$1.50")
        self.page()

    def test_a_list_of_something_else(self):
        """`"prices": ["zai"]` or one entry without the brackets: the page stands, and the mistake is named."""
        self.yaml(self.HEAD)
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 1.5)
        for key in ("prices", "paid", "free"):
            for wrong in (["zai"], {"id": "zai"}, "zai", 5):
                with self.subTest(f"{key}: {wrong}"):
                    self.use({"providers": {key: wrong}})
                    self.assertTrue(any(f"providers.{key} " in e for e in self.cfg.validate()), self.cfg.validate())
                    self.assertEqual(self.total(), "≈$1.50")
        self.use({"providers": {"prices": ["zai", {"id": "anthropic", "per_month": 20}]}})
        self.cost()
        self.assertIn("$20/mo", self.usage, "the good entry of the list is kept")

    def test_a_number_with_a_comma_costs_the_number_not_the_tab(self):
        self.yaml(self.HEAD)
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 1.5)
        self.answer("xai", "grok-5", 0.5)
        self.use({"providers": {"primary": {"subscription_usd_month": "20,5", "weekly_input_budget": "25 000 000", "ref_in_per_m": "3,0"},
                                "paid": [{"id": "xai", "label": "Grok", "in_per_m": "3,0", "out_per_m": None, "rank": "<i>r</i>"}]}})
        self.assertRegex(self.cost(), r"Paid fallback · Grok PAID · usage billing ≈ \$0\.50 ")
        self.assertNotIn("<i>r</i>", gen_usage.build()[0])
        self.page()

    def test_config_yaml_with_other_indents(self):
        """Hermes writes two spaces; a file made by hand may have four, or a list in brackets over several lines."""
        self.yaml("# mine\nstt:\n    provider: openai\nmodel:\n    # the clever one\n    default: claude-opus-4.6\n    provider: anthropic\n"
                  "auxiliary:\n    vision:\n        provider: gemini\n        model: g\n    title: x\n"
                  "fallback_providers: [\n  {provider: xai, model: grok-5},   # first\n  {provider: zai, model: glm-5.2}\n]\n"
                  "fallback_model:\n-   # the last one\n  provider: deepseek\n  model: d-1\n")
        self.assertEqual((common.primary_id(), common.primary_model()), ("anthropic", "claude-opus-4.6"))
        self.assertEqual((common.yaml_get("auxiliary.vision.model"), common.yaml_get("auxiliary.title")), ("g", "x"))
        self.assertEqual((common.yaml_get("vision.model"), common.yaml_get("model.vision.model")), ("", ""))
        self.assertEqual([e["id"] for e in common.reserves()[0]], ["xai", "zai", "deepseek"])

    def test_a_quota_file_in_the_home_folder(self):
        """The page reads "~/…" as the home folder; the collector has to write to the same place."""
        code = "import runpy,sys; print(runpy.run_path(sys.argv[1], run_name='x')['CACHE'])"
        path = ROOT / "hermes_dashboard" / "collectors" / "codex_quota.py"
        out = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True,
                             env={**os.environ, "HERMES_DASHBOARD_QUOTA_CACHE": "~/quota.json"}).stdout.strip()
        self.assertEqual(Path(out), config.Config({}).path_in_home("~/quota.json"))


class SpeedTests(SetupCase):
    def setUp(self):
        super().setUp()
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\nfallback_providers:\n- provider: xai\n  model: grok-5\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included")
        self.tool("vision_analyze", 2)

    def queries(self, work) -> list:
        seen, real = [], common.connect_ro

        def traced():
            db = real()
            db.set_trace_callback(seen.append)
            return db
        with mock.patch.object(common, "connect_ro", traced), mock.patch.object(gen_usage, "connect_ro", traced):
            work()
        return seen

    def test_the_messages_are_read_once(self):
        """They are the heavy table: tens of thousands of rows with whole files in them."""
        scans = [q for q in self.queries(gen_usage.build) if "FROM messages" in q]
        self.assertEqual(len(scans), 1)

    def test_who_is_the_main_model_is_asked_once_until_something_changes(self):
        self.assertEqual(common.primary()["billing"], "subscription")
        def ask():
            return common.primary(), common.reserves(), common.paid(), common.primary_id()
        self.assertGreater(len(self.queries(ask)), 0)
        self.assertEqual(self.queries(ask), [])
        self.yaml("model:\n  default: grok-5\n  provider: xai\n")
        self.assertEqual((common.primary()["id"], common.primary()["billing"]), ("xai", ""))
        self.answer("xai", "grok-5", 0.5)
        self.assertEqual(common.primary()["billing"], "usage", "a new answer in state.db is seen at once")
        i18n.set_lang("ru")
        self.yaml("")
        self.assertEqual(common.primary()["label"], "Основная модель")


class LooksTests(SetupCase):
    def test_the_google_groups_are_shown_only_where_somebody_uses_them(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included")
        self.tool("mcp__github__create_issue", 3)
        self.tool("mcp__github__list_issues", 2)
        self.cost()
        self.assertNotRegex(self.usage, "OAuth connectors|Gmail|Calendar")
        self.assertIn("github 5", self.analytics, "one server, one bar")
        self.tool("mcp__google_calendar__list_events", 4)      # the name as Hermes 1.0 writes it
        self.cost()
        self.assertRegex(self.usage, r"OAuth connectors .*Calendar 4 ")
        self.assertIn("Google Calendar 4", self.analytics)

    def test_a_chat_with_an_empty_counter_keeps_its_row(self):
        self.yaml("model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n")
        self.tables()
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", calls=2, i=7000)
        self.db("UPDATE sessions SET output_tokens = NULL")
        self.cost()
        self.assertRegex(self.analytics, r"Tokens · in\+out · top 4 Home · DM 7K")


class WholePageTests(SetupCase):
    """The parts of the page that build.py and the cron card draw themselves."""

    def test_nothing_foreign_is_said_on_the_page(self):
        self.yaml("model:\n  default: claude-opus-4.6\n  provider: anthropic\n")
        self.tables()
        self.answer("anthropic", "claude-opus-4-6", 1.5, calls=10)
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
            {"id": "a", "name": "digest", "enabled": True, "schedule": {"kind": "cron", "expr": "0 9 * * *"}},
            {"id": "b", "name": "local one", "enabled": True, "provider": "ollama", "model": "qwen3",
             "schedule": {"kind": "cron", "expr": "0 8 * * *"}}]}), encoding="utf-8")
        page = self.page()
        self.assertIn("Fallback · 7 days — no reserve model is set", page)
        self.assertIn("The main model (Anthropic) is paid by usage", page)
        self.assertIn("prices from Hermes", page)
        self.assertRegex(page, r"Primary · Anthropic · 1 digest .{0,20}09:00 billed per token by default\. Another model · 1 local one")
        cost = page[page.index("Money and limits"):].replace("If you pay a fixed subscription", "")
        self.assertNotRegex(cost, r"(?i)codex|paid fallback|fixed subscription|\$0\.00/1M")
        ru = self.page("ru")
        self.assertIn("Основная модель (Anthropic) оплачивается по расходу", ru)

    def test_a_missing_database_is_not_a_zero(self):
        self.assertIn("Input · 7 days — cron: —", self.page())


if __name__ == "__main__":
    unittest.main()
