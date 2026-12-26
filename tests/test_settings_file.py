"""The Config view inside Hermes (gen_settings_file.py): what the owner has set in config.yaml, and nothing that opens a door.

What a person who opens the tab needs: to see in words what is set on this agent, by subject; to be told what is not there and
why; and to be able to show the page to somebody else without giving away a key, an address with a key in it, who writes to
the agent, or what the owner wrote about themselves in a prompt. The build may start nothing and import nothing for it.
"""
from __future__ import annotations

import contextlib
import html as markup
import io
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hermes_dashboard import build, embedded, gen_connectors, gen_settings_file  # noqa: E402
from hermes_dashboard.i18n import set_lang  # noqa: E402
from test_plugin_mode import Case  # noqa: E402


# Put together from pieces: the repository has a test of its own against ids and folders that look like those of a real installation
CHAT, PERSON, OTHER, HOME_OF = int("-100" + "12345" * 2), 987654 * 1000 + 321, 123456 * 1000 + 789, "/home/" + "petrova/"

# Made up, in the shapes the real ones have. Each may stand only in the file.
SECRETS = {
    "an API key under its name": {"custom_providers": [{"name": "mine", "api_key": "abc123shortkey"}]},
    "a key under a name nobody has thought of": {"terminal": {"greeting": "sk-proj-A1b2C3d4E5f6G7h8I9j0"}},
    "a long random word": {"browser": {"profile": "9f86d081884c7d659a2feaa0c55ad015"}},
    "a random word in the middle of an ordinary one": {"browser": {"engine": "chrome:Zx81kQp7Lm2Vt9"}},
    "a numeric password": {"terminal": {"sudo_password": 73915482}},
    "a password inside an address": {"browser": {"cdp_url": "wss://anna:hunter2pass@cdp.example.com:9222/devtools"}},
    "a key in the path of an address": {"web": {"extract_backend": "https://api.example.com/v1/tenantzebra/run"}},
    "a key in the query of an address": {"model": {"base_url": "https://llm.example.com/v1?k=querysecret"}},
    "a key as the name of a host": {"model": {"base_url": "https://eo9k2m4x7q1z8w3v.m.example.net/v1"}},
    "an address without its scheme": {"network": {"proxy": "anna:hunter2pass@proxy.example.com"}},
    "the environment of a server": {"mcp_servers": {"notes": {"env": {"NOTES_HANDLE": "plainword"}}}},
    "the arguments of a server": {"mcp_servers": {"notes": {"command": "npx", "args": ["--access", "plainword"]}}},
    "the headers of a server": {"mcp_servers": {"notes": {"headers": {"X-Any": "plainword"}}}},
    "a plugin keeps it in a word of its own": {"plugins": {"entries": {"radio": {"config": {"station": "plainword"}}}}},
    "a section this page does not know": {"my_own_section": {"note": "plainword"}},
    "the id of a chat": {"cron": {"deliver_to": CHAT}},
    "the id of a chat inside a word": {"cron": {"deliver": f"telegram:{PERSON}:2340"}},
    "the id of a person as the name of a setting": {"telegram": {"channel_prompts": {str(PERSON): "be brief"}}},
    "the ids of people in a list": {"telegram": {"allowed_chats": [PERSON, OTHER]}},
    "the short id of a topic": {"slack": {"home_channel_id": 23405}},
    "a phone number": {"stt": {"language": "+66 81 234 5678"}},
    "a mail address": {"display": {"skin": "anna.petrova@example.com"}},
    "the name of the owner": {"agent": {"owner_name": "Petrova"}},
    "what the owner wrote in a prompt": {"agent": {"system_prompt": "Anna Petrova has two children"}},
    "a text over several lines": {"display": {"tagline": "first line\nsecond line of Petrova"}},
    "a name in another alphabet": {"agent": {"personality": "Мама Аня"}},
    "a name in another alphabet as a setting": {"display": {"platforms": {"Мама Аня": {"tool_progress": "all"}}}},
    "a personality": {"personalities": {"nurse": "You look after Petrova"}},
    "the folder of a person": {"terminal": {"cwd": HOME_OF + "work/journal"}},
    "the folder of a person on Windows": {"terminal": {"cwd": "C:\\Users\\petrova\\work\\journal"}},
    "the home folder itself": {"terminal": {"cwd": HOME_OF.rstrip("/")}},
    "the home folder itself on Windows": {"terminal": {"cwd": "C:\\Users\\petrova"}},
    "a file as an address": {"database": {"url": "sqlite:///" + HOME_OF + "state.db"}},
    "an address of a long scheme": {"database": {"url": "postgresql+psycopg2://db.example.com/tenantzebra"}},
    "a short password in a section of secrets": {"secrets": {"smtp": "hunter2pass"}, "auth": {"basic": "anna:hunter2pass", "telegram_code": 48213}},
    "a key of letters and slashes": {"browser": {"engine": "wJalrXUtnFEMI/KMDENG/bPxRfiCYzEXAMPLEkEY"}},
    "a prompt of one word": {"agent": {"system_prompt": "Petrova"}},
    "a short id in a list of nobody knows what": {"telegram": {"allowed": [54321], "reply_to": 23405}},
    "a short id of a recipient": {"cron": {"deliver_to": 54321}},
    "a person as the name of a map": {"telegram": {"extra": {"petrova_a": {"role": "admin"}}}},
    "a person as the name of a server": {"mcp_servers": {"Anna Petrova": {"enabled": True}}},
    "a password as a number in quotes": {"terminal": {"sudo_password": "73915482"}},
    "a command the owner allowed": {"command_allowlist": ["curl https://x.example.com/plainword"]},
}
NEEDLES = ("abc123shortkey", "A1b2C3d4", "9f86d081", "Zx81kQp7", "73915482", "hunter2pass", "tenantzebra", "querysecret", "eo9k2m4x", "plainword", str(-CHAT), str(PERSON),
           str(OTHER), "23405", "234 5678", "petrova", "Petrova", "children", "second line", "Мама", "be brief", "48213", "54321", "wJalrXU", "MDENG")


class TheRows(unittest.TestCase):
    def setUp(self):
        set_lang("en")

    def shown(self, data: dict) -> dict:
        """{setting: value} as the reader sees them."""
        return {path: value for _group, path, value, _hidden in gen_settings_file.rows(data)}

    def test_an_ordinary_setting_is_shown_as_it_is(self):
        got = self.shown({
            "model": {"provider": "openai-codex", "default": "gpt-5.5", "context_length": 272000, "base_url": "https://openrouter.ai/api/v1"},
            "fallback_providers": [{"provider": "anthropic", "model": "claude-haiku-4-5-20251001"}, {"provider": "openrouter", "model": "deepseek/deepseek-v4:free"}],
            "timezone": "Asia/Bangkok", "compression": {"enabled": True, "threshold": 0.5}, "tool_output": {"max_bytes": 52428800},
            "agent": {"max_tokens": 4096}, "display": {"language": "ru", "show_cost": False, "quiet_hours": "23:00-07:30"},
            "curator": {"schedule": "0 3 * * 1-5"}, "toolsets": ["hermes-cli", "web"], "webapp": {"host": "127.0.0.1:9119"}, "memory": {"provider": "holographic"},
            "plugins": {"enabled": ["disk-cleanup", "hermes-agent-dashboard"]}, "telegram": {"require_mention": True}, "platforms": {"telegram": {"mode": "polling", "extra": {"poll_interval": 300}}},
            "voice": {"record_key": "ctrl+b"}, "tts": {"elevenlabs": {"model_id": "eleven_multilingual_v2"}, "threads": {"max_threads": 4}},
            "custom_providers": [{"name": "local-llm", "key_env": "MY_PROVIDER_KEY"}], "delegation": {"max_tokens": "4096"},
            "mcp_servers": {"linear": {"auth": "oauth"}}, "session_reset": {"mode": "both"}, "smart_model_routing": {"cheap_model": "gpt-5.5-mini"}})
        for path, value in {
            "model.provider": "openai-codex", "model.default": "gpt-5.5", "model.context_length": "272000", "model.base_url": "https://openrouter.ai/…",
            "fallback_providers.1.model": "claude-haiku-4-5-20251001", "fallback_providers.2.model": "deepseek/deepseek-v4:free",
            "timezone": "Asia/Bangkok", "compression.enabled": "yes", "compression.threshold": "0.5", "tool_output.max_bytes": "52428800", "agent.max_tokens": "4096",
            "display.language": "ru", "display.show_cost": "no", "display.quiet_hours": "23:00-07:30", "curator.schedule": "0 3 * * 1-5", "toolsets": "hermes-cli, web",
            "webapp.host": "127.0.0.1:9119", "memory.provider": "holographic", "plugins.enabled": "disk-cleanup, hermes-agent-dashboard",
            "telegram.require_mention": "yes", "platforms.telegram.mode": "polling", "platforms.telegram.extra.poll_interval": "300",
            "voice.record_key": "ctrl+b", "tts.elevenlabs.model_id": "eleven_multilingual_v2", "custom_providers.1.name": "local-llm",
            "custom_providers.1.key_env": "MY_PROVIDER_KEY", "delegation.max_tokens": "4096", "mcp_servers.linear.auth": "oauth",
            "session_reset.mode": "both", "smart_model_routing.cheap_model": "gpt-5.5-mini",
        }.items():
            self.assertEqual(got.get(path), value, path)

    def test_what_opens_a_door_or_names_a_person_is_not_shown(self):
        for what, data in SECRETS.items():
            with self.subTest(what):
                found = gen_settings_file.rows(data)
                self.assertTrue(found, "that the setting is there is said")
                for needle in NEEDLES:
                    self.assertNotIn(needle, repr(found))

    def test_the_name_of_a_variable_is_not_its_value(self):
        got = self.shown({"custom_providers": [{"api_key": "${MY_PROVIDER_KEY}"}], "model": {"api_key": "${KEY:-abc123shortkey}"}})
        self.assertEqual(got["custom_providers.1.api_key"], "${MY_PROVIDER_KEY}")
        self.assertNotIn("abc123", got["model.api_key"])

    def test_how_much_there_is_can_be_said_without_saying_what(self):
        got = self.shown({"telegram": {"allowed_chats": [PERSON, OTHER]}, "agent": {"system_prompt": "Be brief, please"}, "hooks": {}, "display": {"skin": ""}})
        self.assertEqual(got["telegram.allowed_chats"], "2 entries")
        self.assertEqual(got["agent.system_prompt"], "text, 16 characters")
        self.assertEqual((got["hooks"], got["display.skin"]), ("empty", "empty"))

    def test_a_file_that_makes_no_sense_ends(self):
        """YAML can refer to itself, name a setting with a number and hold thousands of lines."""
        loop = {"enabled": True}
        loop["again"] = loop
        found = gen_settings_file.rows({"display": loop, 7: {None: 1}, "x": None, "model": "gpt-5.5", "skills": {f"s{n}": True for n in range(5000)}})
        self.assertLessEqual(len(found), gen_settings_file.MOST + 1)
        self.assertEqual({p: v for _g, p, v, _h in found}["model"], "gpt-5.5")
        self.assertEqual(gen_settings_file.rows(["not", "a", "mapping"]), [])


class TheView(Case):
    def view(self, text: str | None, lang: str = "") -> str:
        """The view as the build makes it. JSON is YAML too, so any reader of the one will do for the test."""
        if text is not None:
            (self.home / "config.yaml").write_text(text, encoding="utf-8")
        with mock.patch.object(gen_settings_file, "read_yaml", json.loads):
            html = self.build()[f"index.{lang}.html" if lang else "index.html"]
        return re.search(r'<section class="view" id="v-cfg">.*?</section>', html, re.S).group(0)

    def test_it_is_there_in_every_language(self):
        words = {"": "Model and reserves", "ru": "Модель и резервы", "zh": "模型与备用"}
        for lang, title in words.items():
            view = self.view(json.dumps({"model": {"default": "gpt-5.5"}}), lang)
            self.assertIn(title, view)
            self.assertIn("gpt-5.5", view)

    def test_a_secret_is_on_no_page_and_not_in_the_log(self):
        """All of it in one file, as if the owner had made every mistake at once. The capability map is made from the same file."""
        def add(into, more):
            for key, value in more.items():
                if isinstance(value, dict) and isinstance(into.get(key), dict):
                    add(into[key], value)
                elif isinstance(value, list) and isinstance(into.get(key), list):
                    into[key] += value
                else:
                    into.setdefault(key, value)
        everything: dict = {"mcp_servers": {"feed": {"url": "https://mcp.example.com/sse?k=querysecret", "enabled": True},
                                            "files": {"command": HOME_OF + "bin/serve-files", "enabled": True}}}
        for one in SECRETS.values():
            add(everything, json.loads(json.dumps(one)))
        everything["mcp_servers"].pop("Anna Petrova")       # the capability map calls every server by its name
        (self.home / "config.yaml").write_text(json.dumps(everything), encoding="utf-8")
        log = io.StringIO()
        with mock.patch.object(gen_settings_file, "read_yaml", json.loads), mock.patch.object(gen_connectors, "read_yaml", json.loads), contextlib.redirect_stderr(log):
            pages = self.build()
        self.assertIn("mcp.example.com", pages["connectors.html"], "which server it is, is still said")
        self.assertIn("serve-files", pages["connectors.html"])
        for name, html in {**pages, "the log": log.getvalue()}.items():
            for needle in NEEDLES:
                self.assertNotIn(needle, markup.unescape(html), name)

    def test_nothing_is_set(self):
        for text in (None, "{}", "null"):
            view = self.view(text)
            self.assertIn("runs on the defaults of Hermes", view)
            self.assertNotIn("<table", view)

    def test_a_file_that_cannot_be_read_is_not_an_empty_one(self):
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            view = self.view('{"model": {"api_key": "abc123shortkey", ')
        self.assertIn("could not be read", view)
        self.assertNotIn("runs on the defaults of Hermes", view)
        self.assertNotIn("abc123shortkey", view + log.getvalue())

    def test_a_python_without_the_library_says_so(self):
        (self.home / "config.yaml").write_text("model: x\n", encoding="utf-8")
        with mock.patch.object(gen_settings_file, "read_yaml", side_effect=ImportError):
            html = self.build()["index.html"]
        self.assertIn("could not be read", re.search(r'id="v-cfg".*?</section>', html, re.S).group(0))

    def test_nothing_is_started_and_nothing_of_the_core_is_imported(self):
        (self.home / "config.yaml").write_text('{"model": {"default": "x"}}', encoding="utf-8")
        before = set(sys.modules)
        cfg = embedded.load(self.data)
        with mock.patch("subprocess.run", side_effect=AssertionError("started")), mock.patch("subprocess.Popen", side_effect=AssertionError("started")), \
                mock.patch.object(gen_settings_file, "read_yaml", json.loads):
            self.assertIn("model", gen_settings_file.view(cfg))
        self.assertFalse({m for m in set(sys.modules) - before if m.split(".")[0] in ("hermes_cli", "agent", "gateway")})

    def test_a_crash_leaves_a_tab_that_says_so(self):
        """The plugin draws the tab from the list of views: one without a page under it is a dead end."""
        with mock.patch.object(gen_settings_file, "rows", side_effect=RuntimeError("abc123shortkey")), contextlib.redirect_stderr(io.StringIO()) as log:
            view = self.view('{"model": 1}')
        self.assertIn("could not be read", view)
        self.assertNotIn("abc123shortkey", view + log.getvalue())

    def test_a_separate_installation_has_the_view_it_had(self):
        with mock.patch.object(gen_settings_file, "view", side_effect=AssertionError("not here")):
            self.assertIn('id="v-cfg"', build.config_map_html(build.Config({"paths": {"venv_python": ""}}), "en"))


if __name__ == "__main__":
    unittest.main()
