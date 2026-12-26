"""The memory map inside Hermes: a tab of its own that is there by itself when there is something to show.

What the owner asked for: the facts the agent keeps, in a section of their own, without a setting to find first. And what has to
stay true: the build starts no file of another plugin, only the command `hermes`; no memory, an older plugin or a failed
answer leave no tab and no empty box; however much the agent remembers, the page fits the frame of Hermes.
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import hermes_words as hw  # noqa: E402
import make_demo  # noqa: E402
import test_memory_map as mmap  # noqa: E402
from hermes_dashboard import build, gen_memory_map, i18n  # noqa: E402
from test_plugin_mode import Case  # noqa: E402

LONGEST = 2 * 1024 * 1024       # plugin/desktop/plugin.js


def asks(most: int) -> str:
    return f"holographic map --json --tz=+07:00 --max-facts {most}"


def unstyled(html: str) -> str:
    """Without the style sheet: a rule for a box that is not there draws nothing."""
    return re.sub(r"<style>.*?</style>", "", html, flags=re.S)


class Inside(Case):
    def setUp(self):
        super().setUp()
        self.data.mkdir(parents=True)
        self.settings()
        (self.home / "config.yaml").write_text("memory:\n  provider: holographic\n", encoding="utf-8")
        (self.home / "memory_store.db").write_bytes(b"")

    def settings(self, **more):
        (self.data / "dashboard.json").write_text(json.dumps({"timezone": {"offset_hours": 7}, **more}), encoding="utf-8")

    def pages(self, answers: dict) -> dict:
        """The pages of a build whose `hermes` knows these answers: arguments -> (exit code, stdout, stderr)."""
        cli = hw.install(self.home, answers)
        self.log = io.StringIO()
        with mock.patch.dict(os.environ, {"HERMES_DASHBOARD_HERMES_CLI": str(cli)}), contextlib.redirect_stderr(self.log):
            return self.build()

    def asked(self) -> list[str]:
        return [json.loads(p.read_text(encoding="utf-8"))[0] for p in self.home.glob("asked-*.json")]

    def section(self, html: str, key: str) -> str:
        return re.search(rf'<section class="view" id="v-{key}">.*?</section>\s*(?=<section class="view")', html, re.S).group(0)

    def tabs(self, html: str) -> list:
        """What the page tells Hermes to draw above the frame."""
        return json.loads(re.search(r"var page = (\{.*?\});\n", html).group(1))["tabs"]


class TheMap(Inside):
    def test_it_has_a_tab_of_its_own_by_itself(self):
        pages = self.pages({asks(400): (0, json.dumps(mmap.snapshot()), "")})
        for name, title in (("index.html", "Memory map"), ("index.ru.html", "Карта памяти"), ("index.zh.html", "记忆地图")):
            tabs, memory = self.tabs(pages[name]), self.section(pages[name], "mem")
            self.assertEqual([key for key, _label in tabs], ["over", "cost", "mem", "mmap", "cron", "cfg", "connectors"])
            self.assertEqual(dict(tabs)["mmap"], title)
            self.assertIn("Varya is in class 2B.", self.section(pages[name], "mmap"))
            self.assertNotIn("Varya is in class 2B.", memory, "not in two places")
            self.assertIn('href="#mmap"', memory, "the way there from Memory")
            self.assertNotIn("<h1", pages[name], "the title is the tab")

    def test_only_the_command_of_hermes_is_started(self):
        """A plugin that runs the files of others is one a reviewer cannot vouch for."""
        for folder in ("holographic", "hermes-memory-store"):
            (self.home / "plugins" / folder).mkdir(parents=True)
            (self.home / "plugins" / folder / "memory_map.py").write_text(
                "import os, pathlib\npathlib.Path(os.environ['HERMES_HOME'], 'ran').touch()\n", encoding="utf-8")
        self.settings(memory_map={"plugin_dir": "plugins/holographic", "python": sys.executable})
        self.assertNotIn('id="v-mmap"', self.pages({})["index.html"])
        self.assertFalse((self.home / "ran").exists())
        self.assertIn(asks(400), self.asked())

    def test_nothing_to_show_leaves_no_empty_box(self):
        nothing = mmap.snapshot(FACTS=[], ENT=[], FEED=[], TOMBS=[])
        for what, answer in {
            "a new memory": (0, json.dumps(nothing), ""),
            "a plugin without the command": (2, "", "hermes: error: argument command: invalid choice: 'holographic'\n"),
            "not JSON": (0, "Welcome to Hermes", ""),
            "another format": (0, json.dumps(mmap.snapshot(schema_version=9)), ""),
            "a crash that quotes a fact": (1, "", "ValueError: Varya is allergic to peanuts.\n"),
        }.items():
            with self.subTest(what):
                pages = self.pages({asks(400): answer})
                for name in ("index.html", "index.ru.html", "index.zh.html"):
                    self.assertNotIn("mmap", unstyled(pages[name]), "no tab, no box, no link, no script")
                self.assertNotIn("unavailable", self.section(pages["index.html"], "mem"))
                self.assertNotIn("peanuts", self.log.getvalue())

    def test_nobody_is_asked_when_there_is_no_such_memory(self):
        for what, yaml in {"another provider": "memory:\n  provider: mem0\n", "none": "model: x\n",
                           "a store for every chat": "memory:\n  provider: holographic\nplugins:\n  hermes-memory-store:\n    scope: chat\n"}.items():
            with self.subTest(what):
                (self.home / "config.yaml").write_text(yaml, encoding="utf-8")
                self.pages({asks(400): (0, json.dumps(mmap.snapshot()), "")})
                self.assertNotIn(asks(400), self.asked())
        (self.home / "config.yaml").write_text("memory:\n  provider: holographic\n", encoding="utf-8")
        (self.home / "memory_store.db").unlink()
        self.pages({})
        self.assertNotIn(asks(400), self.asked())

    def test_the_owner_can_switch_it_off(self):
        self.settings(views={"memory_map": False})
        self.assertNotIn("mmap", unstyled(self.pages({asks(400): (0, json.dumps(mmap.snapshot()), "")})["index.html"]))
        self.assertNotIn(asks(400), self.asked())

    def test_what_is_forgotten_is_forgotten_in_every_language(self):
        """A build makes the pages of one language. Those of another, made before, kept the text of a forgotten fact on the disk, and
        Hermes showed them first after a change of the language."""
        fact, folder = "Varya is in class 2B.", self.data / "pages"
        remembers, forgot = mmap.snapshot(), mmap.snapshot()
        forgot["FACTS"] = [one for one in forgot["FACTS"] if one["text"] != fact]

        def built(lang, snap):
            with mock.patch.object(gen_memory_map, "_ask_hermes", return_value=json.dumps(snap)), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(build.main(["--embedded", str(self.data), "--lang", lang]), 0)
            return {p.name for p in folder.glob("*.html") if fact in p.read_text(encoding="utf-8")}
        for why, snap, views in (("the agent forgot it", forgot, {}), ("the owner switched the map off", remembers, {"memory_map": False})):
            for before, now in (("ru", "en"), ("en", "ru")):
                with self.subTest(why, now=now):
                    self.settings()
                    self.assertIn("index.html" if before == "en" else f"index.{before}.html", built(before, remembers), "the page has the fact")
                    self.settings(views=views)
                    self.assertEqual(built(now, snap), set())
                    suffix = "" if now == "en" else "." + now
                    self.assertEqual({p.name for p in folder.glob("*.html")}, {f"index{suffix}.html", f"connectors{suffix}.html"})

    def test_a_build_that_gives_no_page_takes_none_away(self):
        self.pages({})
        before = {p.name for p in (self.data / "pages").glob("*.html")}
        with mock.patch.object(build.render, "head", side_effect=ValueError("broken")), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(ValueError):
            build.main(["--embedded", str(self.data), "--lang", "ru"])
        self.assertEqual({p.name for p in (self.data / "pages").glob("*.html")}, before)

    def test_memory_text_is_text_and_the_script_has_the_word_of_the_build(self):
        snap = mmap.snapshot()
        snap["FACTS"][0]["text"] = mmap.XSS
        html = self.pages({asks(400): (0, json.dumps(snap), "")})["index.html"]
        self.assertNotIn(mmap.XSS, html)
        word = re.search(r"script-src 'nonce-([\w-]+)'", html).group(1)
        self.assertEqual(set(re.findall(r"<script[^>]*>", html)), {f'<script nonce="{word}">'})
        self.assertNotRegex(html, r"<[^>]+\son\w+=")

    def test_the_page_fits_the_frame_however_much_is_remembered(self):
        """Past the limit the frame stays blank. A thousand facts of a talkative agent: fewer are drawn, and the page says how many."""
        def snap(most):
            facts = [dict(mmap.snapshot()["FACTS"][0], id=n, text=f"Fact {n}: " + "a long story about the summer house " * 12) for n in range(1, most + 1)]
            data = mmap.snapshot(FACTS=facts)
            data["SNAP"]["limits"] = {"facts": {"max": most, "total": 1000, "shown": most}}
            return json.dumps(data)
        with mock.patch.object(gen_memory_map, "_ask_hermes", side_effect=lambda cfg, most: snap(most)) as asked:
            pages = self.pages({})
        self.assertGreater(asked.call_count, 1)
        self.assertEqual(len([name for name in pages if name.startswith("index")]), len(i18n.available()))
        for name in (name for name in pages if name.startswith("index")):       # Arabic and Japanese take more bytes for the same facts
            self.assertLess(len(base64.b64encode(pages[name].encode("utf-8"))) + 200, LONGEST, name)
            self.assertIn('id="v-mmap"', pages[name])
        said = re.sub(r"<script.*?</script>|<[^>]+>", " ", self.section(pages["index.html"], "mmap"), flags=re.S)
        self.assertRegex(said, r"it shows \d{2,3} of 1.?000 facts")

    def test_the_map_is_tried_on_in_the_language_that_is_built(self):
        """Hermes asks for one language of nine. Drawing the map in all of them, to see whether it fits, took longer than the page."""
        drawn, view = [], gen_memory_map.view
        with mock.patch.object(gen_memory_map, "_ask_hermes", return_value=json.dumps(mmap.snapshot())), \
                mock.patch.object(gen_memory_map, "view", side_effect=lambda *a, **kw: drawn.append(i18n.lang()) or view(*a, **kw)), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build.main(["--embedded", str(self.data), "--lang", "de"]), 0)
        self.assertEqual(set(drawn), {"de"})
        self.assertIn("Varya is in class 2B.", (self.data / "pages" / "index.de.html").read_text(encoding="utf-8"))

    def test_a_map_beside_a_very_long_page_gives_way(self):
        """The limit is that of the whole page: a blank frame would take the other sections with it."""
        facts = [dict(mmap.snapshot()["FACTS"][0], id=n) for n in range(1, 151)]
        with mock.patch.object(gen_memory_map, "_ask_hermes", return_value=json.dumps(mmap.snapshot(FACTS=facts))), \
                mock.patch.object(build.gen_cron, "build", return_value="<p>job</p>" * 125_000):
            pages = self.pages({})
        for name in ("index.html", "index.ru.html"):
            self.assertLess(len(base64.b64encode(pages[name].encode("utf-8"))) + 200, LONGEST, name)
            self.assertNotIn("Varya is in class 2B.", pages[name])
        self.assertIn("does not fit", self.section(pages["index.html"], "mmap"))
        self.assertIn('href="#mmap"', pages["index.html"])
        self.assertIn("memory-map", self.log.getvalue())

    def test_a_plugin_that_does_not_obey_the_limit_is_not_asked_for_ever(self):
        facts = [dict(mmap.snapshot()["FACTS"][0], id=n, text="a long story " * 200) for n in range(1, 401)]
        with mock.patch.object(gen_memory_map, "_ask_hermes", return_value=json.dumps(mmap.snapshot(FACTS=facts))) as asked:
            self.assertNotIn("mmap", unstyled(self.pages({})["index.html"]))
        self.assertLessEqual(asked.call_count, 2)

    def test_what_it_says_about_itself_is_true_inside_hermes(self):
        html = self.section(self.pages({asks(400): (0, json.dumps(mmap.snapshot()), "")})["index.html"], "mmap")
        for wrong in ("password", "on schedule", "dashboard settings"):
            self.assertNotIn(wrong, html)
        self.assertIn("when the page is opened", html)

    def test_the_zone_of_half_an_hour(self):
        self.settings(timezone={"offset_hours": 5.5})
        self.pages({})
        self.assertIn(asks(400).replace("+07:00", "+05:30"), self.asked())

    def test_west_of_greenwich_there_is_a_map_too(self):
        """Hermes and the plugin read their arguments with argparse, and to argparse "-05:00" after "--tz" is another option."""
        reader = ("import argparse, json, sys\nask = argparse.ArgumentParser()\n"
                  "ask.add_argument('--tz')\nask.add_argument('--json', action='store_true')\nask.add_argument('--max-facts', type=int)\n"
                  f"data = json.loads({json.dumps(mmap.snapshot())!r})\n")
        script = self.home / "strict.py"
        script.write_text(reader + "if sys.argv[1:3] != ['holographic', 'map']:\n    sys.exit(2)\n"
                                   "data['SNAP']['tz'] = ask.parse_args(sys.argv[3:]).tz\nprint(json.dumps(data))\n", encoding="utf-8")
        cli = self.home / ("strict.cmd" if os.name == "nt" else "strict")
        cli.write_text(f'@"{sys.executable}" "{script}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        cli.chmod(0o755)
        for hours, zone in ((7, "+07:00"), (-5, "-05:00"), (-3.5, "-03:30")):
            with self.subTest(zone), mock.patch.dict(os.environ, {"HERMES_DASHBOARD_HERMES_CLI": str(cli)}), contextlib.redirect_stderr(io.StringIO()):
                self.settings(timezone={"offset_hours": hours})
                self.assertIn(f"({zone})", self.section(self.build()["index.html"], "mmap"))
        # a separate installation asks the exporter of the plugin the same
        (self.home / "plug").mkdir()
        (self.home / "plug" / "memory_map.py").write_text(
            reader + "for name in ('--store', '--config', '--hermes-home'):\n    ask.add_argument(name)\n"
                     "data['SNAP']['tz'] = ask.parse_args().tz\nprint(json.dumps(data))\n", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            data, _why = gen_memory_map.load(mmap.cfg_for(self.home, {"timezone": {"offset_hours": -5}}))
        self.assertEqual((data or {"SNAP": {}})["SNAP"].get("tz"), "-05:00")

    @unittest.skipUnless(shutil.which("node"), "the script of the page needs node to run")
    def test_a_link_opens_its_page_and_back_returns_to_the_place(self):
        """The frame has no address and Hermes no "Back" for it: the map keeps the way itself and asks Hermes to scroll."""
        html = self.pages({asks(400): (0, json.dumps(mmap.snapshot()), "")})["index.html"]
        code = re.findall(r"<script nonce[^>]*>(.*?)</script>", html, re.S)
        code = next(c for c in code if "mm-pg" in c)
        ran = subprocess.run(["node", "-e", STAND.replace("CODE", json.dumps(code))], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
        self.assertEqual(json.loads(ran.stdout), {
            "start": "home in v-mem", "fact": "f1 in v-mmap", "deeper": "e3 in v-mmap", "home": "home in v-mmap", "again": "home in v-mmap", "nav": "home in v-mmap",
            "scrolled": [["mmap", "map"]] * 3 + [["mmap", "link f1"]] + [["mmap", "map"]] * 3 + [["mmap", "link f1"]],
            "from": "e3 in v-mmap", "left": ["mmap", "link home"], "prevented": 11, "address": ""})


# Enough of a page for memory-map.js: three pages of the map and the links between them.
STAND = """
const on = first => { const s = new Set(first); return {contains: c => s.has(c), toggle: (c, yes) => { yes ? s.add(c) : s.delete(c); return yes; }, add: c => s.add(c), remove: c => s.delete(c)}; };
const page = key => ({key, classList: on(key === "home" ? ["mm-pg", "on"] : ["mm-pg"]), getAttribute: () => key});
const pages = ["home", "f1", "e3"].map(page), heard = {};
const root = {name: "map", id: "v-mmap", classList: on(["view"]), contains: el => !el.outside, querySelector: () => null, querySelectorAll: q => q === ".mm-pg" ? pages : [],
  addEventListener() {}};
const view = {id: "v-mem", classList: on(["view", "on"])};
const document = {getElementById: id => id === "v-mmap" ? root : id === "v-mem" ? view : null, querySelectorAll: q => q === ".view" ? [view, root] : [],
  addEventListener: (n, f) => heard[n] = f};
const scrolled = [], location = {hash: ""}, history = {replaceState() { throw new Error("no address here"); }};
const hdFrame = {went: (key, el) => scrolled.push([key, el.name])};
var window = globalThis; window.hdFrame = hdFrame;
let prevented = 0;
const click = (href, back, outside) => {
  const a = {outside, name: (outside ? "Memory's link " : "link ") + (href.split("/")[1] || "home"), getAttribute: () => href, classList: on(back ? ["mm-back"] : [])};
  heard.click({target: {closest: () => a}, preventDefault: () => prevented++});
};
new Function("document", "location", "history", "hdFrame", "addEventListener", "scrollTo", CODE)(document, location, history, hdFrame, () => {}, () => { throw new Error("only Hermes scrolls"); });
const now = () => pages.filter(p => p.classList.contains("on")).map(p => p.key).join() + " in " + [view, root].filter(v => v.classList.contains("on")).map(v => v.id).join();
const out = {start: now()};
click("#mmap", false, true);                   // from the Memory tab
click("#mmap/f1"); out.fact = now();
click("#mmap/e3"); out.deeper = now();
click("#mmap", "back"); out.home = now();
click("#mmap"); out.again = now();
click("#mmap/home"); click("#mmap/f1"); click("#mmap", "back"); out.nav = now();
const seen = scrolled.length;
// left on a card for the Memory tab, back by its link: the place on that card is where it was last left by a link of the map
click("#mmap/e3"); click("#mmap", false, true); click("#mmap/e3", "back"); out.from = now(); out.left = scrolled.splice(seen).at(-1);
console.log(JSON.stringify({...out, scrolled, prevented, address: location.hash}));
"""


class TheDemo(Inside):
    def test_the_demo_shows_both(self):
        """Pictures and reviews are made from it."""
        shutil.rmtree(self.home)
        make_demo.build_home(self.home)
        cli = make_demo.demo_hermes(self.home)
        with mock.patch.dict(os.environ, {"HERMES_DASHBOARD_HERMES_CLI": str(cli)}), contextlib.redirect_stderr(io.StringIO()):
            html = self.build()["index.html"]
        self.assertIn("mmap", dict(self.tabs(html)))
        self.assertIn('id="v-cfg"', html)


if __name__ == "__main__":
    unittest.main()
