"""The capability map answers as Hermes does: what works, what is on, what is off, what is missing, what is not installed.

The settings are given parsed (PyYAML is not on every machine), the folders are made on disk. The rules are those of the
core, v1.1.1: hermes_cli/plugins_discovery.py, plugins/memory/__init__.py, tools/mcp/models.py, gateway/config_loader.py,
tools/toolsets.py, agent/skill_utils.py, speech/transcription/transcriber.py, hermes_cli/config_defaults.py.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_dashboard import gen_connectors as g  # noqa: E402
from hermes_dashboard import i18n  # noqa: E402
from test_other_setups import DAY, HOUR, SetupCase  # noqa: E402

HOST = {"dot": "", "gwt": "", "sync": "", "sha": "", "commit": ""}
STATES = {"ok", "on", "off", "lack", "none", "unknown", "part"}


class MapCase(SetupCase):
    def cards(self, section: str, y: dict) -> dict:
        built = {"mcp": g.build_connectors, "plugins": g.build_plugins, "channels": g.build_channels,
                 "engine": g.build_engine, "web": g.build_web}[section](self.cfg, y, "en")
        names = [c["nm"] for c in built]
        self.assertEqual(len(names), len(set(names)), names)
        return {c["nm"]: c for c in built}

    def states(self, section: str, y: dict) -> dict:
        return {n: c["status"] for n, c in self.cards(section, y).items()}

    def write(self, path: str, text: str = "x"):
        f = self.home / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")

    def plugin(self, path: str, more: str = "", name: str | None = None, manifest: str = "plugin.yaml"):
        self.write(f"plugins/{path}/{manifest}", f"name: {name or path.rpartition('/')[2]}\nversion: 1.0\ndescription: Does a thing.\n{more}")

    def provider(self, name: str):
        self.plugin(name)
        self.write(f"plugins/{name}/__init__.py", "from agent.memory_provider import MemoryProvider\n")

    def call(self, tool: str, ago: float = HOUR, content: str = '{"result": "fine"}'):
        self.db(("INSERT INTO messages(session_id, role, tool_name, content, timestamp) VALUES ('s1', 'tool', ?, ?, ?)",
                 (tool, content, self.now - ago)))

    def heard(self, source: str, ago: float = HOUR, role: str = "user"):
        self.count += 1
        self.db(("INSERT INTO sessions(id, source, started_at) VALUES (?, ?, ?)", (f"h{self.count}", source, self.now - ago)),
                ("INSERT INTO messages(session_id, role, content, timestamp) VALUES (?, ?, 'hi', ?)", (f"h{self.count}", role, self.now - ago)))


class Plugins(MapCase):
    def test_nothing_is_on_until_it_is_listed(self):
        self.plugin("voice")
        card = self.cards("plugins", {})["voice"]
        self.assertEqual(card["status"], "off")
        self.assertIn("plugins.enabled", card["why"])
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["voice"]}}), {"voice": "on"})

    def test_the_list_of_the_switched_off_is_stronger(self):
        self.plugin("both")
        card = self.cards("plugins", {"plugins": {"enabled": ["both"], "disabled": ["both"]}})["both"]
        self.assertEqual(card["status"], "off")
        self.assertIn("plugins.disabled", card["why"])

    def test_a_plugin_that_is_named_and_not_there(self):
        card = self.cards("plugins", {"plugins": {"enabled": ["ghost"]}})["ghost"]
        self.assertEqual(card["status"], "none")
        self.assertIn("pip", card["ds"], "a plugin installed with pip cannot be seen from here")
        self.assertEqual(self.states("plugins", {"plugins": {"disabled": ["ghost"]}}), {}, "neither there nor wanted")

    def test_a_folder_without_a_manifest_is_no_plugin(self):
        self.write("plugins/junk/readme.txt")
        self.assertEqual(self.states("plugins", {}), {})

    def test_the_name_in_the_manifest_is_the_name(self):
        self.plugin("hermes-short-plugin", name="short")
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["short"]}}), {"short": "on"})
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["hermes-short-plugin"]}}), {"short": "off", "hermes-short-plugin": "none"})

    def test_inside_a_category_the_path_and_the_name_both_count(self):
        self.plugin("image_gen/mine", name="painter")
        for entry in ("image_gen/mine", "painter"):
            self.assertEqual(self.states("plugins", {"plugins": {"enabled": [entry]}}), {"image_gen/mine": "on"}, entry)
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["mine"]}})["image_gen/mine"], "off")

    def test_plugin_yml_is_a_manifest_too(self):
        self.plugin("late", manifest="plugin.yml")
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["late"]}}), {"late": "on"})

    def test_a_manifest_that_cannot_be_read(self):
        self.write("plugins/broken/plugin.json", '{"name": "bro')
        card = self.cards("plugins", {"plugins": {"enabled": ["broken"]}})["broken"]
        self.assertEqual((card["status"], card["why"]), ("lack", "a readable plugin.json"))

    def test_what_comes_with_hermes_is_not_missing(self):
        y = {"plugins": {"enabled": ["disk-cleanup", "web/exa", "web-exa", "web-tavily"], "disabled": ["image_gen/krea", "web/tavily"]}}
        self.assertEqual(self.states("plugins", y), {"disk-cleanup": "on", "web/exa": "on", "web/tavily": "off", "image_gen/krea": "off"})
        self.assertEqual(self.states("plugins", {"plugins": {"disabled": ["exa"]}}), {}, "nothing has that name, so nothing is off")
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["exa"]}}), {"exa": "none"})

    def test_the_kind_is_told_by_the_code(self):
        """hermes_cli/plugins_manifest.py, _detect_kind_from_source()."""
        self.plugin("llm")
        self.write("plugins/llm/__init__.py", "ctx.register_provider(ProviderProfile())\n")
        self.plugin("clock")
        self.write("plugins/clock/__init__.py", "class Clock(CronScheduler): ...\n")
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["clock"]}}), {"llm": "on", "clock": "off"})
        self.assertEqual(self.states("plugins", {"cron": {"provider": "clock"}}), {"llm": "on", "clock": "on"})

    def test_a_plugin_that_left_the_core_answers_to_its_old_name(self):
        self.plugin("feishu", "kind: platform\n")
        self.plugin("langfuse")
        y = {"plugins": {"enabled": ["platforms/feishu", "observability/langfuse"]}}
        self.assertEqual(self.states("plugins", y), {"feishu": "on", "langfuse": "on"})

    def test_a_tool_of_the_plugin_was_called(self):
        self.tables()
        self.plugin("reader", "provides_tools:\n  - read_posts\n  - find_posts\n")
        on, off = {"plugins": {"enabled": ["reader"]}}, {"plugins": {"enabled": []}}
        self.assertEqual(self.states("plugins", on), {"reader": "on"})
        self.call("read_posts", 40 * DAY)
        self.assertEqual(self.states("plugins", on), {"reader": "on"}, "forty days ago says nothing about today")
        self.call("find_posts", 2 * DAY)
        card = self.cards("plugins", on)["reader"]
        self.assertEqual((card["status"], card["why"]), ("ok", "2 d 0 h ago"))
        self.assertEqual(self.states("plugins", off), {"reader": "off"}, "it worked, and then it was switched off")

    def test_calls_that_only_fail_prove_nothing(self):
        self.tables()
        self.plugin("reader", "provides_tools: [read_posts]\n")
        for ago in range(1, 9):
            self.call("read_posts", ago * HOUR, '{"error": "token expired"}')
        self.assertEqual(self.states("plugins", {"plugins": {"enabled": ["reader"]}}), {"reader": "on"})

    def test_a_result_that_was_cut_away_proves_nothing(self):
        """agent/context_compressor_prune.py leaves one line of an old result: how the call ended is no longer there."""
        self.tables()
        self.call("web_search", content="[web_search] query='x' (1,234 chars result)")
        self.assertEqual(self.states("web", {})["Web search"], "on")

    def test_lists_of_a_wrong_shape(self):
        self.plugin("voice")
        for lists in ({"enabled": "voice"}, {"enabled": None}, [], "voice", None, {"enabled": [None, 7, {"a": 1}]}):
            self.assertEqual(self.states("plugins", {"plugins": lists}), {"voice": "off"}, lists)


class Connectors(MapCase):
    def test_a_server_is_on_unless_it_is_switched_off(self):
        """tools/mcp/models.py, mcp_server_enabled()."""
        y = {"mcp_servers": {"notes": {"command": "npx"}, "no": {"command": "x", "enabled": False}, "word": {"command": "x", "enabled": "false"},
                             "old": {"command": "x", "enabled": True, "disabled": True}, "site": {"url": "https://mcp.example.com/x"}}}
        self.assertEqual(self.states("mcp", y), {"notes": "on", "no": "off", "word": "off", "old": "off", "site": "on"})
        self.assertIn("disabled", self.cards("mcp", y)["old"]["why"])

    def test_what_a_server_lacks(self):
        gone = str(self.home / "private" / "server.exe")
        cards = self.cards("mcp", {"mcp_servers": {"empty": {"enabled": True}, "nothing": None, "moved": {"command": gone}, "here": {"command": sys.executable}}})
        self.assertEqual({n: c["status"] for n, c in cards.items()}, {"empty": "lack", "nothing": "lack", "moved": "lack", "here": "on"})
        self.assertIn("server.exe", cards["moved"]["why"])
        self.assertNotIn("private", str(cards), "somebody's folder is nobody's business on a page")

    def test_an_address_keeps_its_key_to_itself(self):
        cards = self.cards("mcp", {"mcp_servers": {"a": {"url": "https://user:pass@mcp.example.com/key-123/sse?token=abc"}, "b": {"url": "not an address"}}})
        self.assertIn("mcp.example.com", cards["a"]["ds"])
        self.assertNotRegex(str(cards), "pass|key-123|abc|user")

    def test_a_command_with_its_arguments_keeps_them_to_itself(self):
        for command in ("npx -y mcp-remote https://mcp.example.com/sse?token=SECRET", "npx --flag=C:/Users/demo/private?token=SECRET",
                        "/opt/private/run-server --api-key=abc/SECRET", "npx SECRET/private"):
            card = str(self.cards("mcp", {"mcp_servers": {"a": {"command": command}}}))
            self.assertNotRegex(card, "SECRET|private|abc", command)

    def test_a_flag_that_is_no_flag(self):
        """_parse_boolish(): what is neither yes nor no leaves the default."""
        y = {"mcp_servers": {"a": {"command": "x", "enabled": []}, "b": {"command": "x", "disabled": ["false"]}, "c": {"command": "x", "enabled": 0}}}
        self.assertEqual(self.states("mcp", y), {"a": "on", "b": "on", "c": "off"})

    def test_a_channel_may_go_without_servers(self):
        """tools/toolsets.py, _merge_mcp_servers(): no_mcp, an empty list, or a list of the servers a channel keeps."""
        servers = {"a": {"command": "x"}, "b": {"command": "x"}}
        for kept, without in (["no_mcp", "web"], "ab"), ([], "ab"), (["web", "mcp-a"], "b"), (["web", "b"], "a"), (["web"], ""), (["hermes-cli"], ""):
            cards = self.cards("mcp", {"mcp_servers": servers, "platform_toolsets": {"telegram": kept}})
            self.assertEqual("".join(n for n, c in cards.items() if "Telegram" in c["ds"]), without, kept)
            self.assertEqual({c["status"] for c in cards.values()}, {"on"})

    def test_a_server_that_answered(self):
        self.tables()
        y = {"mcp_servers": {"my-notes": {"command": "npx"}, "my": {"command": "npx"}}}
        self.call("mcp__my_notes__search")
        self.assertEqual(self.states("mcp", y), {"my-notes": "ok", "my": "on"})
        self.assertEqual(self.states("mcp", {**y, "agent": {"disabled_toolsets": ["my-notes"]}}), {"my-notes": "off", "my": "on"})

    def test_google_by_levels(self):
        y = {"mcp_servers": {"google-workspace": {"command": "uvx", "args": ["workspace-mcp", "--permissions", "gmail:readonly", "calendar:full", "drive:full", "tasks:full"]}}}
        cards = self.cards("mcp", y)
        self.assertEqual({n: c["status"] for n, c in cards.items()}, {"Gmail": "on", "Google Calendar": "on", "Google Drive": "on", "Google Tasks": "on"})
        self.assertIn("read", cards["Gmail"]["ds"].lower())
        self.assertNotIn("read", cards["Google Calendar"]["ds"].lower())

    def test_google_by_the_list_of_tools_and_without_any(self):
        def google(*args, **more):
            return self.states("mcp", {"mcp_servers": {"google_workspace": {"command": "uvx", "args": ["workspace-mcp", *args], **more}}})
        self.assertEqual(google("--tools", "gmail", "drive", "--transport", "stdio"), {"Gmail": "on", "Google Drive": "on"})
        self.assertEqual(google(), {"Google Workspace": "on"})
        self.assertEqual(google("--tools", "gmail", enabled=False), {"Gmail": "off"})

    def test_the_name_of_the_server_is_not_the_name_of_a_service(self):
        """`workspace` has `space` in it, and what is written in the settings is no pattern."""
        self.tables()
        self.call("mcp__google_workspace__search_gmail_messages")
        y = {"mcp_servers": {"google-workspace": {"command": "uvx", "args": ["workspace-mcp", "--tools", "gmail", "chat", "[", "*"]}}}
        self.assertEqual(self.states("mcp", y), {"Gmail": "ok", "Google Chat": "on", "[": "on", "*": "on"})

    def test_which_service_of_google_answered(self):
        self.tables()
        self.call("mcp__google_workspace__search_gmail_messages")
        y = {"mcp_servers": {"google-workspace": {"command": "uvx", "args": ["workspace-mcp", "--tools", "gmail", "sheets"]}}}
        self.assertEqual(self.states("mcp", y), {"Gmail": "ok", "Google Sheets": "on"})


class Channels(MapCase):
    def test_the_four_places_of_a_channel(self):
        """gateway/config_loader.py: gateway.platforms, platforms, gateway.<name>, <name>; the later one is stronger."""
        y = {"telegram": {"enabled": True}, "gateway": {"platforms": {"discord": {"enabled": True}}, "matrix": {"enabled": True}},
             "platforms": {"slack": {"reply_to_mode": "all"}, "line": {"enabled": True}, "sms": {"enabled": "false"}}}
        got = self.states("channels", y)
        self.assertEqual({k: got[k] for k in ("Telegram", "Discord", "Matrix", "Slack", "LINE", "SMS")},
                         {"Telegram": "on", "Discord": "on", "Matrix": "on", "Slack": "unknown", "LINE": "on", "SMS": "off"})

    def test_the_stronger_place_decides(self):
        for y, state in (({"telegram": {"enabled": False}, "platforms": {"telegram": {"enabled": True}}}, "off"),
                         ({"platforms": {"telegram": {"enabled": False}}, "gateway": {"platforms": {"telegram": {"enabled": True}}}}, "off"),
                         ({"platforms": {"telegram": {"enabled": False}}, "gateway": {"telegram": {"enabled": True}}}, "on"),
                         ({"telegram": {"allow_from": [1]}, "platforms": {"telegram": {"enabled": False}}}, "off")):
            self.assertEqual(self.states("channels", y)["Telegram"], state, y)
        card = self.cards("channels", {"platforms": {"telegram": {"enabled": True}}, "gateway": {"telegram": {"enabled": False}}})["Telegram"]
        self.assertEqual(card["why"], "gateway.telegram.enabled", "which of the four places to look at")

    def test_the_key_decides_and_is_named(self):
        self.write(".env", "SLACK_BOT_TOKEN=xoxb-secret\n")
        cards = self.cards("channels", {"platforms": {"slack": {}, "telegram": {"enabled": True}}})
        self.assertIn("SLACK_BOT_TOKEN", cards["Slack"]["why"])
        self.assertIn("TELEGRAM_BOT_TOKEN", cards["Telegram"]["why"], "it is on, and without the key it will not work")
        self.assertNotIn("secret", str(cards))

    def test_a_channel_somebody_writes_through(self):
        self.tables()
        self.heard("telegram")
        self.heard("line", 45 * DAY)
        got = self.states("channels", {"platforms": {"line": {"enabled": True}}})
        self.assertEqual((got["Telegram"], got["LINE"]), ("ok", "on"), "Telegram is switched on by its key alone")
        self.assertEqual(self.states("channels", {"telegram": {"enabled": False}})["Telegram"], "off")

    def test_a_message_nobody_sent_proves_nothing(self):
        self.tables()
        self.heard("telegram", role="assistant")
        self.heard("cli")
        self.assertEqual([n for n, s in self.states("channels", {}).items() if s == "ok"], [])

    def test_a_channel_that_left_the_core_needs_its_plugin(self):
        y = {"platforms": {"feishu": {"enabled": True}, "wecom_callback": {"enabled": True}}}
        cards = self.cards("channels", y)
        self.assertEqual((cards["Feishu"]["status"], cards["WeCom callback"]["status"]), ("none", "none"))
        self.assertIn("wecom", cards["WeCom callback"]["why"])
        self.plugin("feishu", "kind: platform\n")
        self.assertEqual(self.states("channels", y)["Feishu"], "off", "the plugin is there and not switched on")
        self.assertEqual(self.states("channels", {**y, "plugins": {"enabled": ["feishu"]}})["Feishu"], "on")

    def test_a_channel_of_a_plugin_of_ones_own(self):
        y = {"platforms": {"pager": {"enabled": True}}}
        self.assertEqual(self.states("channels", y)["pager"], "none")
        self.plugin("pager", "kind: platform\n")
        self.assertEqual(self.states("channels", {**y, "plugins": {"enabled": ["pager"]}})["pager"], "on")

    def test_a_channel_switched_off_as_a_plugin(self):
        for entry in ("platforms/telegram", "telegram-platform"):
            card = self.cards("channels", {"telegram": {"enabled": True}, "plugins": {"disabled": [entry]}})["Telegram"]
            self.assertEqual(card["status"], "off")
            self.assertIn("plugins.disabled", card["why"])
        cards = self.cards("channels", {"plugins": {"disabled": ["discord-platform"]}})
        self.assertEqual(cards.pop("Discord")["status"], "off", "no key will switch it on")
        self.assertNotIn("Discord", str(cards))

    def test_the_rest_is_one_card(self):
        rest = [c for c in g.build_channels(self.cfg, {"telegram": {"enabled": True}}, "en") if c["nm"] != "Telegram"]
        self.assertEqual([c["status"] for c in rest], ["unknown"])
        self.assertIn("Discord", rest[0]["ds"])
        self.assertNotIn("Telegram", rest[0]["ds"])


class Engine(MapCase):
    def engine(self, y: dict) -> dict:
        return {c["id"]: c for c in g.build_engine(self.cfg, y, "en")}

    def test_no_model_is_chosen(self):
        for y in ({}, {"model": ""}, {"model": {"provider": "openai"}}, {"model": None}):
            card = self.engine(y)["primary"]
            self.assertEqual((card["status"], card["why"]), ("lack", "the name of the model"), y)

    def test_a_provider_hermes_chooses_itself_is_not_a_name(self):
        self.assertEqual(self.engine({"model": {"provider": "auto", "default": "claude-x"}})["primary"]["nm"], "claude-x")

    def test_a_model_that_answered(self):
        self.tables()
        y = {"model": {"provider": "openai-codex", "default": "gpt-x"}, "fallback_providers": [{"provider": "gemini", "model": "gemini-y"}, {"provider": "openrouter", "model": "z/other"}]}
        self.answer("openai-codex", "gpt-x")
        self.answer("gemini", "gemini-y", ago=50 * DAY)
        got = {k: c["status"] for k, c in self.engine(y).items()}
        self.assertEqual((got["primary"], got["reserve1"], got["reserve2"]), ("ok", "on", "on"))

    def test_speech_recognition(self):
        self.assertEqual(self.engine({"stt": {"enabled": False, "provider": "groq"}})["stt"]["status"], "off")
        self.assertEqual(self.engine({})["stt"]["status"], "on", "the core has it on by default")
        card = self.engine({"stt": {"provider": "groq"}})["stt"]
        self.assertEqual(card["status"], "on")
        self.assertIn("GROQ_API_KEY", card["why"])

    def test_the_voice(self):
        self.assertEqual((self.engine({})["tts"]["status"], self.engine({})["tts"]["nm"]), ("on", "Edge TTS"))
        self.assertEqual(self.engine({"agent": {"disabled_toolsets": ["tts"]}})["tts"]["status"], "off")
        self.assertIn("ELEVENLABS_API_KEY", self.engine({"tts": {"provider": "elevenlabs"}})["tts"]["why"])
        self.tables()
        self.call("text_to_speech")
        self.assertEqual(self.engine({})["tts"]["status"], "ok")

    def test_the_notes(self):
        self.assertEqual(self.engine({})["memory"]["status"], "on")
        self.assertEqual(self.engine({"memory": {"memory_enabled": False, "user_profile_enabled": "no"}})["memory"]["status"], "off")
        half = self.engine({"memory": {"user_profile_enabled": False}})["memory"]
        self.assertEqual((half["status"], half["sv"]), ("on", "MEMORY.md"))

    def test_what_is_not_the_name_of_a_memory_is_not_shown(self):
        """An address pasted where the name belongs may have a key in it."""
        for value in ({"url": "https://mem.example/?key=sk-made-up"}, "https://mem.example/?key=sk-made-up"):
            self.assertNotIn("sk-made-up", json.dumps(self.engine({"memory": {"provider": value}}), ensure_ascii=False, default=str))

    def test_a_memory_that_is_not_there(self):
        y = {"memory": {"provider": "holographic", "memory_enabled": False, "user_profile_enabled": False}}
        got = self.engine(y)
        self.assertEqual((got["memory"]["status"], got["provider"]["status"]), ("off", "none"))
        self.write("plugins/holographic/readme.txt")
        self.assertEqual(self.engine(y)["provider"]["status"], "none", "a folder is not a provider")
        self.provider("holographic")
        self.assertEqual(self.engine(y)["provider"]["status"], "on")

    def test_a_mention_is_not_a_provider(self):
        self.write("plugins/demo/example.py", "# MemoryProvider\n")
        self.assertEqual(self.engine({"memory": {"provider": "demo"}})["provider"]["status"], "none", "Hermes loads __init__.py")

    def test_the_eyes(self):
        """auxiliary.vision.provider is "auto" by default."""
        self.assertEqual(self.engine({})["vision"]["status"], "on")
        self.assertEqual(self.engine({"agent": {"disabled_toolsets": ["safe"]}})["vision"]["status"], "off")
        self.tables()
        self.call("vision_analyze")
        self.assertEqual(self.engine({})["vision"]["status"], "ok")

    def test_a_parked_memory(self):
        self.provider("holographic")
        y = {"memory": {"provider": "holographic"}, "plugins": {"disabled": ["holographic"]}}
        self.assertEqual(self.engine(y)["provider"]["status"], "off")
        self.assertEqual(self.states("plugins", y), {"holographic": "off"})

    def test_no_provider_comes_with_hermes(self):
        """plugins/memory of the core has none; an older Hermes had them inside. A use with no plugin there means one of two:
        it was removed since, or this Hermes is an older one."""
        y = {"memory": {"provider": "honcho"}}
        self.assertEqual(self.engine(y)["provider"]["status"], "none")
        self.tables()
        self.call("honcho_search")
        card = self.engine(y)["provider"]
        self.assertEqual((card["status"], card["why"]), ("unknown", "the version of Hermes"))
        self.assertIn("1 h ago", card["ds"])
        self.heard("feishu")
        self.assertEqual(self.states("channels", {"platforms": {"feishu": {"enabled": True}}})["Feishu"], "unknown")

    def test_the_tools_of_the_memory_are_off(self):
        self.provider("holographic")
        y = {"memory": {"provider": "holographic"}, "agent": {"disabled_toolsets": "['memory']"}}
        self.assertEqual(self.engine(y)["provider"]["status"], "off", "without the set `memory` Hermes holds back the tools of the provider")

    def test_the_memory_is_used(self):
        self.tables()
        self.provider("holographic")
        self.call("fact_store")
        got = self.engine({"memory": {"provider": "holographic"}})
        self.assertEqual((got["memory"]["status"], got["provider"]["status"]), ("on", "ok"))


class Web(MapCase):
    def test_on_by_default(self):
        self.assertEqual(self.states("web", {}), {"Web search": "on", "Browser": "on"})

    def test_taken_away_from_the_agent(self):
        y = {"agent": {"disabled_toolsets": ["web", "browser"]}, "web": {"backend": "exa"}, "browser": {"cloud_provider": "browserbase"}}
        cards = self.cards("web", y)
        self.assertEqual({n: c["status"] for n, c in cards.items()}, {"Web search": "off", "Browserbase": "off"})
        self.assertIn("agent.disabled_toolsets", cards["Web search"]["why"])
        for bundle in ("safe", "debugging"):
            y = {"agent": {"disabled_toolsets": [bundle]}}
            self.assertEqual(self.states("web", y), {"Web search": "off", "Browser": "on"}, "the search is a part of " + bundle)

    def test_a_bundle_keeps_what_is_in_it(self):
        cards = self.cards("web", {"platform_toolsets": {"webhook": ["hermes-webhook"], "telegram": ["hermes-telegram"]}})
        self.assertIn("Webhook", cards["Browser"]["ds"])
        self.assertNotIn("Webhook", cards["Web search"]["ds"])
        self.assertNotIn("Telegram", str(cards))

    def test_hermes_tools_takes_it_away_in_one_channel(self):
        """`hermes tools` saves platform_toolsets.<channel>: the sets that stay."""
        y = {"telegram": {"enabled": True}, "platform_toolsets": {"telegram": ["terminal", "browser"], "cli": ["hermes-cli"]}}
        cards = self.cards("web", y)
        self.assertEqual((cards["Web search"]["status"], cards["Browser"]["status"]), ("on", "on"))
        self.assertIn("Telegram", cards["Web search"]["ds"])
        self.assertNotIn("Telegram", cards["Browser"]["ds"])
        y["platform_toolsets"]["cli"] = ["terminal"]
        card = self.cards("web", y)["Web search"]
        self.assertEqual(card["status"], "on", "the scheduled jobs and a channel nobody named have their own list")
        self.assertIn("CLI, Telegram", card["ds"])

    def test_without_the_free_services_a_key_decides(self):
        card = self.cards("web", {"web": {"keyless_fallback": False}})["Web search"]
        self.assertEqual(card["status"], "unknown")
        self.assertIn("EXA_API_KEY", card["why"])
        self.assertIn("TAVILY_API_KEY", self.cards("web", {"web": {"search_backend": "tavily"}})["Web search"]["why"])

    def test_one_service_reads_the_pages(self):
        self.assertIn("exa", self.cards("web", {"web": {"extract_backend": "exa"}})["Web search"]["sv"])

    def test_the_calls(self):
        self.tables()
        self.call("web_search")
        self.call("browser_exec")
        self.assertEqual(self.states("web", {}), {"Web search": "ok", "Browser": "ok"})


class Skills(MapCase):
    SKILL = "---\nname: {}\ndescription: Does things.\n---\nx\n"

    def setUp(self):
        super().setUp()
        for path in ("mine", "dev/github-pr", "research/arxiv", "research/my-own"):
            self.write(f"skills/{path}/SKILL.md", self.SKILL.format(path.rpartition("/")[2]))
        self.write("skills/leftover/notes.txt")
        self.write("skills/.bundled_manifest", "github-pr:aa\narxiv:bb\n")

    def skills(self, y: dict) -> tuple[dict, dict]:
        own, stock = g.build_skills(self.cfg, y, "en")
        return {c["nm"]: c["status"] for c in own}, {c["status"]: c for c in stock}

    def test_a_skill_is_on_until_it_is_switched_off(self):
        self.assertEqual(self.skills({})[0], {"mine": "on", "my-own": "on"})
        for off in (["mine", "github-pr"], "['mine', 'github-pr']"):
            own, stock = self.skills({"skills": {"disabled": off}})
            self.assertEqual(own, {"mine": "off", "my-own": "on"})
            self.assertIn("github-pr", stock["off"]["ds"])
            self.assertNotIn("github-pr", stock["on"]["ds"])

    def test_a_skill_that_was_opened(self):
        self.write("skills/.usage.json", json.dumps({"mine": {"last_used_at": self.iso(DAY)}, "my-own": {"last_used_at": self.iso(90 * DAY)}}))
        self.assertEqual(self.skills({})[0], {"mine": "ok", "my-own": "on"})

    def iso(self, ago: float) -> str:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat()

    def test_a_skill_of_the_owners_list_without_its_file(self):
        self.write(".gitignore", "*\n!/skills/mine/\n!/skills/leftover/\n!/skills/gone/\n")
        cards = {c["nm"]: c for c in g.build_skills(self.cfg, {}, "en")[0]}
        self.assertEqual({n: c["status"] for n, c in cards.items()}, {"mine": "on", "leftover": "lack"})
        self.assertEqual(cards["leftover"]["why"], "SKILL.md")

    def test_the_manual_of_hermes_cannot_be_switched_off(self):
        self.write("skills/hermes-agent/SKILL.md", self.SKILL.format("hermes-agent"))
        self.assertEqual(self.skills({"skills": {"disabled": ["hermes-agent"]}})[0]["hermes-agent"], "on")

    def test_folders_beside_the_own_one(self):
        """agent/skill_utils.py, get_skill_search_roots(): skills.create_dir and skills.external_dirs."""
        self.write("shared/report/SKILL.md", self.SKILL.format("report"))
        self.write("made/fresh/SKILL.md", self.SKILL.format("fresh"))
        self.write("shared/mine/SKILL.md", self.SKILL.format("mine"))
        y = {"skills": {"external_dirs": ["shared", str(self.home / "shared"), "nowhere"], "create_dir": "made", "disabled": ["report"]}}
        cards = g.build_skills(self.cfg, y, "en")[0]
        self.assertEqual(sorted((c["nm"], c["status"]) for c in cards), [("fresh", "on"), ("mine", "on"), ("my-own", "on"), ("report", "off")])
        self.assertNotIn(str(self.home), str(cards))
        self.write("elsewhere/SKILL.md", self.SKILL.format("elsewhere"))
        cards = g.build_skills(self.cfg, {"skills": {"external_dirs": ["", None], "create_dir": ""}}, "en")[0]
        self.assertEqual([c["nm"] for c in cards], ["mine", "my-own"], "an empty line is not the whole home")

    def test_off_in_one_channel(self):
        cards = {c["nm"]: c for c in g.build_skills(self.cfg, {"skills": {"platform_disabled": {"telegram": ["mine"]}}}, "en")[0]}
        self.assertEqual(cards["mine"]["status"], "on")
        self.assertIn("Telegram", cards["mine"]["ds"])


class Page(MapCase):
    def built(self, y) -> str:
        with mock.patch.object(g, "load_yaml_config", return_value=y):
            html = g.build_page(self.cfg, "en", HOST)
        self.assertEqual(html.count("<div"), html.count("</div>"))
        return html

    def shown(self, html: str) -> list:
        return re.findall(r'class="ccard" data-status="(\w+)"', html)

    def test_a_new_hermes(self):
        html = self.built({})
        self.assertIn("lack", self.shown(html), "no model is chosen yet")
        self.assertNotIn("ok", self.shown(html), "nothing has been used")

    def test_the_counters_are_the_cards(self):
        self.tables()
        self.heard("telegram")
        self.plugin("voice")
        html = self.built({"plugins": {"enabled": ["ghost"]}, "platforms": {"slack": {}}, "model": {"default": "m"}})
        shown = self.shown(html)
        self.assertLessEqual(set(shown), STATES)
        counted = {k: int(n) for k, n in re.findall(r'data-count="(\w+)">(\d+)<', html)}
        self.assertEqual(counted, {"ok": shown.count("ok"), "on": shown.count("on"), "off": shown.count("off"),
                                   "lack": shown.count("lack") + shown.count("none"), "unknown": shown.count("unknown")})
        self.assertEqual(set(re.findall(r'data-f="(\w+)"', html)), {"all"} | set(shown), "a filter that finds nothing is no filter")

    def test_the_cards_of_the_owner_keep_their_words(self):
        """dashboard.json of an older version says ok, part, avail, no."""
        self.use({"connectors": {"extra_cards": [{"section": "candidates", "nm": s, "status": s} for s in ("ok", "part", "avail", "no", "nonsense")]}})
        html = self.built({})
        self.assertEqual(re.findall(r'data-status="(\w+)"><div class="top"><div><div class="nm">(ok|part|avail|no|nonsense)<', html),
                         [("on", "ok"), ("part", "part"), ("off", "avail"), ("none", "no"), ("off", "nonsense")])

    def test_settings_nobody_could_read(self):
        """A broken file says nothing about what is on: only what was used is known."""
        self.tables()
        self.heard("telegram")
        self.plugin("voice")
        self.yaml("plugins: [unclosed\n  broken: {\n")
        with contextlib.redirect_stderr(io.StringIO()) as log:
            html = g.build_page(self.cfg, "en", HOST)
        self.assertEqual(self.shown(html), ["ok"])
        self.assertIn("config.yaml could not be read", html)
        self.assertNotIn("unclosed", log.getvalue(), "the line may hold a key, and the log is not private")

    def test_settings_that_are_closed_to_this_user(self):
        self.tables()
        self.yaml("plugins: {}\n")
        self.plugin("voice")
        real = Path.read_text

        def closed(path, *a, **k):
            if path.name == "config.yaml":
                raise PermissionError(13, "denied")
            return real(path, *a, **k)
        with mock.patch.object(Path, "read_text", closed), contextlib.redirect_stderr(io.StringIO()):
            html = g.build_page(self.cfg, "en", HOST)
        self.assertEqual(self.shown(html), [])
        self.assertIn("config.yaml could not be read", html)

    def test_the_calls_are_counted_once_for_all_languages(self):
        self.tables()
        self.heard("telegram")
        with mock.patch.object(g, "rows", wraps=g.rows) as asked:
            for lang in ("en", "ru", "zh"):
                i18n.set_lang(lang)
                with mock.patch.object(g, "load_yaml_config", return_value={}):
                    g.build_page(self.cfg, lang, HOST)
        self.assertEqual(asked.call_count, 3, "tools, channels and models, each asked once")

    def test_an_address_where_a_name_belongs(self):
        """A person pastes the address of a service where Hermes wants its name; behind the host may stand a key."""
        bad = "https://api.example.com/v1/SECRET/run?key=SECRET"
        y = {"web": {"search_backend": bad, "extract_backend": bad}, "browser": {"engine": bad}, "stt": {"provider": bad}, "tts": {"provider": bad, "edge": {"voice": bad}},
             "model": {"provider": bad, "default": bad}, "fallback_providers": [{"provider": bad, "model": bad}], "auxiliary": {"vision": {"provider": bad, "model": bad}}}
        self.assertNotIn("SECRET", self.built(y))
        self.assertNotIn("SECRET", self.built({"browser": {"cloud_provider": bad}, "tts": {"edge": {"voice": bad}}, "stt": {"provider": "groq", "groq": {"model": bad}}}))

    def test_any_shape_of_a_section(self):
        for bad in (None, [], "x", 7, [None], {"x": None}, {"x": []}, {None: 1}, {True: {"enabled": True}}):
            y = {k: bad for k in ("mcp_servers", "platforms", "gateway", "telegram", "plugins", "model", "stt", "tts", "auxiliary",
                                  "memory", "web", "browser", "agent", "skills", "platform_toolsets", "fallback_providers")}
            with self.subTest(bad=bad):
                self.assertLessEqual(set(self.shown(self.built(y))), STATES)

    def test_no_file_with_keys_is_opened(self):
        self.write(".env", "TELEGRAM_BOT_TOKEN=1:secret\n")
        self.write("auth.json", "{}")
        opened, real = [], io.open

        def watch(file, *a, **k):
            opened.append(Path(str(file)).name)
            return real(file, *a, **k)
        with mock.patch("io.open", watch), mock.patch("builtins.open", watch):
            html = self.built({"platforms": {"telegram": {}}})
        self.assertNotIn("secret", html)
        self.assertFalse({".env", "auth.json"} & set(opened))


if __name__ == "__main__":
    unittest.main()
