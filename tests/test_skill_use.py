"""«Skills nobody uses»: which skills are really in the prompt, what counts as unused, and when it is too early to say.

skills/.usage.json is written the way Hermes v1.1.0 writes it (tools/skill_usage.py _empty_record() and
save_usage()), the folders the way tools/skills_sync.py and archive_skill() leave them.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_skill_use as su  # noqa: E402
from hermes_dashboard import skill_files  # noqa: E402


class SkillCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.root = self.home / "skills"
        shutil.rmtree(self.root, True)
        self.root.mkdir()
        for name in (".gitignore", "config.yaml", "cron/jobs.json"):
            (self.home / name).unlink(missing_ok=True)
        self.now += 400 * DAY       # so the files of the test have been on the disk for 400 days
        self.usage = {}
        self.record("long-gone", created=300)

    def stamp(self, ago):
        return None if ago is None else datetime.fromtimestamp(self.now - ago * DAY, timezone.utc).isoformat()

    def record(self, name, created=100, used=None, viewed=None, **kw):
        self.usage[name] = {
            "created_by": None, "use_count": int(used is not None), "view_count": int(viewed is not None),
            "last_used_at": self.stamp(used), "last_viewed_at": self.stamp(viewed), "patch_count": 0,
            "patch_generation": 0, "last_reused_patch_generation": 0, "last_patched_at": None,
            "created_at": self.stamp(created), "state": "active", "pinned": False, "archived_at": None,
            "first_seen_at": None, **kw}

    def file(self, rel, name=None, about="Does a thing.", extra=""):
        folder = self.root / rel
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name or folder.name}\ndescription: {about}\n{extra}---\n\n# Body\n", encoding="utf-8")

    def skill(self, rel, about="Does a thing.", extra="", **record):
        self.file(rel, about=about, extra=extra)
        self.record(rel.rpartition("/")[2], **record)

    def save(self):
        (self.root / ".usage.json").write_text(
            json.dumps(self.usage, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")

    def collect(self):
        self.save()
        return su.collect(self.now)

    def names(self):
        return [s["name"] for s in self.collect()["unused"]]


class InThePrompt(SkillCase):
    def test_a_mix_of_every_state(self):
        for i in range(20):
            self.skill(f"used/u{i}", used=i, viewed=i)
        for i in range(4):
            self.skill(f"idle/n{i}")
        for i in range(9):
            self.skill(f"idle/s{i}", state="stale")
        for i in range(5):
            self.skill(f"idle/o{i}", used=70 + i, viewed=70 + i, state="stale", created=200)
        for i in range(6):
            self.skill(f".archive/a{i}", state="archived")
        d = self.collect()
        self.assertEqual(d["total"], 38)
        self.assertEqual({s["name"] for s in d["unused"]},
                         {f"n{i}" for i in range(4)} | {f"s{i}" for i in range(9)} | {f"o{i}" for i in range(5)})
        self.assertEqual({s["state"] for s in d["unused"]}, {"active", "stale"})
        old = next(s for s in d["unused"] if s["name"] == "o3")
        self.assertAlmostEqual(old["last"], self.now - 73 * DAY, delta=1)
        self.assertAlmostEqual(old["created"], self.now - 200 * DAY, delta=1)

    def test_a_skill_the_agent_keeps_editing_is_not_forgotten(self):
        self.skill("edited", last_patched_at=self.stamp(5))
        self.skill("edited-long-ago", last_patched_at=self.stamp(90))
        self.assertEqual(self.names(), ["edited-long-ago"])

    def test_an_empty_value_in_the_front_matter_is_no_condition(self):
        self.skill("null-lists", extra="platforms: null\nrequires_tools: ~\n")
        self.file("no-newline-at-the-end")
        path = self.root / "no-newline-at-the-end" / "SKILL.md"
        path.write_text("---\nname: Proper Name\ndescription: x\n---", encoding="utf-8")
        self.record("Proper Name")
        self.assertEqual(sorted(self.names()), ["Proper Name", "null-lists"])

    def test_jobs_that_cannot_be_read_may_need_any_skill(self):
        self.skill("needed-by-a-job")
        (self.home / "cron" / "jobs.json").write_text('{"jobs": [{"skills": ["needed-by', encoding="utf-8")
        self.assertIsNone(self.collect())
        self.assertIn("cron/jobs.json", su.card(None))

    def test_the_files_decide_and_not_the_state_in_the_record(self):
        self.skill("back-from-archive", state="archived")
        self.record("deleted-by-hand")
        self.assertEqual(self.names(), ["back-from-archive"])

    def test_what_the_core_keeps_out_of_the_prompt_is_not_listed(self):
        self.skill("listed")
        self.skill("off-by-name")
        self.file("off-by-folder", name="Another Name")
        self.skill("other-os", extra="platforms: [nosuchos]\n")
        self.skill("other-os-block", extra="platforms:\n  - nosuchos\n")
        self.skill("only-in-docker", extra="environments: [docker]\n")
        self.skill("only-with-tool", extra="metadata:\n  hermes:\n    requires_tools: [browser]\n")
        self.skill("listed/references/example")
        self.skill("node_modules/pkg")
        (self.home / "config.yaml").write_text(
            "model:\n  default: x\nskills:\n  config: {}\n  disabled:\n  - off-by-name\n  # by hand\n  - \"off-by-folder\"\n"
            "terminal:\n  cwd: .\n", encoding="utf-8")
        d = self.collect()
        self.assertEqual(([s["name"] for s in d["unused"]], d["total"]), (["listed"], 1))

    def test_other_ways_to_write_the_same_lists(self):
        with mock.patch.object(su.sys, "platform", "linux"):
            self.skill("a", extra="platforms: [macos, linux]\n")
            self.skill("b", extra="platforms:\n- Linux\n")
            self.skill("c", extra="metadata:\n  hermes:\n    requires_tools: []\n    tags: [x]\n")
            self.skill("d")
            (self.home / "config.yaml").write_text("skills:\n  disabled: [d, 'e']  # two\n", encoding="utf-8")
            self.assertEqual(self.names(), ["a", "b", "c"])

    def test_a_disabled_list_of_something_else_switches_nothing_off(self):
        self.skill("mine")
        (self.home / "config.yaml").write_text("plugins:\n  disabled:\n  - mine\nskills:\n  index_desc_limit: 60\n", encoding="utf-8")
        self.assertEqual(self.names(), ["mine"])

    def test_the_name_comes_from_the_front_matter(self):
        (self.root / "folder").mkdir()
        (self.root / "folder" / "SKILL.md").write_bytes(b"\xef\xbb\xbf---\r\nname: \"real-name\"\r\ndescription: x\r\n---\r\n")
        self.record("real-name", used=1)
        (self.root / "bare").mkdir()
        (self.root / "bare" / "SKILL.md").write_bytes(b"no front matter \xff\xd0")
        self.record("bare")
        self.assertEqual(self.names(), ["bare"])

    def test_a_link_back_up_the_tree_is_walked_once(self):
        self.skill("cat/idle")
        up = self.root / "cat" / "up"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(up))
        else:
            up.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(os.rmdir if sys.platform == "win32" else os.unlink, up)
        with mock.patch.object(skill_files, "read_text_safe", wraps=skill_files.read_text_safe) as read:
            self.assertEqual([s["name"] for s in skill_files.found()], ["idle"])
        self.assertEqual(self.names(), ["idle"])
        self.assertEqual(sum(c.args[0].name == "SKILL.md" for c in read.call_args_list), 1)


class Unused(SkillCase):
    def test_the_borders_of_sixty_and_thirty_days(self):
        self.skill("used-59", used=59)
        self.skill("used-61", used=61)
        self.skill("viewed-59", viewed=59)
        self.skill("used-long-ago-viewed-lately", used=90, viewed=5)
        self.skill("new-29", created=29)
        self.skill("new-31", created=31)
        self.assertEqual(self.names(), ["new-31", "used-61"])

    def test_no_record_means_never_opened_once_the_file_is_old_enough(self):
        self.file("built-in")
        self.save()
        self.assertEqual([(s["name"], s["last"], s["created"], s["state"]) for s in self.collect()["unused"]],
                         [("built-in", None, None, "active")])
        self.now -= 380 * DAY       # the same file, 20 days after it was put there
        self.usage = {}
        self.record("long-gone", created=300)
        self.assertEqual(self.names(), [])

    def test_what_a_person_decided_to_keep_or_needs(self):
        self.skill("pinned", pinned=True)
        self.skill("by-name")
        self.skill("deep/by-path")
        self.skill("old-field")
        self.skill("hermes-agent")
        self.skill("nobody")
        self.jobs({"id": "1", "skills": ["by-name", "deep/by-path"], "enabled": False}, {"id": "2", "skill": "old-field"}, {"id": "3"})
        self.assertEqual(self.names(), ["nobody"])

    def test_own_skills_first_and_never_opened_before_opened_once(self):
        (self.root / ".bundled_manifest").write_text("stock:0123abcd\n", encoding="utf-8")
        self.skill("stock", used=80)
        self.skill("mine-old", used=70)
        self.skill("mine-never")
        self.skill("cat/by-agent", created_by="agent")
        self.skill("from-hub", created_by="installed")
        order = [(s["name"], s["ours"]) for s in self.collect()["unused"]]
        self.assertEqual(order, [("by-agent", True), ("mine-never", True), ("mine-old", True), ("from-hub", False), ("stock", False)])

        (self.home / ".gitignore").write_text("*\n!/skills/mine-old/\n", encoding="utf-8")
        ours = {s["name"] for s in self.collect()["unused"] if s["ours"]}
        self.assertEqual(ours, {"mine-old", "by-agent"})

    def test_the_size_is_the_lines_of_the_unused_ones(self):
        self.skill("aaaa", about="x" * 20)                      # "    - aaaa: " + 20 + newline = 33
        self.skill("bbbb", about="слово " * 40)                 # cut at 60 = 73
        self.skill("cccc", about=">-\n  one two\n  three")      # "one two three" = 26
        self.skill("dddd", about="y" * 500, used=1)
        self.assertEqual(self.collect()["tokens"], 33)          # 132 / 4
        (self.home / "config.yaml").write_text("skills:\n  index_desc_limit: 100\n", encoding="utf-8")
        self.assertEqual(self.collect()["tokens"], 43)          # 172 / 4


class CannotSay(SkillCase):
    def test_no_file_or_a_broken_one_is_not_all_is_well(self):
        self.file("idle")
        self.assertIsNone(su.collect(self.now))
        for raw in (b"", b'{"idle": {"use_co', b"[]", b"\xff\xfe\x00"):
            (self.root / ".usage.json").write_bytes(raw)
            self.assertIsNone(su.collect(self.now), raw)
        page = su.card(None)
        self.assertIn("no data", page)
        self.assertNotIn("p-ok", page)

    def test_bom_and_foreign_values_do_not_break_it(self):
        self.skill("idle")
        self.usage["idle"]["last_used_at"] = "yesterday"
        self.usage["odd"] = "text"
        self.save()
        raw = (self.root / ".usage.json").read_bytes()
        (self.root / ".usage.json").write_bytes(b"\xef\xbb\xbf" + raw)
        self.assertEqual([s["name"] for s in su.collect(self.now)["unused"]], ["idle"])

    def test_too_early_to_judge(self):
        self.usage = {}
        self.skill("idle", created=59)
        self.skill("later", created=40)
        d = self.collect()
        self.assertEqual((d["unused"], d["tokens"], d["total"], d["early"]), ([], 0, 2, True))
        self.assertAlmostEqual(d["since"], self.now - 59 * DAY, delta=1)
        page = su.card(d)
        self.assertIn("too early", page)
        self.assertIn(su._date(d["since"]), page)
        self.assertNotIn("p-ok", page)

        self.usage["idle"]["created_at"] = self.stamp(61)
        self.assertEqual(self.names(), ["idle", "later"])

        self.usage = {}
        d = self.collect()
        self.assertEqual((d["since"], d["early"]), (None, True))
        self.assertIn("has not counted anything", su.card(d))


class Card(SkillCase):
    def test_twelve_names_and_how_many_more(self):
        for i in range(9):
            self.skill(f"own{i}", created_by="agent")
        for i in range(6):
            self.skill(f"hub{i}", created_by="installed", used=80)
        self.skill("busy", used=1)
        page = su.card(self.collect())
        plain = text(page)
        self.assertIn('id="skilluse"', page)
        self.assertIn("15 of 16 skills", plain)
        self.assertEqual(page.count('class="chip"'), 12)
        self.assertIn("…and 3 more", plain)
        self.assertIn("own0 · never", plain)
        self.assertIn("hub2 · " + su._date(self.now - 80 * DAY), plain)
        self.assertLess(plain.index("own8"), plain.index("hub0"))
        self.assertNotIn("busy", plain)
        self.assertIn("hermes skills config", plain)
        self.assertIn("skills.disabled", plain)

    def test_a_small_number_is_called_small_and_a_big_one_is_not(self):
        self.skill("idle")
        d = self.collect()
        self.assertIn("not much", su.card(d))
        self.assertNotIn("not much", su.card({**d, "tokens": 12000}))
        self.assertIn("12\u00a0000 tokens", su.card({**d, "tokens": 12000}))

    def test_nothing_unused(self):
        self.skill("busy", used=1)
        page = su.card(self.collect())
        self.assertIn("p-ok", page)
        self.assertNotIn('class="chip"', page)

    def test_names_are_escaped_and_nothing_else_of_the_skill_gets_out(self):
        self.file("odd", name="<b>x</b>", about="MARKER-7731 secret")
        self.record("<b>x</b>", note="MARKER-7731")
        d = self.collect()
        self.assertEqual(len(d["unused"]), 1)
        page = su.card(d)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        self.assertNotIn("<b>x", page)
        self.assertNotIn("MARKER-7731", json.dumps(d) + page)
        self.assertNotIn(str(self.home.name), json.dumps(d) + page)


if __name__ == "__main__":
    unittest.main()
