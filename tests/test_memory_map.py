"""The memory map tab (gen_memory_map.py) on a fake exporter — no plugin, no agent needed.

Requirements, in the owner's words, each a test below:
- a dashboard that does not turn the tab on is the dashboard it was: no tab, no link, nothing spawned;
- turned on, the tab sits in the sidebar and the phone tabs like the others, the Memory view links to it, and it
  speaks both languages;
- a broken export (crash, garbage, wrong format, hang, missing plugin or store) costs only this tab: it says it is
  unavailable instead of showing numbers, the log gets a "[section] memory-map failed" line, the build goes on;
- memory text is written from chat messages, so markup in it is shown as text, never run;
- the tab shows what the export decided (trust words, what is weak, the health category) without re-deciding;
- the exporter is asked for the configured store, in the dashboard's zone;
- the tab says it is experimental, in both languages;
- the first page is the memory itself: every fact the agent can still find is there as a sentence, with or without a
  name, with when it was recorded and how often it came up; what search no longer finds is apart and says so;
- it says when the last new fact came and when the page was built, so a quiet memory is not taken for a stale page,
  and that the map is one store, not everything the agent knows;
- a question shows the texts it is about and what to answer in the chat, not only numbers;
- the connections page has every fact the map shows, tied to its names and to the facts it argues with or repeats.

The snapshots below are shaped like the plugin's real output (schema_version 1, docs/memory-map.md there),
including its dirty cases: an old record with no source, a corrected version with no text, a hidden version."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from hermes_dashboard import build, config, i18n, render  # noqa: E402

XSS = '<script>alert("mm")</script>'
IMG = '<img src=x onerror=alert(1)>'


def snapshot(**over) -> dict:
    """A small family store as the exporter prints it."""
    fact = {"id": 1, "text": "Varya is in class 2B.", "ents": [3], "cat": "school", "origin": "said", "trust": 0.6,
            "trust_level": "normal", "status": "current", "from": None, "to": None, "to_exact": None,
            "rec": "2026-10-20", "first": "2026-09-01", "via": "tool", "chat": "dm", "by": "Dmitry",
            "conf": [{"d": "2026-10-21", "by": "Alena"}], "recalls": 4, "helpful": 1, "last": None,
            "versions": [{"seq": 1, "status": "corrected", "text": None, "from": None, "to": None, "to_exact": True,
                          "rec": "2026-09-01", "closed": "2026-09-02", "origin": "said", "via": "tool"},
                         {"seq": 2, "status": "changed", "text": None, "hidden": True, "from": None, "to": None,
                          "to_exact": True, "rec": "2026-09-02", "closed": "2026-10-20", "origin": None, "via": None},
                         {"seq": 3, "status": "current", "text": "Varya is in class 2B.", "from": None, "to": None,
                          "to_exact": True, "rec": "2026-10-20", "closed": None, "origin": "said", "via": "tool"}],
            "mergedFrom": [], "weak": []}
    legacy = dict(fact, id=2, text="Varya is allergic to peanuts.", cat="health", origin="unknown", trust=0.3,
                  trust_level="normal", via="legacy", chat=None, by=None, conf=[], versions=[])
    data = {"schema_version": 1,
            "SNAP": {"made": "2026-10-28T03:14:00+07:00", "tz": "+07:00", "store": "memory_store.db",
                     "schema": {"store": "2"}, "counts": {"current": 2, "legacy": 1, "entities": 1},
                     "week_from": "2026-10-21", "excluded": [], "experience": {"included": False},
                     "dreaming": {"read": False, "reason": "not_requested", "files": {}}},
            "ENT": [{"id": 3, "name": "Varya", "type": None, "declared": True, "aliases": [], "text_aliases": [],
                     "standing": "established", "stale": False, "since": "2026-09-01", "facts": 2}],
            "FACTS": [fact, legacy], "CONFLICTS": [], "PENDING": [], "TOMBS": [{"id": 9, "d": "2026-10-25"}],
            "MERGES": [], "HIDDEN": [], "FEED": [{"d": "2026-10-27", "k": "new", "f": 1}], "ATTEMPTS": []}
    data.update(over)
    return data


def fake_plugin(home: Path, code: str) -> str:
    """A plugin folder whose memory_map.py runs *code* (sys and json imported)."""
    plug = home / "plug"
    plug.mkdir(parents=True, exist_ok=True)
    (plug / "memory_map.py").write_text("import json, sys, time\n" + code + "\n", encoding="utf-8")
    return "plug"


def printing(data) -> str:
    return "sys.stdout.write(%r)" % json.dumps(data)


def panel(html: str, key: str) -> str:
    """One page of the tab: from its <div class="mm-pg" data-pg="key"> to the next page."""
    m = re.search(r'<div class="mm-pg[^"]*" data-pg="%s">' % re.escape(key), html)
    assert m, "no panel " + key
    end = html.find('<div class="mm-pg', m.end())
    return html[m.end():end if end > 0 else len(html)]


def new_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="hd-mm-"))
    _HOMES.append(home)
    (home / "memory_store.db").write_bytes(b"")   # the exporter is fake; only its presence is checked
    return home


def cfg_for(home: Path, extra: dict | None = None) -> config.Config:
    data = {"views": {"memory_map": True}, "memory_map": {"plugin_dir": "plug", "timeout_s": 20},
            "timezone": {"offset_hours": 7}}
    for k, v in (extra or {}).items():
        data[k] = dict(data.get(k, {}), **v) if isinstance(v, dict) else v
    cfg = config.Config(data)
    cfg.home = home
    return cfg


def build_pages(home: Path, data: dict) -> tuple[dict[str, str], str]:
    cfgp = home / "dashboard" / "dashboard.json"
    cfgp.parent.mkdir(exist_ok=True)
    data = dict({"i18n": {"default": "en", "languages": ["en", "ru"]}, "views": {"config_map": False}}, **data)
    cfgp.write_text(json.dumps(data), encoding="utf-8")
    out = home / "public"
    # the build's stderr carries the exporter's, in any encoding: read it as UTF-8 with replacements, as a log would
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-m", "hermes_dashboard.build", "--config", str(cfgp), "--out", str(out)],
                       env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if r.returncode != 0:
        raise AssertionError("build failed: " + r.stderr[-2000:])
    return {p.name: p.read_text(encoding="utf-8") for p in out.glob("*.html")}, r.stderr


_HOMES: list[Path] = []


def tearDownModule():
    for home in _HOMES:   # every build leaves a home and its public/ behind otherwise
        shutil.rmtree(home, ignore_errors=True)


class MemoryMapTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_lang("en")

    def test_the_exporter_gets_no_credentials(self):
        """The exporter is the plugin's code, at a path the settings page can change: it gets the agent home and none
        of the dashboard's own credentials (the Anthropic admin key the usage collector reads)."""
        home = new_home()
        seen = home / "env.json"
        names = ("ANTHROPIC_ADMIN_KEY", "HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY", "HERMES_HOME")
        fake_plugin(home, "import os\nopen(%r, 'w').write(json.dumps({k: os.environ.get(k) for k in %r}))\n"
                    % (str(seen), names) + printing(snapshot()))
        with mock.patch.dict(os.environ, {"ANTHROPIC_ADMIN_KEY": "sk-ant-admin01-test",
                                          "HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY": "sk-ant-admin01-test2"}):
            data, why = build.gen_memory_map.load(cfg_for(home))
        self.assertIsNone(why)
        got = json.loads(seen.read_text(encoding="utf-8"))
        self.assertIsNone(got["ANTHROPIC_ADMIN_KEY"])
        self.assertIsNone(got["HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY"])
        self.assertEqual(got["HERMES_HOME"], str(home))

    def test_stored_text_never_reaches_the_build_log(self):
        """The build log is not behind the password. A record the view cannot draw, or an exporter that dies with
        memory text in its error, leaves a failure line without that text, and the rest of the dashboard is built."""
        secret = "Пароль от почты: hunter2"
        cases = {
            "a contradiction's other side is text": printing(snapshot(CONFLICTS=[{"a": 1, "b": secret}])),
            "a pending contradiction names text": printing(snapshot(
                PENDING=[{"kind": "conflict", "n": 1, "a": 1, "b": secret}])),
            "the exporter dies on a stored text": "raise ValueError(%r)" % secret,
        }
        for label, code in cases.items():
            with self.subTest(label):
                home = new_home()
                fake_plugin(home, code)
                pages, err = build_pages(home, {"views": {"config_map": False, "memory_map": True},
                                                "memory_map": {"plugin_dir": "plug"}})
                self.assertNotIn("hunter2", err)
                self.assertIn('id="v-cost"', pages["index.html"])
                self.assertIn('id="v-mmap"', pages["index.html"])

    @unittest.skipUnless(os.name == "posix", "a process group is POSIX; on Windows only the exporter itself is killed")
    def test_a_timed_out_export_leaves_no_process_behind(self):
        """memory_map.python may be a wrapper (uv run, a shell script) that starts the real exporter as its child:
        a timeout stops both, so a hanging export does not pile up a process every 30 minutes."""
        home = new_home()
        alive = home / "alive"
        child = "import time, pathlib; time.sleep(3); pathlib.Path(%r).write_text('x')" % str(alive)
        fake_plugin(home, "import subprocess\nsubprocess.Popen([sys.executable, '-c', %r])\ntime.sleep(30)" % child)
        buf = io.StringIO()
        with redirect_stderr(buf):
            data, why = build.gen_memory_map.load(cfg_for(home, {"memory_map": {"timeout_s": 1}}))
        self.assertEqual(why.code, "timeout")
        time.sleep(4)
        self.assertFalse(alive.exists(), "the exporter's child outlived the timeout")

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX")
    def test_the_build_says_when_every_local_user_can_read_the_map(self):
        """The tab puts memory text into the pages. When every local account can reach them (each folder up to the
        output enterable by others), the build log says so; a folder closed to others ends the warning."""
        home = new_home()
        fake_plugin(home, printing(snapshot()))
        home.chmod(0o755)
        _, err = build_pages(home, {"views": {"config_map": False, "memory_map": True},
                                    "memory_map": {"plugin_dir": "plug"}})
        if all(p.stat().st_mode & 0o001 for p in [home, *home.parents]):
            self.assertIn("every local user", err)
        home.chmod(0o750)
        _, err = build_pages(home, {"views": {"config_map": False, "memory_map": True},
                                    "memory_map": {"plugin_dir": "plug"}})
        self.assertNotIn("every local user", err)

    def test_off_changes_nothing_and_runs_nothing(self):
        """Off (the default, or said so) — the same sidebar, tabs and Memory view, and the exporter never runs,
        even when a plugin folder is configured."""
        home = new_home()
        marker = home / "ran"
        fake_plugin(home, "open(%r, 'w').write('x')\n" % str(marker) + printing(snapshot()))
        plain = config.Config({})
        off = config.Config({"views": {"memory_map": False}, "memory_map": {"plugin_dir": "plug"}})
        self.assertFalse(plain.get("views.memory_map"), "the tab is off unless asked for")
        for cfg in (plain, off):
            self.assertEqual(render.view_list(cfg), render.view_list(config.Config({"views": {"config_map": True}})))
            self.assertNotIn("mmap", render.rail(cfg, "en", "over", "x", "y", "z", "s", "c"))
            self.assertNotIn("mmap", render.bottom_tabs(cfg, "en", "over"))
        host = {"sync_at": "03:00"}
        k = {"FACTS": 3, "MSGS": 10, "MEMCALLS": 1}
        self.assertEqual(build.view_memory(plain, k, build.MEMORY_UNKNOWN, {}, host),
                         build.view_memory(off, k, build.MEMORY_UNKNOWN, {}, host))
        self.assertNotIn("#mmap", build.view_memory(off, k, build.MEMORY_UNKNOWN, {}, host))
        pages, _err = build_pages(home, {"memory_map": {"plugin_dir": "plug"}})
        self.assertFalse(marker.exists(), "the exporter ran although the tab is off")
        for name, html in pages.items():
            # "h1 .exp": the tab's own CSS, even a rule shared pages could carry, stays out (Codex review: the
            # experimental-label rule sat in style.css, so every page changed with the tab off)
            for needle in ("v-mmap", "mmap", "mm-pg", "Memory map", "Карта памяти", "h1 .exp"):
                self.assertNotIn(needle, html, f"{needle!r} in {name} with the tab off")

    def test_on_the_tab_is_in_both_navigations_and_linked_from_memory(self):
        home = new_home()
        fake_plugin(home, printing(snapshot()))
        pages, err = build_pages(home, {"views": {"config_map": False, "memory_map": True},
                                        "memory_map": {"plugin_dir": "plug"}})
        en, ru = pages["index.html"], pages["index.ru.html"]
        self.assertNotIn("memory-map failed", err)
        self.assertEqual(en.count('<button data-v="mmap">'), 2, "one button in the sidebar, one in the phone tabs")
        self.assertIn('id="v-mmap"', en)
        mem = en[en.index('id="v-mem"'):en.index('id="v-mmap"')]
        self.assertIn('href="#mmap"', mem, "the Memory view links to the map")
        self.assertIn(">Memory map<", en)
        self.assertIn(">Карта памяти<", ru)
        self.assertIn("Нужно от тебя", ru)
        self.assertIn("Varya is in class 2B.", en)
        for name, html in pages.items():
            self.assertEqual(html.count("<div"), html.count("</div>"), f"div balance in {name}")
            self.assertEqual(html.count("<section"), html.count("</section>"), f"section balance in {name}")

    def test_the_tab_says_it_is_experimental_in_both_languages(self):
        """The map is a new, experimental feature (the plugin's docs/memory-map.md): its header says so in the
        reader's language, next to the title, whether the export worked or not."""
        for lang, word in (("en", "experimental"), ("ru", "экспериментально")):
            with self.subTest(lang):
                i18n.set_lang(lang)
                for html in (build.gen_memory_map.view(cfg_for(new_home()), snapshot()),
                             build.gen_memory_map.view(cfg_for(new_home()), None,
                                                       build.gen_memory_map.MapUnavailable("exit", "rc=1", 1))):
                    h1 = re.search(r"<h1>(.*?)</h1>", html[html.index('id="v-mmap"'):]).group(1)
                    self.assertIn('class="exp"', h1)
                    self.assertIn(f">{word}<", h1)
                    self.assertIn(".vh h1 .exp{", html, "the label is drawn as a label, not as plain text")
        i18n.set_lang("en")

    def test_night_records_the_export_left_out_are_said_not_hidden(self):
        """The export leaves out a record of the night's files it cannot read and lists it (SNAP.dreaming.invalid):
        the person sees that something was left out, without its contents."""
        snap = snapshot()
        snap["SNAP"]["dreaming"] = {"read": True, "reason": None, "files": {"proposals": "ok", "report": "ok",
                                                                            "queue": "absent"},
                                    "invalid": [{"file": "proposals", "id": "D-5", "why": "keep"},
                                                {"file": "report", "id": "md_decays[2]", "why": "record"}]}
        about = panel(build.gen_memory_map.view(cfg_for(new_home()), snap), "about")
        self.assertIn("2 records of another shape were left out", about)
        clean = panel(build.gen_memory_map.view(cfg_for(new_home()), snapshot()), "about")
        self.assertNotIn("of another shape", clean)

    def test_a_broken_export_costs_only_this_tab(self):
        bad = {
            "crash": "sys.stderr.write('Traceback: boom'); sys.exit(3)",
            "garbage": "sys.stdout.write('not json at all')",
            "empty output": "pass",
            "empty object": "sys.stdout.write('{}')",
            "unknown format": printing(snapshot(schema_version=99)),
            "wrong shape": printing(snapshot(FACTS={"1": "x"})),
            "a list": "sys.stdout.write('[1, 2]')",
            "half a record": "sys.stdout.write(%r)" % json.dumps(snapshot())[:400],
            "bad bytes": "sys.stdout.buffer.write(b'\\xff\\xfe{')",
            "hangs": "time.sleep(10)",
        }
        for label, code in bad.items():
            with self.subTest(label):
                home = new_home()
                fake_plugin(home, code)
                cfg = cfg_for(home, {"memory_map": {"timeout_s": 2}})
                buf = io.StringIO()
                with redirect_stderr(buf):
                    data, why = build.gen_memory_map.load(cfg)
                self.assertIsNone(data)
                self.assertIsNotNone(why)
                self.assertIn("[section] memory-map failed", buf.getvalue())
                html = build.gen_memory_map.view(cfg, data, why)
                self.assertIn("Memory map unavailable", html)
                self.assertNotIn("mm-pg", html, "no page of the map, so no numbers, on a failed export")
        for label, cfg_extra in {"no plugin folder set": {"memory_map": {"plugin_dir": ""}},
                                 "no memory_map.py": {"memory_map": {"plugin_dir": "nowhere"}},
                                 "no store": {"memory_map": {"store": "missing.db"}}}.items():
            with self.subTest(label):
                home = new_home()
                fake_plugin(home, printing(snapshot()))
                buf = io.StringIO()
                with redirect_stderr(buf):
                    data, why = build.gen_memory_map.load(cfg_for(home, cfg_extra))
                self.assertIsNone(data)
                self.assertIn("[section] memory-map failed", buf.getvalue())
        # and in a real build: the page is written, the other views are there, the tab says why
        home = new_home()
        fake_plugin(home, "sys.exit(1)")
        pages, err = build_pages(home, {"views": {"config_map": False, "memory_map": True},
                                        "memory_map": {"plugin_dir": "plug"}})
        en = pages["index.html"]
        self.assertIn("[section] memory-map failed", err)
        self.assertIn('id="v-cost"', en)
        self.assertIn("Memory map unavailable", en)
        self.assertIn("exit code 1", en)

    def test_memory_text_is_shown_as_text(self):
        """Every string of the snapshot came from a chat: markup in it must not reach the page as markup."""
        s = snapshot()
        f = s["FACTS"][0]
        f.update(text=XSS, cat=IMG, by=XSS, conf=[{"d": "2026-10-21", "by": IMG}])
        f["versions"][2]["text"] = XSS
        f["mergedFrom"] = [{"id": 7, "text": IMG, "d": "2026-10-23", "prop": XSS}]
        s["ENT"][0].update(name=XSS, aliases=[IMG], text_aliases=[XSS])
        s["MERGES"] = [{"from": 7, "into": 1, "d": "2026-10-23", "prop": "D-1", "text": XSS}]
        s["FACTS"].append(dict(f, id=5, status="ended", to="2026-10-25"))
        s["CONFLICTS"] = [{"id": "C1", "a": 1, "b": 5, "score": 0.9, "shared": [3]}]
        s["PENDING"] = [{"kind": "merge", "id": XSS, "keep": 1, "copy": 5, "covered": False, "extra": [IMG],
                         "created": "2026-10-27", "asked": None, "status": "open", "current": True},
                        {"kind": "memory_conflict", "id": "M-1", "fact": 1, "entry": XSS, "fact_numbers": [IMG],
                         "asked": "2026-10-27", "status": "open"},
                        {"kind": "relevant", "id": "R-1", "text": IMG, "last_mention_days": 61,
                         "asked": "2026-10-27", "status": "open"}]
        s["HIDDEN"] = [{"id": 8, "d": "2026-10-01", "why": XSS, "status": "current"}]
        s["FEED"] = [{"d": "2026-10-27", "k": "conf", "f": 1, "by": XSS},
                     {"d": "2026-10-27", "k": "night", "at": "2026-10-27T03:05:00+07:00", "alerts": [XSS],
                      "stats": {XSS: 1}}]
        s["SNAP"].update(store=XSS, tz=IMG)
        home = new_home()
        for lang in ("en", "ru"):
            i18n.set_lang(lang)
            html = build.gen_memory_map.view(cfg_for(home), s)
            self.assertNotIn("<script>alert", html)
            self.assertNotIn("<img src=x", html)
            self.assertIn("&lt;script&gt;alert(&quot;mm&quot;)&lt;/script&gt;", html)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

    def test_shows_what_the_export_decided(self):
        """Trust words, weak basis and categories come from the export as they are: the legacy record at 0.3 that
        the export calls normal and not weak stays so, and the health category is shown."""
        html = build.gen_memory_map.view(cfg_for(new_home()), snapshot())
        legacy = panel(html, "f2")
        self.assertIn("normal trust", legacy)
        self.assertNotIn("weak trust", legacy, "the 0.3 the export calls normal is not re-judged by the number")
        self.assertNotIn("mm-notes", legacy, "no reason for doubt is listed that the export did not name")
        self.assertNotIn("Worth a look", panel(html, "pending"), "nothing is called weak that the export did not")
        self.assertIn("1 fact was written before memory recorded who said it", panel(html, "about"))
        self.assertIn(">health<", html)
        self.assertIn("Varya is allergic to peanuts.", html)
        # a corrected version and a hidden one show no text; the current one does
        fact = panel(html, "f1")
        self.assertIn("The text of a corrected mistake is not shown", fact)
        self.assertIn("Hidden by the safety screen.", fact)
        # forgotten: the number and the date, nothing else
        removed = panel(html, "week")
        self.assertIn("№9", removed)

    def test_the_exporter_gets_the_configured_store_and_zone(self):
        home = new_home()
        seen = home / "argv.json"
        fake_plugin(home, "json.dump(sys.argv[1:], open(%r, 'w'))\n" % str(seen) + printing(snapshot()))
        data, why = build.gen_memory_map.load(cfg_for(home))
        self.assertIsNone(why)
        self.assertEqual(data["SNAP"]["store"], "memory_store.db")
        argv = json.loads(seen.read_text())
        self.assertEqual(argv[argv.index("--store") + 1], str(home / "memory_store.db"))
        self.assertEqual(argv[argv.index("--tz") + 1], "+07:00")
        self.assertIn("--json", argv)
        self.assertEqual(argv[argv.index("--hermes-home") + 1], str(home))
        build.gen_memory_map.load(cfg_for(home, {"memory_map": {"dreaming": False},
                                                 "timezone": {"offset_hours": -3}}))
        argv = json.loads(seen.read_text())
        self.assertNotIn("--hermes-home", argv, "the nightly review is not read when it is turned off")
        self.assertEqual(argv[argv.index("--tz") + 1], "-03:00")


    def test_the_exporter_is_given_the_agents_search_settings(self):
        """Which side of a contradiction the agent leans on depends on the plugin's search settings (trust floor,
        decay): the exporter gets the agent's config.yaml when there is one, and nothing when there is none (the
        plugin then runs on its defaults, and so does the export)."""
        home = new_home()
        seen = home / "argv.json"
        fake_plugin(home, "json.dump(sys.argv[1:], open(%r, 'w'))\n" % str(seen) + printing(snapshot()))
        build.gen_memory_map.load(cfg_for(home))
        self.assertNotIn("--config", json.loads(seen.read_text()))
        (home / "config.yaml").write_text("plugins: {}\n", encoding="utf-8")
        build.gen_memory_map.load(cfg_for(home))
        argv = json.loads(seen.read_text())
        self.assertEqual(argv[argv.index("--config") + 1], str(home / "config.yaml"))


def rich_snapshot() -> dict:
    """Every page has something: weak facts, names in question, a week of events, everything removed four ways,
    the night's questions, contradictions with and without an answer about the order."""
    s = snapshot()
    base = s["FACTS"][0]

    def fact(fid, text, **kw):
        return dict(base, **dict({"id": fid, "text": text, "versions": [], "conf": []}, **kw))

    s["FACTS"] = [
        fact(1, "Varya swims on Tuesdays.", rec="2026-09-10", weak=[], trust=0.7, trust_level="strong"),
        fact(2, "Varya swims on Wednesdays.", rec="2026-10-25", weak=["low_trust"], trust=0.25,
             trust_level="weak"),
        fact(3, "Alena does not eat dairy.", rec="2026-08-01", weak=["unconfirmed_inference"], ents=[4]),
        fact(4, "Alena asked for cottage cheese.", rec="2026-10-26", weak=[], ents=[4]),
        fact(6, "Dmitry wakes at 7.", rec="2026-10-01", weak=["no_source"], ents=[]),
        fact(7, "Dmitry wakes at 6.", rec="2026-10-02", weak=[], ents=[]),
        fact(5, "Varya went to the Sunshine kindergarten.", status="ended", to="2026-08-31", weak=[]),
    ]
    s["ENT"] = [dict(s["ENT"][0], id=3, name="Varya", type="person", type_by="relative_or_role", type_fact=1),
                dict(s["ENT"][0], id=4, name="Olga Petrovna", standing="provisional", type=None),
                dict(s["ENT"][0], id=5, name="Swimming", standing="provisional", type=None)]
    s["CONFLICTS"] = [
        {"id": "C1", "a": 1, "b": 2, "score": 0.8, "shared": [3], "since": "2026-10-25",
         "differ": {"a": ["tuesdays"], "b": ["wednesdays"], "negation": False},
         "relies": {"on": 1, "why": "weight", "sides": {"1": {"trust": 0.7, "found": True, "decay": None},
                                                        "2": {"trust": 0.4, "found": True, "decay": None}}}},
        {"id": "C2", "a": 3, "b": 4, "score": 0.6, "shared": [4], "since": "2026-10-26",
         "differ": {"a": ["dairy"], "b": ["cottage", "cheese"], "negation": True},
         "relies": {"on": None, "why": "tie", "sides": {}}},
        {"id": "C3", "a": 6, "b": 7, "score": 0.5, "shared": []},   # an exporter from before "relies"
    ]
    s["PENDING"] = ([{"kind": "conflict", "id": c["id"], "a": c["a"], "b": c["b"], "status": "open"}
                     for c in s["CONFLICTS"]]
                    + [{"kind": "merge", "id": "D-4", "keep": 1, "copy": 2, "covered": True, "extra": [],
                        "created": "2026-10-26", "asked": None, "status": "open", "current": True},
                       {"kind": "memory_conflict", "id": "M-1", "fact": 1, "entry": "Swims on Fridays.",
                        "asked": "2026-10-27", "status": "open"},
                       {"kind": "relevant", "id": "R-7", "text": "Water the flowers.", "last_mention_days": 61,
                        "asked": "2026-10-27", "status": "open"},
                       {"kind": "queue", "id": "Q", "records": 1, "writes": 2, "unreadable": 0,
                        "oldest": "2026-10-20", "status": "open"}])
    s["FEED"] = [{"d": "2026-10-27", "k": "new", "f": 4},
                 {"d": "2026-10-27", "k": "night", "at": "2026-10-27T03:05:00+07:00", "alerts": [], "stats": {}},
                 {"d": "2026-10-26", "k": "conf", "f": 1, "by": "Alena"},
                 {"d": "2026-10-25", "k": "new", "f": 2}]
    s["TOMBS"] = [{"id": 9, "d": "2026-10-25"}]
    s["MERGES"] = [{"from": 8, "into": 1, "d": "2026-10-23", "prop": "D-2", "text": "Varya swims."}]
    s["HIDDEN"] = [{"id": 10, "d": "2026-10-01", "why": "credential", "status": "current"}]
    return s


def badge(html: str, key: str) -> int:
    m = re.search(r'<a href="#mmap/%s" data-pg="%s"[^>]*>[^<]*(?:<b[^>]*>(\d+)</b>)?</a>' % (key, key), html)
    assert m, "no nav link " + key
    return int(m.group(1) or 0)


def visible(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html)


class MemoryMapPagesTests(unittest.TestCase):
    """What a person reads on the pages of the tab."""

    def setUp(self):
        i18n.set_lang("en")
        self.html = build.gen_memory_map.view(cfg_for(new_home()), rich_snapshot())

    def tearDown(self):
        i18n.set_lang("en")

    def test_the_number_on_the_button_is_the_number_of_questions_behind_it(self):
        """The person comes for «what do you need from me»: the button, the first page and the page it leads to
        count the same questions."""
        page = panel(self.html, "pending")
        cards = page.count('<section class="mm-fk">')
        self.assertEqual(cards, 6, "a merge that is also a contradiction, two more contradictions, long-term memory, "
                                   "still relevant, the queue")
        self.assertEqual(badge(self.html, "pending"), cards)
        self.assertIn("6 questions for you", visible(panel(self.html, "home")))

    def test_the_first_page_is_the_memory_itself(self):
        """Every fact the agent can still find is on the first page as a sentence, the ones with no name too; a fact
        search no longer finds is apart from them, under words that say so; a closed one is not there."""
        home = panel(self.html, "home")
        living, gone = home.split('id="mm-dim"')
        for text in ("Varya swims on Tuesdays.", "Alena does not eat dairy.", "Alena asked for cottage cheese.",
                     "Dmitry wakes at 7.", "Dmitry wakes at 6."):
            self.assertIn(text, visible(living))
        timeline = living[living.index('class="mm-tm"'):]
        self.assertNotIn("Varya swims on Wednesdays.", visible(timeline.split("</section>", 1)[1]),
                         "№2 is below the search floor: only the question above may quote it")
        self.assertIn("Varya swims on Wednesdays.", visible(gone))
        self.assertIn("no longer finds", visible(gone))
        self.assertNotIn("Sunshine kindergarten", visible(home), "closed: not what the agent remembers now")

    def test_a_fact_says_how_often_it_came_up(self):
        s = rich_snapshot()
        s["FACTS"][0]["recalls"], s["FACTS"][3]["recalls"] = 31, 0
        home = panel(build.gen_memory_map.view(cfg_for(new_home()), s), "home")
        item = {m.group(1): visible(m.group(2)) for m in re.finditer(r'<li[^>]* data-f="(\d+)">(.*?)</li>', home, re.S)}
        self.assertIn("came up 31 times", item["1"])
        self.assertIn("never came up", item["4"])

    def test_a_quiet_memory_is_not_a_stale_page(self):
        """Two dates side by side: the page was built now, the last new fact came earlier. A fact whose wording
        changed yesterday is a change, not a new fact."""
        s = rich_snapshot()
        for f in s["FACTS"]:
            f["first"] = "2026-08-01"
        s["FACTS"][3]["first"] = "2026-10-13"      # recorded again on 26.10, first heard on 13.10
        i18n.set_lang("en")
        html = build.gen_memory_map.view(cfg_for(new_home()), s)
        top = visible(re.search(r'<div class="vh">.*?</div>', html, re.S).group(0) + panel(html, "home"))
        self.assertIn("28 October at 03:14", top, "when the page was built")
        self.assertRegex(top, r"last new fact came on\s+13 October")
        self.assertIn("15 days before", top)
        self.assertRegex(top, r"last change on\s+26 October")
        i18n.set_lang("ru")
        ru = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "home"))
        self.assertIn("13 октября", ru)

    def test_a_store_with_no_dates_or_no_facts_still_draws(self):
        s = rich_snapshot()
        for f in s["FACTS"]:
            f.update(rec=None, first=None, recalls=None)
        home = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "home"))
        self.assertIn("Varya swims on Tuesdays.", home)
        self.assertIn("No date", home)
        empty = snapshot(FACTS=[], ENT=[], FEED=[])
        self.assertIn("No facts in this store yet.",
                      visible(panel(build.gen_memory_map.view(cfg_for(new_home()), empty), "home")))

    def test_the_month_bars_count_what_was_recorded(self):
        """One bar per month of the last year, as high as the facts recorded in it; older facts are said in words."""
        s = rich_snapshot()
        s["FACTS"][4]["rec"] = "2024-02-02"
        home = panel(build.gen_memory_map.view(cfg_for(new_home()), s), "home")
        got = re.findall(r'<div class="mm-br[^"]*" data-m="([\d-]+)" data-n="(\d+)"', home)
        self.assertEqual(len(got), 12)
        self.assertEqual((got[0][0], got[-1][0]), ("2025-11", "2026-10"))
        self.assertEqual({m: n for m, n in got if n != "0"}, {"2026-08": "1", "2026-09": "1", "2026-10": "3"})
        self.assertIn("1 more is older", visible(home))

    def test_the_map_says_it_is_not_the_whole_memory(self):
        for lang, words in (("en", "one memory store"), ("ru", "одно хранилище")):
            i18n.set_lang(lang)
            html = build.gen_memory_map.view(cfg_for(new_home()), rich_snapshot())
            self.assertIn(words, visible(panel(html, "home")))

    def test_a_question_quotes_what_it_is_about(self):
        """«Facts №4 and №5 say different things» asked the person to go and look: the texts of both sides and the
        answer to send are in the question itself, and the first page quotes them too."""
        page, home = visible(panel(self.html, "pending")), visible(panel(self.html, "home"))
        for text in ("Varya swims on Tuesdays.", "Varya swims on Wednesdays.", "Swims on Fridays.", "Water the flowers."):
            self.assertIn(text, page)
        self.assertIn("Varya swims on Wednesdays.", home.split("Gone quiet")[0])
        self.assertIn("yes D-4", page)
        self.assertIn("/memory pending", page)

    def test_two_records_of_one_thing_are_not_called_a_quarrel(self):
        """The contradiction check also pairs two wordings of one thing: when the export itself marks one as the
        other's near-duplicate, the question says «almost the same», not «two facts disagree»."""
        s = rich_snapshot()
        s["FACTS"][1].update(weak=["near_duplicate"], dup_of=1)
        s["CONFLICTS"], s["PENDING"] = s["CONFLICTS"][:1], []
        page = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "pending"))
        self.assertIn("Almost the same", page)
        self.assertNotIn("Two facts disagree", page)

    def card(self, html: str, words: str) -> str:
        """The question on the «needed from you» page that has *words* in it, as a person reads it."""
        found = [visible(x.split("</section>")[0]) for x in panel(html, "pending").split('<section class="mm-fk">')[1:]]
        found = [x for x in found if words in x]
        self.assertEqual(len(found), 1, "one question with «%s»" % words)
        return found[0]

    def test_one_pair_of_facts_is_one_question(self):
        """The night proposes to merge №1 and №2, the contradiction check pairs them too. Two questions about one
        pair, each with its own answers, left the person guessing which to answer: it is one, with both ways out."""
        card = self.card(self.html, "Varya swims on Wednesdays.")
        self.assertIn("yes D-4", card)
        self.assertIn("fact №2 is outdated", card, "the pair may differ in earnest: Tuesdays or Wednesdays")
        self.assertIn("wednesdays", card, "what differs is still said")
        self.assertNotIn("Disagrees with", visible(panel(self.html, "f1")), "the fact's page names the same one question")

    def test_a_merge_question_says_what_each_answer_does(self):
        """Asked or not yet, since when, that the copy adds nothing, and that «different» settles it for good."""
        card = self.card(self.html, "yes D-4")
        self.assertIn("26 October", card)
        self.assertIn("not asked yet", card)
        self.assertIn("will not be asked again", card)
        self.assertIn("nothing of its own", card)

    def test_every_question_says_what_to_write(self):
        for part in panel(self.html, "pending").split('<section class="mm-fk">')[1:]:
            self.assertRegex(part.split("</section>")[0], r'<div class="mm-say">.*?<code>\S', visible(part)[:80])

    def test_a_question_says_since_when(self):
        self.assertIn("26 October", self.card(self.html, "Alena does not eat dairy.").split("Write in the chat")[0]
                      .split("Recorded earlier")[0], "both facts stand side by side since then")
        s = rich_snapshot()
        s["ENT"][1].update(since="2026-08-03", stale=True)
        page = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "pending"))
        names = page[page.index("Names taken from one fact"):]
        self.assertIn("3 August", names)
        self.assertEqual(names.count("60+ days"), 1, "only the name that waited that long")

    def test_facts_without_a_name_open_as_a_list(self):
        """«Without a name: 2» promises those two facts: a press opens them, not a picture with nothing chosen."""
        m = re.search(r'<a class="mm-nm none" href="#mmap/([\w/-]+)">.*?<b>(\d+)</b>', panel(self.html, "home"))
        page = panel(self.html, m.group(1))
        self.assertEqual(sorted(re.findall(r'data-f="(\d+)"', page)), ["6", "7"])
        self.assertEqual(m.group(2), "2")

    def test_one_fact_is_spoken_of_as_one(self):
        """The heading of a list and the note on one fact are different sentences: in Russian the number shows."""
        s = rich_snapshot()
        s["FACTS"][3]["weak"] = ["never_recalled"]
        i18n.set_lang("ru")
        html = build.gen_memory_map.view(cfg_for(new_home()), s)
        self.assertIn("Не пригодился", visible(panel(html, "f4")))
        self.assertIn("Не пригодились", visible(panel(html, "pending")))

    def test_the_search_floor_is_the_configured_one(self):
        s = rich_snapshot()
        for floor, said in ((0.5, "below 0.5"), (None, "too low")):
            s["SNAP"]["ranking"] = {"min_trust": floor}
            page = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "f2"))
            self.assertIn(said, page)
            self.assertNotIn("0.3", page)

    def test_a_question_shows_only_a_number_the_chat_takes(self):
        """D-4 is what the person answers in the chat («yes D-4»); C1, M-1, R-7 are the export's own counters that
        no command takes, so they are not shown anywhere."""
        text = visible(self.html)
        self.assertIn("D-4", text)
        for internal in ("C1", "C2", "M-1", "R-7"):
            self.assertIsNone(re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(internal), text), internal)

    def test_every_name_is_on_the_first_page_without_a_bucket_for_the_undetermined(self):
        """Most names come untyped: a «not determined» section held nearly all of them. The first page lists every
        name with its number of facts; whether it is a person is said on its card, only when the export knows."""
        s = rich_snapshot()
        s["ENT"].append(dict(s["ENT"][0], id=6, name="Lyceum No. 3", type="topic", type_by="digit"))
        s["FACTS"][4]["ents"] = [6]
        html = build.gen_memory_map.view(cfg_for(new_home()), s)
        home = panel(html, "home")
        names = dict(re.findall(r'<a class="mm-nm" href="#mmap/e(\d+)">.*?<b>(\d+)</b>', home))
        self.assertEqual(names, {"3": "1", "4": "2", "5": "0", "6": "1"}, "facts search still finds")
        self.assertNotIn("ot determined", visible(html))
        self.assertIn("person", visible(panel(html, "e3")))
        self.assertIn("topic", visible(panel(html, "e6")))
        self.assertNotIn("person:", visible(panel(html, "e4")), "an undetermined name is not called a person")

    def test_a_name_card_has_its_facts_and_a_way_to_answer(self):
        card = panel(self.html, "e3")
        self.assertIn("Varya swims on Tuesdays.", visible(card))
        self.assertIn("Varya went to the Sunshine kindergarten.", visible(card), "what no longer holds is there, below")
        self.assertIn('href="#mmap/graph/e3"', card)
        guessed = visible(panel(self.html, "e4"))
        self.assertIn("Olga Petrovna is not a name", guessed, "a name taken from one fact can be taken back")

    def test_a_contradiction_shows_what_the_agent_leans_on_now(self):
        s = rich_snapshot()
        s["PENDING"] = [p for p in s["PENDING"] if p["kind"] != "merge"]   # №1 and №2 only disagree here
        page = panel(build.gen_memory_map.view(cfg_for(new_home()), s), "pending")
        cards = page.split('<section class="mm-fk">')[1:4]
        first = visible(cards[0])
        # №1 was recorded earlier but is trusted more: it is what search puts first, on the left
        self.assertLess(first.index("Leans on now"), first.index("№1"))
        self.assertLess(first.index("№1"), first.index("Disagrees"))
        self.assertLess(first.index("Disagrees"), first.index("№2"))
        self.assertIn("0.70", first)
        self.assertIn("0.40", first)
        self.assertIn("tuesdays", first)
        self.assertIn("wednesdays", first)
        # no answer about the order: earlier / later, and why it is not said
        second = visible(cards[1])
        self.assertNotIn("Leans on now", second)
        self.assertIn("Recorded earlier", second)
        self.assertIn("depends on the question", second)
        self.assertIn("negation", second)
        third = visible(cards[2])
        self.assertIn("Recorded earlier", third)

    def test_version_bars_run_from_record_to_replacement(self):
        s = rich_snapshot()

        def v(seq, st, rec, closed, text):
            return {"seq": seq, "status": st, "text": text, "from": None, "to": None, "to_exact": True, "rec": rec,
                    "closed": closed, "origin": "said", "via": "tool"}

        s["FACTS"][0]["versions"] = [v(1, "corrected", "2026-08-01", "2026-08-02", None),
                                     v(2, "changed", "2026-08-02", "2026-09-10", "Varya swims on Mondays."),
                                     v(3, "current", "2026-09-10", None, "Varya swims on Tuesdays.")]
        s["FACTS"][-1]["versions"] = [v(1, "ended", "2026-06-01", "2026-08-31", "Varya went to the kindergarten.")]
        html = build.gen_memory_map.view(cfg_for(new_home()), s)

        def bars(fid):
            page = panel(html, "f%d" % fid)
            self.assertIn('class="mm-tl"', page)
            return [(m.group(1), float(m.group(2)), float(m.group(3)), m.group(4)) for m in re.finditer(
                r'<div class="mm-bar ([\w ]+)" style="left:([\d.]+)%;width:([\d.]+)%"[^>]*>(.*?)</div>', page)]

        b = bars(1)
        self.assertEqual([x[0].split()[0] for x in b], ["corrected", "changed", "current"])
        self.assertNotIn("Mondays", b[0][3], "a corrected version shows no text")
        self.assertLess(b[0][1], b[1][1])
        self.assertLess(b[1][1], b[2][1])
        self.assertAlmostEqual(b[2][1] + b[2][2], 100, delta=0.2, msg="the current version runs to the snapshot")
        self.assertAlmostEqual(b[1][1] + b[1][2], b[2][1], delta=0.2, msg="a version ends where the next begins")
        ended = bars(5)
        self.assertLess(ended[0][1] + ended[0][2], 90, "a closed fact's bar stops where it was closed")

    def graph(self, s: dict) -> tuple[dict, dict]:
        """(hubs, facts) the connections page is drawn from: id -> attributes with the text."""
        page = panel(build.gen_memory_map.view(cfg_for(new_home()), s), "graph")
        out = []
        for cls in ("mm-gh", "mm-gl"):
            body = re.search(r'<ul class="%s"[^>]*>(.*?)</ul>' % cls, page, re.S).group(1)
            rows = {}
            for attrs, inner in re.findall(r"<li([^>]*)>(.*?)</li>", body, re.S):
                a = dict(re.findall(r'data-(\w+)="([^"]*)"', attrs))
                rows[a["n"]] = dict(a, text=visible(inner))
            out.append(rows)
        return out[0], out[1]

    def test_the_graph_ties_facts_to_their_names_and_to_each_other(self):
        hubs, facts = self.graph(rich_snapshot())
        self.assertEqual(set(facts), {"f1", "f2", "f3", "f4", "f6", "f7"}, "every fact in force, none that is closed")
        self.assertEqual(facts["f1"]["l"], "e3")
        self.assertEqual(facts["f1"]["x"], "f2", "a contradiction is a line between the two facts")
        self.assertEqual(facts["f1"]["r"], "f2", "so is a proposed merge")
        self.assertEqual(facts["f2"]["x"], "", "a line is drawn once")
        self.assertIn("dim", facts["f2"]["s"].split(), "search no longer finds it")
        self.assertIn("Varya swims on Tuesdays.", facts["f1"]["text"])
        self.assertEqual(hubs["e3"]["k"], "name")
        self.assertNotIn("e5", hubs, "a name with no fact in force has nothing to be tied to")
        # facts with no name are not lost: they gather round their kind, which is not a name
        group = facts["f6"]["l"]
        self.assertEqual(facts["f7"]["l"], group)
        self.assertEqual(hubs[group]["k"], "group")

    def test_a_large_store_draws_a_part_of_the_graph_and_says_so(self):
        s = rich_snapshot()
        base = s["FACTS"][0]
        s["ENT"] = [dict(s["ENT"][0], id=i, name="N%d" % i) for i in range(1000, 1200)]
        s["FACTS"] = [dict(base, id=k, ents=[1000 + k % 200], rec="2026-09-01") for k in range(1, 900)]
        s["CONFLICTS"], s["PENDING"], s["FEED"], s["MERGES"] = [], [], [], []
        hubs, facts = self.graph(s)
        self.assertLessEqual(len(hubs), 60)
        self.assertLessEqual(len(facts), 400)
        for f in facts.values():
            self.assertTrue(set(f["l"].split()) <= set(hubs) and f["l"], "a fact is tied to a name that is drawn")
        page = visible(panel(build.gen_memory_map.view(cfg_for(new_home()), s), "graph"))
        self.assertIn("%d of 899 facts" % len(facts), page)

    def test_a_card_offers_the_connections_only_when_they_are_drawn(self):
        """Over the drawing's limits most names are not on it: their button led to a picture with nothing chosen."""
        s = rich_snapshot()
        base = s["FACTS"][0]
        s["ENT"] = [dict(s["ENT"][0], id=i, name="N%d" % i) for i in range(1000, 1200)]
        s["FACTS"] = [dict(base, id=k, ents=[1000 + k % 200], rec="2026-09-01") for k in range(1, 900)]
        s["CONFLICTS"], s["PENDING"], s["FEED"], s["MERGES"] = [], [], [], []
        hubs, facts = self.graph(s)
        html = build.gen_memory_map.view(cfg_for(new_home()), s)
        offered = set(re.findall(r'<a class="mm-btn" href="#mmap/graph/(\w+)"', html))
        self.assertEqual(offered, set(hubs) | set(facts))

    def test_the_graph_shows_stored_text_as_text(self):
        s = rich_snapshot()
        s["FACTS"][0]["text"], s["ENT"][0]["name"], s["FACTS"][4]["cat"] = XSS, IMG, IMG
        page = panel(build.gen_memory_map.view(cfg_for(new_home()), s), "graph")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<img src=x", page)
        self.assertNotIn("innerHTML", build.gen_memory_map.script(), "the script puts stored text in as text")


if __name__ == "__main__":
    unittest.main()


class MemoryMapLimitTests(unittest.TestCase):
    """A store over the export's size limit (plugin 0.25.0+): the map says how much it shows, in both languages, so a
    person does not read a cut map as the whole memory. Under the limit, or from an older plugin, nothing is said."""

    def render(self, limits, lang="en"):
        snap = snapshot()
        if limits is not None:
            snap["SNAP"]["limits"] = limits
        i18n.set_lang(lang)
        try:
            return build.gen_memory_map.view(cfg_for(new_home()), snap, None)
        finally:
            i18n.set_lang("en")

    def test_a_cut_map_says_how_much_it_shows(self):
        cut = {"facts": {"max": 2, "total": 1500, "shown": 2}, "entities": {"max": 300, "total": 1, "shown": 1}}
        en = self.render(cut)
        self.assertIn("2 of 1500 facts", panel(en, "home"))
        self.assertIn("2 of 1500 facts", panel(en, "about"))
        self.assertNotIn("names", visible(panel(en, "home")).split("size limit")[1].split(".")[0])
        ru = self.render(cut, "ru")
        self.assertIn("2 из 1500 фактов", panel(ru, "home"))

    def test_a_cut_map_is_not_called_the_whole_memory(self):
        """«The agent remembers 2 facts» over a store of 1500 is false: a cut map counts what is on the map."""
        cut = {"facts": {"max": 2, "total": 1500, "shown": 2}}
        for lang, false, true in (("en", "The agent remembers", "2 facts on the map"),
                                  ("ru", "Агент помнит", "На карте 2 факта")):
            top = re.search(r'<h2 class="mm-h1">(.*?)</h2>', panel(self.render(cut, lang), "home")).group(1)
            self.assertNotIn(false, top)
            self.assertIn(true, top)
            self.assertIn(false, panel(self.render(None, lang), "home"), "a whole map does say it")

    def test_a_whole_map_or_an_older_plugin_says_nothing(self):
        whole = {"facts": {"max": 1000, "total": 2, "shown": 2}, "entities": {"max": 300, "total": 1, "shown": 1}}
        for limits in (whole, None, {"facts": "garbage"}):
            with self.subTest(limits=limits):
                self.assertNotIn("size limit", self.render(limits))

    def test_a_contradiction_with_a_side_cut_by_the_limit_is_still_shown(self):
        """The tab's button counts every contradiction: each one has a card, a side the limit cut shows its number."""
        snap = snapshot(CONFLICTS=[{"id": "C-1", "a": 1, "b": 77, "shared": [3], "relies": {"on": None, "why": "tie"}}])
        snap["SNAP"]["limits"] = {"facts": {"max": 2, "total": 900, "shown": 2}}
        html = build.gen_memory_map.view(cfg_for(new_home()), snap, None)
        page = panel(html, "pending")
        self.assertEqual(page.count('<section class="mm-fk">'), 1)
        self.assertIn("№77", visible(page))
        self.assertIn("size limit", visible(page))


class ExporterFailureLogTests(unittest.TestCase):
    """A failed export's log line names a kind the dashboard knows, never a line or value the exporter printed."""

    def test_an_error_line_shaped_like_an_error_name_is_not_logged(self):
        home = new_home()
        fake_plugin(home, "sys.stderr.write(%r); sys.exit(1)" % "Traceback\nValueError: x\nMyPrivateStoredSecretError\n")
        buf = io.StringIO()
        with redirect_stderr(buf):
            build.gen_memory_map.load(cfg_for(home))
        self.assertNotIn("MyPrivateStoredSecret", buf.getvalue())

    def test_an_unknown_schema_value_is_not_logged(self):
        home = new_home()
        fake_plugin(home, printing(snapshot(schema_version="Пароль hunter2")))
        buf = io.StringIO()
        with redirect_stderr(buf):
            data, why = build.gen_memory_map.load(cfg_for(home))
        self.assertIsNone(data)
        self.assertNotIn("hunter2", buf.getvalue())
        self.assertIn("memory-map failed", buf.getvalue())
