"""Contract check against a real Hermes core: the core's own code writes the home, the dashboard reads it.

tests/ builds state.db, cron/jobs.json and config.yaml by hand, and every reader here fails open (a missing
table or column turns a number into "—" or a card into nothing), so a format change in Hermes would leave the
unit tests green and the pages quietly wrong. Here the core writes a home the way it does in production:
`hermes config set` writes config.yaml, `hermes cron create / run` writes jobs.json and runs one LLM job, one
script job and one failing script job, and `hermes -z` runs a one-shot turn that calls the memory tool. The
model is a stub OpenAI-compatible endpoint on 127.0.0.1 with fixed usage, so there is no network and no key,
and every number the dashboard shows is known in advance.

Needs Hermes core importable by this interpreter (`python -m hermes_cli.main`); CI installs the latest core
release (the `core-contract` job). Not part of `python -m unittest discover -s tests`: run
`python -m unittest discover -s contract -v`.

memory_store.db is not covered: the holographic memory plugin writes it, not the core.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_dashboard import common, config, gen_cron, gen_cron_history, gen_models  # noqa: E402
from hermes_dashboard import (gen_connectors, gen_helpers, gen_memory, gen_prompt, gen_rules, gen_settings_file, gen_tool_failures,  # noqa: E402
                              gen_turns, gen_usage, i18n, provider_status, skill_files)
from hermes_dashboard import build as dashboard_build  # noqa: E402

# Per model call: 1200 prompt tokens of which 1000 came from the prompt cache, 30 completion tokens.
PROMPT, CACHED, COMPLETION = 1200, 1000, 30
FRESH = PROMPT - CACHED
FAIL_ERROR = "disk check failed"
MEMORY_TEXT = "The user prefers tea."
PERSONA = "Contract persona: calm and brief."


class StubModel(BaseHTTPRequestHandler):
    """Answers every chat completion with the same text and usage. A user message with "remember" gets one
    `memory` tool call first, so the core runs a real tool and records it."""

    calls: list = []

    def log_message(self, *args):
        pass

    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            return self._json(200, {"object": "list", "data": [{"id": "stub-model", "object": "model"}]})
        self._json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if not self.path.endswith("/chat/completions"):
            return self._json(404, {"error": {"message": "not found"}})
        StubModel.calls.append({"stream": bool(request.get("stream"))})
        messages = request.get("messages", [])
        tools = {tool.get("function", {}).get("name") for tool in request.get("tools") or []}
        remember = any("remember" in str(m.get("content")) for m in messages if m.get("role") == "user")
        call = None
        if remember and "memory" in tools and not any(m.get("role") == "tool" for m in messages):
            call = {"index": 0, "id": "call_contract_1", "type": "function", "function": {
                "name": "memory", "arguments": json.dumps({"action": "add", "target": "memory",
                                                           "content": MEMORY_TEXT})}}
        usage = {"prompt_tokens": PROMPT, "completion_tokens": COMPLETION, "total_tokens": PROMPT + COMPLETION,
                 "prompt_tokens_details": {"cached_tokens": CACHED}}
        base = {"id": "chatcmpl-contract", "created": int(time.time()), "model": "stub-model"}
        text = "All quiet: nothing to report."
        if not request.get("stream"):
            message = {"role": "assistant", "content": None if call else text}
            if call:
                message["tool_calls"] = [{k: v for k, v in call.items() if k != "index"}]
            return self._json(200, dict(base, object="chat.completion", usage=usage, choices=[
                {"index": 0, "message": message, "finish_reason": "tool_calls" if call else "stop"}]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        delta = {"role": "assistant", "tool_calls": [call]} if call else {"role": "assistant", "content": text}
        for chunk in (dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}]),
                      dict(base, choices=[{"index": 0, "delta": {},
                                           "finish_reason": "tool_calls" if call else "stop"}]),
                      dict(base, choices=[], usage=usage)):
            self.wfile.write(f"data: {json.dumps(dict(chunk, object='chat.completion.chunk'))}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def environment(home):
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONIOENCODING="utf-8", NO_COLOR="1")
    env.pop("HERMES_SESSION_KEY", None)
    return env


def core(home, *args, ok=(0,)):
    """`hermes <args>` through this interpreter, so the core under test is the one importable here."""
    result = subprocess.run([sys.executable, "-m", "hermes_cli.main", *args], env=environment(home),
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if result.returncode not in ok:
        raise AssertionError(f"hermes {' '.join(args)} failed ({result.returncode}):\n"
                             f"{result.stdout}\n{result.stderr}")
    return result.stdout


def gateway_pid(home):
    """PID of the gateway Hermes says belongs to `home` (its own identity check), or None."""
    result = subprocess.run(
        [sys.executable, "-c", "import sys; from pathlib import Path; from gateway.status import "
         "live_gateway_pid_for_home as live; print(live(Path(sys.argv[1])) or '')", str(home)],
        env=environment(home), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    if result.returncode != 0:
        raise AssertionError(f"cannot ask Hermes for the gateway of {home}:\n{result.stderr}")
    return int(result.stdout.strip()) if result.stdout.strip() else None


def create(home, name, *args):
    output = core(home, "cron", "create", "every 1h", *args, "--name", name, "--deliver", "local")
    match = re.search(r"Created job: (\S+)", output)
    if not match:
        raise AssertionError(f"no job id in `hermes cron create` output:\n{output}")
    return match.group(1)


DASHBOARD = {
    "i18n": {"default": "en", "languages": ["en"]},
    "views": {"config_map": False},
    "providers": {"primary": {"id": "custom", "label": "Stub"}, "paid": [], "free": [],
                  "fallback_sources": ["telegram", "cron"]},
}


class CoreWrittenHome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        StubModel.calls = []
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.home = home = Path(tempfile.mkdtemp(prefix="dashboard-contract-"))
        (home / "scripts").mkdir()
        (home / "scripts" / "hello.py").write_text('print("all good")\n', encoding="utf-8")
        (home / "SOUL.md").write_text(PERSONA, encoding="utf-8")
        (home / "scripts" / "fail.py").write_text(
            f'import sys\nprint("{FAIL_ERROR}", file=sys.stderr)\nsys.exit(3)\n', encoding="utf-8")
        for key, value in (("model.provider", "custom"), ("model.default", "stub-model"),
                           ("model.base_url", f"http://127.0.0.1:{cls.server.server_port}/v1"),
                           ("memory.memory_char_limit", "3000"), ("memory.user_char_limit", "1500")):
            core(home, "config", "set", key, value)
        cls.llm_job = create(home, "morning brief", "Check the inbox and report")
        cls.script_job = create(home, "watchdog", "--no-agent", "--script", "hello.py")
        cls.broken_job = create(home, "broken watchdog", "--no-agent", "--script", "fail.py")
        core(home, "cron", "run", cls.llm_job)
        cron_calls = sum(call["stream"] for call in StubModel.calls)
        core(home, "cron", "run", cls.script_job)
        core(home, "cron", "run", cls.broken_job, ok=(0, 1))  # 1: the run failed, as it should
        core(home, "-z", "Please remember this")
        # Calls of the agent loop; a non-streamed call is an auxiliary one (the session title).
        cls.cron_calls = cron_calls
        cls.agent_calls = sum(call["stream"] for call in StubModel.calls)
        os.environ["HERMES_HOME"] = str(home)
        cls.cfg = config.Config(json.loads(json.dumps(DASHBOARD)))
        config.set_current(cls.cfg)
        i18n.set_lang("en")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        # The LLM turns started a gateway for this home in the background (`gateway run --idle-exit`). Its
        # cron jobs count as work, so it never idles out: left alone it outlives the test, and the deleted
        # home, for good. Stop it the way an operator would, scoped to this home only.
        try:
            leftover = gateway_pid(cls.home)
            if leftover is not None:
                core(cls.home, "gateway", "stop", "--yes")
                deadline = time.monotonic() + 60
                while leftover is not None and time.monotonic() < deadline:
                    time.sleep(0.5)
                    leftover = gateway_pid(cls.home)
        finally:
            shutil.rmtree(cls.home, ignore_errors=True)
        if leftover is not None:
            raise AssertionError(f"the gateway of the test home is still running (pid {leftover})")

    def test_the_core_wrote_what_the_scenario_needs(self):
        # Guards the fixture itself: without these the checks below would prove nothing.
        self.assertGreaterEqual(self.cron_calls, 1)
        self.assertGreater(self.agent_calls, self.cron_calls + 1)  # the one-shot turn: tool call + answer
        self.assertTrue((self.home / "state.db").is_file())

    def test_config_yaml_values(self):
        self.assertEqual(common.yaml_get("model.provider", ""), "custom")
        self.assertEqual(common.yaml_get("model.default", ""), "stub-model")
        memory = dashboard_build.memory_facts(self.cfg)
        self.assertEqual((memory["MEMLIM"], memory["USERLIM"]), (3000, 1500))
        # the Config view inside Hermes says "what is not here runs on the defaults": the core must go on leaving them out of the file
        found = {name: value for _group, name, value, _left_out in gen_settings_file.rows(gen_connectors.load_yaml_config())}
        self.assertEqual((found["model.default"], found["memory.memory_char_limit"]), ("stub-model", "3000"))
        self.assertLess(len(found), 30, sorted(found))
        stored = (self.home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        self.assertIn(MEMORY_TEXT, stored)
        self.assertEqual(memory["MEMCH"], len(stored))

    def test_the_parts_of_a_real_prompt_are_told_apart(self):
        """The marks between the parts are the core's own words; when they change, everything becomes "other"."""
        prompt = gen_prompt.collect()["cron"]
        self.assertEqual(prompt["parts"]["persona"]["chars"], len(PERSONA))
        self.assertIn("hermes", prompt["parts"])
        self.assertIsNotNone(prompt["tools"]["tokens"], "the core keeps the tool descriptions it sends")
        self.assertFalse(gen_rules.unchecked(gen_rules.collect()), "the rules could be compared")

    def test_the_limits_of_the_notes_are_the_ones_the_core_uses(self):
        from hermes_cli.config import DEFAULT_CONFIG
        for key, value in gen_memory.CORE_LIMITS.items():
            self.assertEqual(DEFAULT_CONFIG["memory"][key], value)

    def test_times_are_epoch_seconds(self):
        # Every window ("7 days", "30 days", the daily chart) compares these with strftime('%s', …): a text
        # timestamp would pass every window, so a week would silently count the whole history.
        import sqlite3
        now = time.time()
        with sqlite3.connect(self.home / "state.db") as db:
            for table, column in (("sessions", "started_at"), ("messages", "timestamp")):
                values = db.execute(f"SELECT typeof({column}), {column} FROM {table}").fetchall()
                self.assertTrue(values, table)
                for kind, value in values:
                    self.assertEqual(kind, "real", f"{table}.{column} = {value!r}")
                    self.assertLess(abs(now - value), 3600, f"{table}.{column} = {value!r}")

    def test_overview_numbers(self):
        k = dashboard_build.collect_kpis(self.cfg)
        expected = {
            "SESS7": 2, "SESS": 2, "PASSIVE7": 0,       # the cron LLM run and the one-shot turn
            "CRON7": 1,
            "FALLBACK7": 0, "PAIDCLI7": 0,
            "TOK7_CALLS": self.agent_calls,
            "TOK7_IN": FRESH * self.agent_calls,         # input means fresh tokens, the cache is apart
            "TOK7_OUT": COMPLETION * self.agent_calls,
            "TOK7_REASON": 0,
            "TOK7_CRON": FRESH * self.cron_calls,
            "MEMCALLS": 1,
        }
        self.assertEqual({key: k[key] for key in expected}, expected)
        self.assertGreaterEqual(k["MSGS"], 6)  # user + answer each, plus the tool call and its result

    def test_cron_cards(self):
        self.assertEqual(gen_cron.cron_db_stats(), (1, FRESH * self.cron_calls))
        card = gen_cron.efficiency_card()
        for label, value in (("Jobs enabled", 3), ("Script-only · no LLM", 2), ("LLM jobs · with a model", 1),
                             ("Jobs with problems", 1), ("LLM cron sessions · 7d", 1)):
            self.assertRegex(card, rf'<div class="uml">{re.escape(label)}</div><div class="umv">{value}</div>')
        self.assertRegex(card, rf"<b>broken watchdog</b> — error · [^<]*{FAIL_ERROR}")

    def test_job_telemetry_names_the_llm_job(self):
        card = gen_cron.job_telemetry_card()
        self.assertIn("morning brief", card, "the LLM cron run is not attributed to its job")
        self.assertNotIn("deleted job", card)
        row = re.search(r"<tr><td>morning brief</td><td>(\d+)</td>", card)
        self.assertIsNotNone(row, card)
        self.assertEqual(row.group(1), "1")

    def test_the_run_ledger_is_read(self):
        ledger = gen_cron_history.read_ledger()
        self.assertIsNotNone(ledger, "cron/executions.db is missing or has another schema")
        self.assertEqual({r["job"]: r["status"] for r in ledger["runs"]},
                         {self.llm_job: "completed", self.script_job: "completed", self.broken_job: "failed"})

    def test_tool_results_can_be_checked(self):
        self.assertEqual(gen_tool_failures.collect(), [], "one successful tool call: readable, and nothing repeats")

    def test_spend_by_model_counts_every_call(self):
        db = common.connect_ro()
        try:
            rows, _bills = gen_models.collect(db)
        finally:
            db.close()
        self.assertEqual([r["model"] for r in rows], ["stub-model"])
        # with the helper calls (session titles), which the core may or may not have booked by now
        self.assertGreaterEqual(rows[0]["calls"], self.agent_calls)
        self.assertLessEqual(rows[0]["calls"], len(StubModel.calls))

    def test_the_answer_of_the_one_shot_turn_is_counted(self):
        turns = gen_turns.collect()
        self.assertIsNotNone(turns, "state_meta / session_admissions have another schema")
        self.assertEqual((turns["turns"], sum(turns["problems"].values())), (1, 0), "the cron run is not an answer")
        top, = turns["top"]
        self.assertEqual(top["out_tok"], COMPLETION * top["calls"])
        self.assertEqual((top["in_tok"], top["cache"]), (FRESH * top["calls"], CACHED * top["calls"]))

    def test_background_tasks_are_booked_apart(self):
        self.assertTrue(gen_helpers.collect()["separated"])

    def test_cost_view(self):
        usage, analytics = gen_usage.build()
        self.assertNotEqual(usage, "")
        self.assertIn(common.fmt_tok(FRESH * self.agent_calls), usage)
        self.assertIn("memory", analytics)  # top tools

    def test_full_build_has_no_failed_section(self):
        cfgp = self.home / "dashboard" / "dashboard.json"
        cfgp.parent.mkdir(exist_ok=True)
        cfgp.write_text(json.dumps(DASHBOARD), encoding="utf-8")
        out = self.home / "public"
        result = subprocess.run(
            [sys.executable, "-m", "hermes_dashboard.build", "--config", str(cfgp), "--out", str(out)],
            env=dict(environment(self.home), PYTHONPATH=str(ROOT)), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        failed = [line for line in result.stderr.splitlines() if line.startswith(("[section]", "[config]"))]
        self.assertEqual(failed, [])
        page = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("LLM job telemetry · who spends tokens", page)
        self.assertNotIn("Usage data unavailable (state.db).", page)


class WhatHermesSaysAboutItsKeys(unittest.TestCase):
    """provider_status reads two commands made for people and scripts; the words it knows have to be the core's own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="dashboard-keys-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        cli = shutil.which("hermes", path=str(Path(sys.executable).parent)) or shutil.which("hermes")
        self.assertTrue(cli, "no hermes command next to this interpreter")
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home), "HERMES_DASHBOARD_HERMES_CLI": cli}))
            for name in [k for k in os.environ if k.endswith("_API_KEY")]:
                del os.environ[name]
            self.addCleanup(stack.pop_all().close)
        self.cli, self.cfg = cli, config.Config({})
        config.set_current(self.cfg)

    def listed(self, **marks) -> dict:
        """One key added by the core, marked the way the core marks a key that failed, and read through the command."""
        store = self.home / "auth.json"
        if not store.exists():
            core(self.home, "auth", "add", "openrouter", "--type", "api-key", "--api-key", "sk-or-contract", "--label", "me@example.com")
            self.fresh = store.read_text(encoding="utf-8")
        data = json.loads(self.fresh)
        data["credential_pool"]["openrouter"][0].update(marks)
        store.write_text(json.dumps(data), encoding="utf-8")
        code, out, err = provider_status._ask(self.cfg, self.cli, "auth", "list")
        self.assertEqual(code, 0, err)
        return provider_status.parse_auth_list(out, time.time())["openrouter"]

    def test_the_states_of_a_key(self):
        now = time.time()
        self.assertEqual(self.listed()["state"], "ok")
        resting = self.listed(last_status="exhausted", last_status_at=now, last_error_code=429, last_error_reason="usage_limit_reached",
                              last_error_reset_at=now + 29.5 * 3600)
        self.assertEqual((resting["state"], resting["reason"]), ("cooldown", "usage_limit_reached"))
        self.assertLessEqual(resting["until"], now + 29.5 * 3600 + 60)
        self.assertGreaterEqual(resting["until"] + resting["step"], now + 29.5 * 3600 - 60)
        self.assertEqual(self.listed(last_status="exhausted", last_status_at=now, last_error_code=401, last_error_reason="invalid_token")["state"], "rejected")
        self.assertEqual(self.listed(last_status="dead", last_status_at=now, last_error_code=401, last_error_reason="invalid_grant")["state"], "rejected")

    def test_why_there_are_no_limits(self):
        for provider, words in (("gemini", "no usage endpoint"), ("openai-codex", "no credential is configured")):
            doc, why = provider_status.ask_usage(self.cfg, self.cli, provider)
            self.assertIsNone(doc)
            self.assertIn(words, why)

    def test_a_plugin_without_the_command_of_the_map(self):
        """Without holographic, and with one that has no such command yet, Hermes refuses the question and the Memory tab stays as it was."""
        (self.home / "config.yaml").write_text("memory:\n  provider: holographic\n", encoding="utf-8")
        code, _out, _err = provider_status._ask(self.cfg, self.cli, "holographic", "map", "--json")
        self.assertNotIn(code, (0, -1))

    def test_the_reason_while_every_key_rests(self):
        from agent.account_usage import UsageCredentialUnavailable
        self.assertIn("cooling down", str(UsageCredentialUnavailable()))

    def test_the_document_of_the_limits(self):
        from datetime import datetime, timedelta, timezone
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow
        from hermes_cli.subcommands.usage import usage_snapshot_document
        at = datetime.now(timezone.utc)
        said = AccountUsageSnapshot(provider="openrouter", source="credits_api", fetched_at=at, details=("Credits balance: $7.42",), windows=(
            AccountUsageWindow(label="Weekly", used_percent=93.0, reset_at=at + timedelta(days=3)), AccountUsageWindow(label="API key quota", used_percent=25.0)))
        doc = provider_status.parse_usage(json.dumps(usage_snapshot_document(said)), "openrouter", time.time())
        self.assertEqual([(w["key"], w["remaining_percent"]) for w in doc["windows"]], [("weekly", 7.0), ("api key quota", 75.0)])
        self.assertAlmostEqual(common.parse_ts(doc["windows"][0]["reset_at"]), (at + timedelta(days=3)).timestamp(), delta=2)
        self.assertEqual(doc["details"], ["Credits balance: $7.42"])

    def test_the_words_of_a_balance(self):
        """The page translates these lines by their words, so the words have to be in the core."""
        import inspect
        from agent import account_usage
        code = inspect.getsource(account_usage)
        for words in ("Credits balance: $", "Credits balance: unlimited", "API key usage: $", '"today"', '"this week"', '"this month"',
                      "Extra usage: ", " banked"):
            self.assertIn(words, code)


class TheCapabilityMap(unittest.TestCase):
    """The map judges by rules and tables written down from the core: the core is asked the same about the same home."""

    SETTINGS = {
        "mcp_servers": {"plain": {"command": "npx"}, "no": {"command": "x", "enabled": False}, "word": {"command": "x", "enabled": "false"},
                        "old": {"command": "x", "enabled": True, "disabled": True}, "odd": {"command": "x", "enabled": "maybe"}},
        "plugins": {"enabled": ["listed", "both", "short", "painter", "ghost", "folder-of-short"], "disabled": ["both", "discord-platform"]},
        "telegram": {"enabled": True}, "email": {"enabled": False},
        "gateway": {"platforms": {"line": {"enabled": True}, "irc": {"enabled": True}}, "matrix": {"enabled": True}, "signal": {"enabled": "off"}},
        "platforms": {"slack": {"reply_to_mode": "all"}, "irc": {"enabled": False}, "email": {"enabled": True}, "ntfy-platform": {"enabled": True},
                      "feishu": {"enabled": True}, "sms": {"enabled": "false"}},
        "platform_toolsets": {"telegram": ["terminal", "browser"], "cli": ["hermes-cli"], "line": ["safe"], "signal": [], "slack": ["coding"], "matrix": ["debugging"],
                              "webhook": ["hermes-webhook"], "api_server": ["hermes-api-server"], "discord": ["no_mcp", "web"], "email": ["plain", "web"]},
        "agent": {"disabled_toolsets": "['tts']"},
        "skills": {"disabled": ["idle", "hermes-agent"]},
    }
    ASK = """
import json, sys
from pathlib import Path
import hermes_cli
sys.path.insert(0, str(Path(hermes_cli.__file__).parents[1]))
import hermes_yaml as yaml
from hermes_cli import plugins_discovery as d
from hermes_cli.config import load_config
from hermes_cli.config_defaults import DEFAULT_CONFIG as defaults
from hermes_cli.left_core_migration import LEFT_CORE
from hermes_cli.plugin_identity import bundled_plugins_dir
from hermes_cli.plugins_manifest import manifest_key
from agent.memory_provider import CORE_MEMORY_PROVIDER_SENTINELS
from agent.skill_utils import EXCLUDED_SKILL_DIRS, SKILL_SUPPORT_DIRS, get_disabled_skill_names, iter_skill_index_files
from gateway.config import Platform, load_gateway_config
from plugins.memory import list_memory_provider_names
from tools.mcp.models import mcp_server_enabled
from tools.toolsets import _get_platform_tools
home, conf = Path(sys.argv[1]), load_config()
found = d.collect_directory_manifests()
winners = d.resolve_manifest_winners(found)
gates = {k: d.gate_manifest(m, d._get_disabled_plugins(), d._get_enabled_plugins(), frozenset(winners)) for k, m in winners.items()}
bundled = bundled_plugins_dir()
manifests = {p.parent.name: yaml.safe_load(p.read_text(encoding="utf-8")) for p in (bundled / "platforms").glob("*/plugin.yaml")}
print(json.dumps({
    "plugins": {k: gates[k].action != "placeholder" or gates[k].enabled for k, m in winners.items() if m.source == "user"},
    "bundled": [[k, m.name] for k, m in winners.items() if m.source == "bundled" and not k.startswith("platforms/")],
    "mcp": {k: mcp_server_enabled(v) for k, v in conf["mcp_servers"].items()},
    "channels": {p.value: c.enabled for p, c in load_gateway_config().platforms.items()},
    "names": sorted({p.value for p in Platform.__members__.values()} | set(manifests)),
    "keys": {n: [e if isinstance(e, str) else e["name"] for e in m.get("requires_env") or []] for n, m in manifests.items()},
    "left": [[f.platform, f.plugin, f.plugin_key] for f in LEFT_CORE],
    "sets": {c: sorted(_get_platform_tools(conf, c)) for c in conf["platform_toolsets"]},
    "skills": sorted(p.parent.name for p in iter_skill_index_files(home / "skills", "SKILL.md")),
    "disabled": sorted(get_disabled_skill_names()), "no_skills": sorted(EXCLUDED_SKILL_DIRS), "support": sorted(SKILL_SUPPORT_DIRS),
    "memories": list_memory_provider_names(), "built_in": sorted(CORE_MEMORY_PROVIDER_SENTINELS),
    "defaults": [defaults["stt"]["enabled"], defaults["tts"]["provider"], defaults["web"]["keyless_fallback"], defaults["browser"]["engine"],
                 defaults["memory"]["memory_enabled"], defaults["memory"]["user_profile_enabled"], defaults["model"]],
}))
"""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="dashboard-map-", ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.home = home = Path(tmp.name)

        def write(path, text):
            (home / path).parent.mkdir(parents=True, exist_ok=True)
            (home / path).write_text(text, encoding="utf-8")
        write("config.yaml", json.dumps(cls.SETTINGS))          # JSON is YAML
        for folder, name in (("listed", "listed"), ("quiet", "quiet"), ("both", "both"), ("folder-of-short", "short"), ("image_gen/mine", "painter"),
                             ("late/deep", "deep")):
            write(f"plugins/{folder}/plugin.yaml", f"name: {name}\nversion: 1.0.0\ndescription: d\n")
            write(f"plugins/{folder}/__init__.py", "def register(ctx):\n    pass\n")
        write("plugins/junk/readme.txt", "x")
        for folder in ("mine", "cat/idle", "cat/used", "mine/references/inner", ".archive/gone", "hermes-agent"):
            write(f"skills/{folder}/SKILL.md", f"---\nname: {folder.rpartition('/')[2]}\ndescription: d\n---\n")
        write("skills/leftover/notes.txt", "x")
        ran = subprocess.run([sys.executable, "-c", cls.ASK, str(home)], env={**environment(home), "HERMES_DISABLE_LAZY_INSTALLS": "1"},
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        if ran.returncode:
            raise AssertionError(ran.stderr[-6000:])
        cls.core = json.loads(ran.stdout.strip().splitlines()[-1])
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(home)})
        env.start()
        cls.addClassCleanup(env.stop)
        config.set_current(config.Config({}))
        i18n.set_lang("en")

    def test_plugins(self):
        plugins = gen_connectors._installed()
        ours = {p["key"]: gen_connectors._plugin_state(p, names, self.SETTINGS) == gen_connectors.ON
                for p, names in zip(plugins, gen_connectors._identities(plugins))}
        self.assertEqual(ours, self.core["plugins"])

    def test_plugins_that_come_with_hermes(self):
        self.assertEqual({key: {key, name} for key, name in self.core["bundled"]}, {key: gen_connectors._bundled_names(key) for key in gen_connectors.BUNDLED})

    def test_servers(self):
        self.assertEqual({n: gen_connectors._server(n, s, self.SETTINGS)[0] == "on" for n, s in self.SETTINGS["mcp_servers"].items()}, self.core["mcp"])

    def test_channels(self):
        ours = {name: c["state"][0] == "on" for name, c in gen_connectors._channels(self.SETTINGS).items()}
        self.assertFalse(ours.pop("feishu"), "its plugin is not installed, and the core forgets the block")
        self.assertEqual(ours, {name: self.core["channels"].get(name, False) for name in ours})
        self.assertLessEqual({name for name, on in self.core["channels"].items() if on}, set(ours))

    def test_the_table_of_channels(self):
        self.assertEqual(sorted({*gen_connectors.CHANNELS, "local"}), self.core["names"])
        self.assertEqual({n: gen_connectors.CHANNELS[n][1].split(" + ") for n, keys in self.core["keys"].items() if keys},
                         {n: keys for n, keys in self.core["keys"].items() if keys})

    def test_what_left_the_core(self):
        left = {channel: plugin for channel, plugin, _key in self.core["left"] if channel}
        self.assertEqual({channel: plugin for channel, (_name, plugin) in gen_connectors.LEFT_CHANNELS.items()}, left)
        self.assertEqual(gen_connectors.LEFT_PLUGINS, {key: plugin for channel, plugin, key in self.core["left"] if key and not channel})

    def test_the_sets_of_tools(self):
        for name in ("web", "browser", "memory", "skills", "vision"):
            self.assertEqual(gen_connectors._held(self.SETTINGS, name)[1], gen_connectors._missing_in(c for c, sets in self.core["sets"].items() if name not in sets), name)
        servers = self.SETTINGS["mcp_servers"]
        self.assertEqual(gen_connectors._without_server("plain", servers, self.SETTINGS),
                         gen_connectors._missing_in(c for c, sets in self.core["sets"].items() if "plain" not in sets))
        self.assertFalse([c for c, sets in self.core["sets"].items() if "tts" in sets])
        self.assertEqual(gen_connectors._held(self.SETTINGS, "tts")[0], "agent.disabled_toolsets")

    def test_skills(self):
        self.assertEqual(sorted(s["path"].name for s in skill_files.found()), self.core["skills"])
        self.assertEqual(self.core["disabled"], ["idle"])
        own, _stock = gen_connectors.build_skills(config.current(), self.SETTINGS, "en")
        self.assertEqual([c["nm"] for c in own if c["status"] == "off"], ["idle"])
        self.assertEqual((set(self.core["no_skills"]), set(self.core["support"])), (skill_files.NOT_SKILLS, skill_files.SUPPORT))

    def test_what_is_there_without_any_setting(self):
        self.assertEqual(self.core["defaults"], [True, "edge", True, "auto", True, True, ""])
        self.assertEqual(self.core["memories"], [], "no memory comes with Hermes: `none` is right for a missing folder")
        self.assertLessEqual(set(self.core["built_in"]), gen_memory.BUILT_IN)


class ThePluginInHermes(unittest.TestCase):
    """The tree of tools/build_plugin.py, as the catalog would install it."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "tools"))
        import build_plugin
        tmp = tempfile.TemporaryDirectory(prefix="dashboard-plugin-", ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name)
        cls.plugin = cls.home / "plugins" / "hermes-agent-dashboard"
        build_plugin.write(cls.plugin)
        (cls.home / "config.yaml").write_text("plugins:\n  enabled: [hermes-agent-dashboard]\ntimezone: Asia/Bangkok\n", encoding="utf-8")

    def test_the_catalog_check_lets_it_in(self):
        said = " ".join(core(self.home, "plugins", "validate", str(self.plugin), "--require-sdk").split())
        self.assertIn("Validation passed", said)
        self.assertRegex(said, r"security scan \S+ safe")
        self.assertRegex(said, r"desktop surface \S+ stays inside")

    def test_the_real_server_gives_out_the_pages(self):
        self.serve("in_process")

    def test_and_so_does_the_plugin_host(self):
        """A process of its own for plugins: `plugins.isolation: host`, and always so for every agent after the first."""
        self.serve("host")

    def serve(self, isolation):
        """The web server of the core with its own login: it mounts the backend, and gives it the folder and the home of the profile."""
        (self.home / "config.yaml").write_text(f"plugins:\n  isolation: {isolation}\n  enabled: [hermes-agent-dashboard]\ntimezone: Asia/Bangkok\n",
                                               encoding="utf-8")
        shutil.rmtree(self.home / "plugin-data", ignore_errors=True)
        script = """
import json, sys, time
from pathlib import Path
import hermes_cli
sys.path.insert(0, str(Path(hermes_cli.__file__).parents[1]))     # as `hermes` itself does
from hermes_cli.plugins import discover_plugins
discover_plugins()
from fastapi.testclient import TestClient
from hermes_cli import web_server
web = TestClient(web_server.app, base_url="http://127.0.0.1:9119", client=("127.0.0.1", 50000))
key = {web_server._SESSION_HEADER_NAME: web_server._SESSION_TOKEN}
at = "/api/plugins/hermes-agent-dashboard"
stranger = [web.get(at + "/status").status_code, web.post(at + "/rebuild").status_code, web.get(at + "/page/index").status_code]
# the app names the language of Hermes in every question, and only its pages are built
first = web.get(at + "/status?lang=ru", headers=key).json()
started = web.post(at + "/rebuild?lang=ru", headers=key).json()
for _ in range(240):
    done = web.get(at + "/status?lang=ru", headers=key).json()
    if not done["building"]:
        break
    time.sleep(0.5)
print(json.dumps({"stranger": stranger, "first": first, "started": started, "done": done,
                  "html": web.get(at + "/page/index?lang=ru", headers=key).json()["html"],
                  "other": web.get(at + "/status?lang=de", headers=key).json()["built_at"],
                  "bad": web.get(at + "/page/config", headers=key).status_code}))
"""
        # a new home would be given the default plugins of Hermes, from the network and behind our back
        ran = subprocess.run([sys.executable, "-c", script], env={**environment(self.home), "HERMES_DISABLE_LAZY_INSTALLS": "1"}, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(ran.returncode, 0, ran.stderr[-6000:])
        got = json.loads(ran.stdout.strip().splitlines()[-1])
        self.assertEqual(got["stranger"], [401, 401, 401])
        self.assertEqual(got["first"], {"built_at": 0.0, "old": True, "building": False, "error": ""})
        self.assertTrue(got["started"]["building"])
        self.assertEqual(got["done"]["error"], "")
        self.assertIn('<html lang="ru"', got["html"])
        self.assertIn("UTC+7", got["html"])
        self.assertEqual(got["other"], 0.0, "a language nobody asked for was built")
        self.assertEqual(got["bad"], 404)
        log = (self.home / "plugin-data" / "hermes-agent-dashboard" / "build.log").read_text(encoding="utf-8")
        self.assertNotRegex(log, r"failed|YAML|Traceback")


if __name__ == "__main__":
    unittest.main()
