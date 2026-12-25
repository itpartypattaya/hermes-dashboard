"""«What every request carries»: which part of the stored prompt is whose, how large it is, and when nothing can be said.

build() puts a prompt together the way Hermes does: agent/system_prompt.py build_system_prompt_parts() at v1.1.1, and
with old=True the order of v2026.7.1 (skills and the profile line among the instructions, before the project files).
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_prompt as gp  # noqa: E402

DEFAULT = "You are Hermes Agent, built by Nous Research. Be direct: match the length of your reply to the weight of the ask."
HELP = ("For help with Hermes Agent itself — configuring, setting up, using, extending, or troubleshooting it — or to understand "
        "your own features, tools, or capabilities, the documentation is the authoritative reference.")
OLD_HELP = ("You run on Hermes Agent (by Nous Research). When the user needs help with Hermes itself — configuring, setting up, "
            "using, extending, or troubleshooting it — the documentation is your authoritative reference.")
GUIDE = "# Finishing the job\nWhen the user asks you to build something, the deliverable is a working artifact."
HINT = "You are on a text messaging platform. Keep the replies short."
FILES = "# Project Context\n\nThe following project context files have been loaded and should be followed:\n\n"
PROFILE = "Active Hermes profile: default. Other profiles (if any) live under /srv/demo/.hermes/profiles/<name>/."
PLUGIN = "# Garden Memory\nUse garden_search to find facts about the plants."


def skills(rows, old=False):
    return ("## Skills" + (" (mandatory)" if old else "") + "\nBefore replying, scan the skills below. If a skill matches, you MUST "
            "load it with skill_view(name).\n\n<available_skills>\n" + "\n".join(rows) + "\n</available_skills>\n\n"
            "Only proceed without loading a skill if genuinely none are relevant to the task.")


def block(kind, content, limit=2200):
    """MemoryStore._render_block()."""
    title = {"memory": "MEMORY (your personal notes)", "user": "USER PROFILE (who the user is)"}[kind]
    n = len(content)
    return f"{'═' * 46}\n{title} [{min(100, n * 100 // limit)}% — {n:,}/{limit:,} chars]\n{'═' * 46}\n{content}"


def build(soul=DEFAULT, files=None, rows=("  - tea: Brews tea.",), memory=None, user=None, plugin=None, cwd="/srv/garden",
          old=False, workspace=False, date="Conversation started: Monday, December 21, 2026 (UTC)\nModel: gpt-test"):
    work = ("Workspace (snapshot at session start — re-check with `git` before acting on it):\n- Root: /srv/garden\n- Status: clean",
            HINT) if workspace else ()
    host = f"Host: Linux (6.1)\nUser home directory: /srv/demo\nCurrent working directory: {cwd}"
    rest = [block("memory", memory) if memory else None, block("user", user) if user else None, plugin]
    listing = skills(rows, old) if rows else None
    context = FILES + files if files else None
    parts = ([soul, OLD_HELP, GUIDE, listing, host, PROFILE, HINT, context, *rest, date] if old else
             [soul, HELP, GUIDE, None if workspace else HINT, context, *work, listing, *rest, PROFILE, date,
              f"# Hermes runtime environment\n\n{host}\n\n<!-- End Hermes runtime environment -->"])
    return "\n\n".join(p.strip() for p in parts if p)


class PromptCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.sql("ALTER TABLE sessions ADD COLUMN system_prompt TEXT", "ALTER TABLE sessions ADD COLUMN system_prompt_hash TEXT",
                 "ALTER TABLE sessions ADD COLUMN tool_names TEXT", "ALTER TABLE sessions ADD COLUMN cwd TEXT",
                 "CREATE TABLE system_prompts(hash TEXT PRIMARY KEY, prompt TEXT NOT NULL)")
        self.setting("")

    def setting(self, yaml):
        (self.home / "config.yaml").write_text(yaml, encoding="utf-8")

    def keep(self, words):
        """StoreHolder._store_system_prompt(): one row for the same text."""
        key = hashlib.sha256(words.encode("utf-8")).hexdigest()
        self.sql(("INSERT OR IGNORE INTO system_prompts VALUES (?,?)", (key, words)))
        return key

    def chat(self, sid, prompt, tools=None, **kw):
        self.session(sid, system_prompt_hash=self.keep(prompt),
                     tool_names=self.keep(json.dumps(tools)) if tools is not None else None, **kw)


class Split(unittest.TestCase):
    FULL = dict(soul="# Fern\nYou look after a garden.", files="## AGENTS.md\n\n# Rules\n\nWater at dawn.",
                memory="Roses need shade.\n§\nThe pump is loud.", user="Likes tulips.", plugin=PLUGIN)

    def check(self, prompt, **want):
        got = gp.split(prompt, bool(want.get("plugin")))
        self.assertEqual({k: got[k] and got[k].strip() for k in ("persona", "files", "memory", "user", "provider")},
                         {"persona": want["soul"], "files": want["files"], "memory": want["memory"], "user": want["user"],
                          "provider": want["plugin"]})
        return got

    def test_every_part_is_told_apart_in_both_orders(self):
        for old in (False, True):
            with self.subTest(old=old):
                got = self.check(build(old=old, **self.FULL), **self.FULL)
                self.assertIn("- tea: Brews tea.", got["skills"])
                self.assertIn("Finishing the job", got["hermes"])
                self.assertNotIn("tea", got["hermes"])
                self.assertEqual(got["cwd"], "/srv/garden")

    def test_the_workspace_note_is_not_a_rule_of_the_project(self):
        got = self.check(build(workspace=True, **self.FULL), **self.FULL)
        self.assertNotIn("Root:", got["files"] + got["skills"])

    def test_a_file_that_quotes_the_headings_of_hermes(self):
        """The rules of somebody who works on Hermes, or a prompt pasted into AGENTS.md as an example."""
        quoted = ("## AGENTS.md\n\n# How a prompt looks\n\n" + skills(["  - fake: Not a skill."]) + "\n\n" + block("memory", "Not a note.")
                  + "\n\n## Skills\n\nKeep them short.\n\nConversation started: never\n\nThe last rule.")
        for old in (False, True):
            with self.subTest(old=old):
                got = self.check(build(old=old, **{**self.FULL, "files": quoted}), **{**self.FULL, "files": quoted})
                self.assertNotIn("fake", got["skills"])

    def test_a_note_that_quotes_a_memory_heading(self):
        notes = "Watch for this:\n\n" + block("user", "Somebody else.") + "\n\nand for tags like <available_skills>.\n§\nThe pump is loud."
        self.check(build(**{**self.FULL, "memory": notes}), **{**self.FULL, "memory": notes})

    def test_a_plugin_whose_place_is_not_marked_is_not_taken_for_rules(self):
        """No skills and no notes: nothing says where the project file ends and the text of the plugin begins."""
        prompt = build(files="## AGENTS.md\n\nWater at dawn.", rows=(), plugin=PLUGIN)
        self.assertFalse(gp.split(prompt, True)["files_whole"])
        self.assertTrue(gp.split(build(files="## AGENTS.md\n\nWater at dawn.", rows=()), False)["files_whole"])
        # nor where the instructions of Hermes end when there is no project file either
        self.assertFalse(gp.split(build(rows=(), plugin=PLUGIN), True)["hermes"])

    def test_plain_installation(self):
        got = gp.split(build(rows=()), False)
        self.assertEqual([k for k in ("files", "skills", "memory", "user", "provider") if got[k]], [])
        self.assertEqual((got["persona"], got["cwd"]), (DEFAULT, "/srv/garden"))
        self.assertIn("Finishing the job", got["hermes"])

    def test_a_chat_between_bots_has_no_date(self):
        """system_prompt.py _timestamp_line(): a conversation of months names the time zone, or only the model."""
        for date in ("Timezone: UTC\nModel: gpt-test", "Model: gpt-test"):
            with self.subTest(date=date):
                self.check(build(date=date, **self.FULL), **self.FULL)

    def test_text_without_any_sign_of_hermes(self):
        got = gp.split("You are a pirate.", True)
        self.assertEqual({k for k, v in got.items() if v}, set())


class Measured(PromptCase):
    def test_characters_add_up_and_the_soul_is_the_owners(self):
        (self.home / "SOUL.md").write_text(DEFAULT, encoding="utf-8")
        prompt = build(files="## AGENTS.md\n\nПоливай на рассвете.", memory="Roses.", user="Tulips.")
        self.chat("a", prompt)
        d = gp.collect()["chat"]
        self.assertEqual(sum(p["chars"] for p in d["parts"].values()), len(prompt))
        self.assertEqual(d["parts"]["persona"]["chars"], len(DEFAULT))
        self.assertEqual((d["parts"]["memory"]["chars"], d["file"]), (6, "AGENTS.md"))

    def test_without_soul_md_the_standard_character_belongs_to_hermes(self):
        self.chat("a", build())
        parts = gp.collect()["chat"]["parts"]
        self.assertNotIn("persona", parts)
        self.assertGreater(parts["hermes"]["chars"], len(DEFAULT))

    def test_tokens_are_not_characters_by_four_for_every_language(self):
        """The core's own examples: four Latin letters, two Cyrillic ones or one Chinese sign make a token."""
        self.assertEqual([gp.tokens(t) for t in ("abcd" * 10, "вода" * 10, "水" * 10, "")], [10, 20, 10, 0])

    def test_tools_are_counted_when_their_descriptions_are_stored(self):
        tools = [{"type": "function", "function": {"name": f"t{i}", "description": "Поливает " * 50, "parameters": {}}} for i in range(3)]
        self.chat("a", build(), tools={"version": "abc", "tools": tools})
        d = gp.collect()["chat"]
        sent = json.dumps(tools, ensure_ascii=False)
        self.assertEqual((d["tools"]["n"], d["tools"]["chars"]), (3, len(sent)))
        self.assertEqual(d["tokens"], gp.tokens(build()) + gp.tokens(sent))
        self.assertIn("Descriptions of tools", text(gp.card(gp.collect())))

    def test_a_list_of_names_gives_a_number_and_no_size(self):
        self.session("a", system_prompt_hash=self.keep(build()), tool_names='["terminal", "memory"]')
        page = text(gp.card(gp.collect()))
        self.assertIn("The descriptions of 2 tools are sent too; their size is not stored", page)
        self.assertNotIn("Descriptions of tools", page)

    def test_broken_or_missing_tools(self):
        self.session("a", system_prompt_hash=self.keep(build()), tool_names='["termi')
        self.assertIsNone(gp.collect()["chat"]["tools"])
        self.assertIn("they are not counted", text(gp.card(gp.collect())))


class WhichChat(PromptCase):
    def test_the_newest_conversation_not_a_job_and_not_a_helper(self):
        self.chat("old", build(soul="Old character."), ago=3 * DAY)
        self.chat("new", build(soul="New."), ago=2 * DAY)
        self.chat("helper", build(soul="Helper."), source="subagent", ago=HOUR)
        self.chat("job", build(soul="Job."), source="cron", ago=HOUR)
        self.session("empty", ago=60)               # a group chat in which the model was never called
        d = gp.collect()
        self.assertEqual([d[k]["parts"]["persona"]["chars"] for k in ("chat", "cron")], [4, 4])
        self.assertAlmostEqual(d["chat"]["started"], self.now - 2 * DAY, places=3)

    def test_nothing_to_read_is_not_an_empty_prompt(self):
        self.assertIn("no conversations yet", text(gp.card(gp.collect())))
        self.sql("DROP TABLE sessions")
        self.assertIsNone(gp.collect())
        self.assertIn("could not be checked", text(gp.card(None)))
        with mock.patch("sqlite3.connect", side_effect=sqlite3.OperationalError("unable to open database file")):
            self.assertIsNone(gp.collect())         # a file closed to the user of the dashboard
        (self.home / "state.db").write_bytes(b"SQLite format 3\x00 cut half way")
        self.assertIsNone(gp.collect())


class OlderCore(HomeCase):
    def test_the_prompt_lies_in_the_row_and_nothing_else_exists(self):
        """Before the table system_prompts: no hash, no tools, no folder."""
        self.addCleanup(shutil.rmtree, self.home, True)
        self.sql("ALTER TABLE sessions ADD COLUMN system_prompt TEXT")
        self.session("a", system_prompt=build(old=True, memory="Roses."))
        d = gp.collect()["chat"]
        self.assertEqual((d["parts"]["memory"]["chars"], d["tools"]), (6, None))


class Card(PromptCase):
    SECRET = "The safe code is 4711 <script>"

    def test_the_page_never_shows_the_text(self):
        self.setting("memory:\n  provider: <b>garden</b>\n")
        self.chat("a", build(soul=self.SECRET, files=f"## AGENTS.md\n\n# {self.SECRET}", memory=self.SECRET, user=self.SECRET,
                             rows=(f"  - x: {self.SECRET}",), plugin=self.SECRET), source="<i>x</i>")
        page = gp.card(gp.collect())
        for bad in ("4711", "<script>", "<i>x</i>", "<b>garden", "/srv/garden", str(self.home)):
            self.assertNotIn(bad, page)
        self.assertIn("&lt;b&gt;garden", page)

    def test_advice_names_the_largest_part_only_when_it_is_large(self):
        self.chat("a", build(files="## AGENTS.md\n\n" + "Water at dawn. " * 200), ago=DAY)
        self.assertNotIn("The largest part", text(gp.card(gp.collect())))
        self.chat("b", build(files="## AGENTS.md\n\n" + "Water at dawn. " * 2000))
        self.assertIn("The largest part you can change is AGENTS.md", text(gp.card(gp.collect())))

    def test_a_job_is_mentioned_when_it_carries_something_else(self):
        self.chat("a", build(files="## AGENTS.md\n\n" + "Water at dawn. " * 2000))
        self.chat("j", build(files="## AGENTS.md\n\n" + "Water at dawn. " * 1950), source="cron", ago=2 * HOUR)
        self.assertNotIn("A scheduled job carries", text(gp.card(gp.collect())))
        self.chat("k", build(), source="cron")
        self.assertIn("A scheduled job carries about", text(gp.card(gp.collect())))

    def test_a_job_without_any_tools_is_compared_with_a_chat(self):
        """No tools is a known size, zero; only a list of names leaves the size unknown."""
        tools = [{"type": "function", "function": {"name": "water", "description": "Waters a bed. " * 900, "parameters": {}}}]
        self.chat("a", build(), tools={"version": "v", "tools": tools})
        self.chat("j", build(), tools={"version": "v", "tools": []}, source="cron", ago=2 * HOUR)
        self.assertIn("A scheduled job carries about", text(gp.card(gp.collect())))
        self.session("k", source="cron", ago=60, system_prompt_hash=self.keep(build()), tool_names='["water"]')
        self.assertNotIn("A scheduled job carries", text(gp.card(gp.collect())))


if __name__ == "__main__":
    unittest.main()
