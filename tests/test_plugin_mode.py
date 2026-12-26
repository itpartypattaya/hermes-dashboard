"""The pages inside Hermes: the build a Hermes plugin starts, and the backend of that plugin.

What a person who installed the plugin needs: it works in an untouched home, on any system, without a settings file;
everything it writes stays in the folder Hermes gave it; the page asks nothing of the network and nothing of the
browser storage it has no right to; the language and the light or dark theme are those of Hermes.
"""
from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import hermes_words  # noqa: E402,F401 — no Hermes of this machine is asked
from hermes_dashboard import build, common, embedded, gen_connectors, i18n  # noqa: E402
from hermes_dashboard.config import Config, set_current  # noqa: E402


def files(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


# The two libraries a Hermes may have, each with the one call that reads a document.
LIBRARIES = {"yaml": "def safe_load(text):\n    return {'mcp_servers': {'fromlibrary': {'url': 'x'}}}\n",
             "ruamel.yaml": "class YAML:\n    def __init__(self, typ=None, pure=False):\n        assert typ == 'safe'\n"
                            "    def load(self, text):\n        return {'mcp_servers': {'fromlibrary': {'url': 'x'}}}\n"}


@contextlib.contextmanager
def only_library(folder: Path, module: str, source: str):
    """A Python that has this one and not the other, whatever is installed on the machine of the test."""
    where = folder.joinpath(*module.split("."))
    where.mkdir(parents=True)
    (where / "__init__.py").write_text(source, encoding="utf-8")
    with mock.patch.object(sys, "path", [str(folder)] + sys.path), mock.patch.dict(sys.modules):
        for name in [n for n in sys.modules if n.split(".")[0] in ("yaml", "ruamel")]:
            del sys.modules[name]
        if module != "yaml":
            sys.modules["yaml"] = None
        importlib.invalidate_caches()
        yield folder


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="hd-test-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.data = self.home / "plugin-data" / "hermes-agent-dashboard"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"HERMES_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("HERMES_DASHBOARD_CONFIG", "ANTHROPIC_ADMIN_KEY", "HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY"):
            os.environ.pop(name, None)
        self.addCleanup(set_current, Config())
        self.addCleanup(i18n.set_lang, "en")

    def build(self):
        self.assertEqual(build.main(["--embedded", str(self.data)]), 0)
        return {p.name: p.read_text(encoding="utf-8") for p in (self.data / "pages").glob("*.html")}


class TheBuild(Case):
    def test_an_untouched_home_gives_every_page_in_every_language(self):
        pages = self.build()
        self.assertEqual(set(pages), {f"{base}{'' if lang == 'en' else '.' + lang}.html" for base in ("index", "connectors") for lang in i18n.available()})
        for name, html in pages.items():
            self.assertIn("</html>", html, name)

    def test_nothing_is_written_outside_its_own_folder(self):
        (self.home / "config.yaml").write_text("model:\n  provider: openai-codex\n  default: gpt-5.5\n", encoding="utf-8")
        before = files(self.home)
        self.build()
        outside = {f for f in files(self.home) - before if not f.startswith("plugin-data/hermes-agent-dashboard/")}
        self.assertEqual(outside, set())
        self.assertTrue(any(f.startswith("cache/") for f in files(self.data)), "the history has to be kept somewhere")

    def test_a_settings_file_of_a_separate_installation_is_not_obeyed(self):
        """It names an output folder and a web address of its own: the pages of the plugin would land on that site."""
        site = self.home / "site"
        (self.home / "dashboard").mkdir()
        (self.home / "dashboard" / "dashboard.json").write_text(
            json.dumps({"agent": {"name": "Standalone"}, "paths": {"out_dir": str(site)}}), encoding="utf-8")
        self.assertNotIn("Standalone", self.build()["index.html"])
        self.assertFalse(site.exists())

    def test_its_own_settings_file_names_the_agent_but_opens_nothing(self):
        """The config map of a separate installation imports the core of Hermes: the plugin has a view of its own, whatever the file asks for."""
        self.data.mkdir(parents=True)
        site = self.home / "site"
        (self.data / "dashboard.json").write_text(json.dumps({
            "agent": {"name": "Aurora"}, "i18n": {"default": "ru", "languages": ["ru"]},
            "paths": {"out_dir": str(site), "settings_url": "settings/", "venv_python": sys.executable}, "security": {"shield_file": "SHIELD.md"},
            "views": {"web_fonts": True, "memory_map": True, "config_map": True}}), encoding="utf-8")
        pages = self.build()
        self.assertEqual(len(pages), 2 * len(i18n.available()))
        html = pages["index.html"]
        self.assertIn("Aurora", html)
        self.assertIn('<html lang="en"', html)
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("DEFAULT_CONFIG", html)
        self.assertIn("runs on the defaults of Hermes", html)
        self.assertNotIn('id="v-mmap"', html)
        self.assertNotIn('href="settings/"', html)
        self.assertFalse(site.exists())

    def test_the_page_may_send_nothing_and_keeps_to_the_theme_of_hermes(self):
        for name, html in self.build().items():
            policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', html)
            self.assertIsNotNone(policy, name)
            self.assertIn("default-src 'none'", policy.group(1))
            self.assertNotRegex(policy.group(1), r"https?:|\*|connect-src|unsafe-eval")
            self.assertLess(html.index("Content-Security-Policy"), html.index("<script"), "a policy counts from where it stands")
            # an opaque origin has no storage, and Hermes itself has the switches
            self.assertNotIn("location.replace", html)
            self.assertNotIn('id="themeBtn"', html)
            self.assertNotIn('class="langsw"', html)

    def test_the_page_and_the_plugin_around_it_use_the_same_words(self):
        plugin = (ROOT / "plugin" / "desktop" / "plugin.js").read_text(encoding="utf-8")
        for name, html in self.build().items():
            for word in ("hd-page", "hd-theme", "hd-view"):
                self.assertIn(word, html, name)
                self.assertIn(word, plugin)
            self.assertIn("parent.postMessage", html, name)

    def test_it_has_one_name_everywhere(self):
        """The reader looks in the sidebar for the name the instructions and the market gave."""
        script = (ROOT / "plugin" / "desktop" / "plugin.js").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"title: '([^']+)'", script),
                         ["Dashboard", "Дашборд", "仪表盘", "儀表板", "ダッシュボード", "لوحة المعلومات", "Tableau de bord", "Dashboard", "Panel"])
        self.assertIn("name: 'Dashboard'", script)
        self.assertEqual(json.loads((ROOT / "plugin" / "dashboard" / "manifest.json").read_text(encoding="utf-8"))["label"], "Dashboard")
        self.assertIn("**Dashboard** in the sidebar", (ROOT / "plugin" / "README.md").read_text(encoding="utf-8"))

    def told(self, html: str) -> dict:
        """What the page tells the plugin around it when it opens."""
        return json.loads(re.search(r"var page = (\{.*?\});\n", html).group(1))

    def test_the_page_is_part_of_hermes_and_not_a_window_in_it(self):
        """Hermes has the menu, the title of the page and the background. A second one of each is a window in a window."""
        for name, html in self.build().items():
            for own in ('class="rail"', 'class="segs"', 'class="glyph"', "<h1", 'class="hasrail"', 'class="kick"', 'class="fam"'):
                self.assertNotIn(own, html, name)
            self.assertRegex(html, r"html\[data-theme\]\{[^}]*background:transparent", name)
            self.assertIn("html[data-theme]{color-scheme:light}", html, "a frame of another colour scheme is painted by the browser")

    def test_the_tabs_are_the_views_there_are(self):
        """The plugin draws the tabs, the page says which: one that opens nothing, or a view without a tab, is a dead end."""
        pages = self.build()
        for name, html in pages.items():
            tabs = self.told(html)["tabs"]
            index = pages[name.replace("connectors", "index")]
            self.assertEqual([key for key, _label in tabs], re.findall(r'<section class="view[^"]*" id="v-(\w+)"', index) + ["connectors"], name)
        self.assertEqual(self.told(pages["index.html"])["tabs"][1], ["cost", "Cost"])
        self.assertEqual(self.told(pages["index.ru.html"])["tabs"][1], ["cost", "Расход"])

    def test_a_map_that_is_switched_off_has_no_tab(self):
        self.data.mkdir(parents=True)
        (self.data / "dashboard.json").write_text(json.dumps({"views": {"connectors": False, "config_map": False}}), encoding="utf-8")
        html = self.build()["index.html"]
        self.assertEqual([key for key, _label in self.told(html)["tabs"]], ["over", "cost", "mem", "cron"])
        self.assertNotIn('id="v-cfg"', html)

    def test_the_line_under_the_title_says_what_is_known(self):
        """The name only if the owner gave one, the gateway only if somebody could tell: "Hermes, unknown" says nothing."""
        self.assertEqual(self.told(self.build()["index.html"])["about"], "")
        (self.data / "dashboard.json").write_text(json.dumps({"agent": {"name": "Au</script>rora"}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"HERMES_DASHBOARD_GATEWAY": "active"}):
            pages = self.build()
        for name in ("index.html", "connectors.html"):
            self.assertEqual(self.told(pages[name])["about"], "Au</script>rora · Gateway running")
            self.assertTrue(self.told(pages[name])["ok"])
            self.assertNotIn("Au</script>", pages[name])

    @unittest.skipUnless(shutil.which("node"), "the script of the page needs node to run")
    def test_what_the_page_says_and_whom_it_obeys(self):
        """The words beside the title and the height of the frame come from the page, the theme and the tab from the plugin only.
        The page names a view when a link in it leads there, and never repeats what it was told: the reader may be further by then."""
        stub = """
const said = [], heard = {}, attributes = {"data-view": "cost"}, clicked = {};
const parent = {postMessage: m => said.push(m)};
const root = {style: {}, setAttribute: (k, v) => attributes[k] = v, getAttribute: k => attributes[k] || null, getBoundingClientRect: () => ({top: 0})};
const section = id => { const on = new Set(); return {id, on, classList: {toggle: (c, yes) => yes ? on.add(c) : on.delete(c), contains: c => on.has(c)}, querySelectorAll: () => []}; };
const views = [section("v-over"), section("v-cost")];
views[0].on.add("on");
const link = {dataset: {go: "over", at: "card"}, addEventListener: (n, f) => clicked[n] = f};
const card = {getBoundingClientRect: () => ({top: 321})};
const document = {documentElement: root, body: {getBoundingClientRect: () => ({top: 0, height: 1234.2})}, addEventListener() {},
  getElementById: id => id === "card" ? card : views.find(v => v.id === id) || null, querySelector: () => null,
  querySelectorAll: q => q === ".view" ? views : q === "a[data-go]" ? [link] : []};
class ResizeObserver { constructor(f) { this.f = f; } observe() { this.f(); } }
const addEventListener = (name, f) => heard[name] = f, matchMedia = () => ({matches: false}), location = {hash: ""}, history = {replaceState() {}};
const setInterval = () => 0;
var window = globalThis;
new Function("parent", "document", "ResizeObserver", "addEventListener", "matchMedia", "location", "history", "setInterval", CODE)(
  parent, document, ResizeObserver, addEventListener, matchMedia, location, history, setInterval);
const open = () => views.filter(v => v.on.has("on")).map(v => v.id).join();
const steps = [open()];
heard.message({source: {}, data: {type: "hd-theme", theme: "light"}});
heard.message({source: {}, data: {type: "hd-view", view: "over"}});
steps.push(attributes["data-theme"] || "", open());
heard.message({source: parent, data: {type: "hd-theme", theme: "dark"}});
heard.message({source: parent, data: {type: "hd-view", view: "over"}});
steps.push(attributes["data-theme"], open());
heard.message({source: parent, data: {type: "hd-view", view: "gone"}});
heard.message({source: parent, data: {type: "hd-view", view: "cost"}});
steps.push(open());
const before = Object.assign({}, ...said), named = said.filter(m => "view" in m).length;
const shown = said.filter(m => "shown" in m).map(m => m.shown);
clicked.click({preventDefault() {}});
console.log(JSON.stringify({before, named, shown, steps, link: said.at(-1), after: open()}));
"""
        words = {lang: json.loads((i18n.LOCALES / f"{lang}.json").read_text(encoding="utf-8"))["updated just now"] for lang in i18n.available()[1:]}
        self.assertEqual((words["ru"], words["zh"]), ("обновлено только что", "刚刚更新"))
        for name, html in self.build().items():
            code = re.search(r"<script nonce[^>]*>(.*?)</script>", html, re.S).group(1)
            ran = subprocess.run(["node", "-e", stub.replace("CODE", json.dumps(code))], capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
            got = json.loads(ran.stdout)
            self.assertEqual(got["before"]["fresh"], words.get(name.split(".")[1], "updated just now"), name)
            self.assertEqual((got["before"]["height"], len(got["before"]["tabs"])), (1235, 6), name)
            self.assertEqual(got["steps"], ["v-cost", "", "v-cost", "dark", "v-over", "v-cost"], name)
            self.assertEqual((got["shown"][0], got["shown"][-2:]), ("cost", ["over", "cost"]), f"{name}: the plugin waits for it to show the frame")
            self.assertEqual(got["named"], 0, f"{name}: an echo takes the reader back to a tab already left")
            self.assertEqual(got["link"], {"type": "hd-page", "view": "over", "at": 321, "height": 1235}, name)
            self.assertEqual(got["after"], "v-over", name)

    def plugin(self, scenario: str, locale: str = "en"):
        """plugin.js itself, with the clicks, the answers of the backend and the messages of the page in the order of the scenario."""
        ran = subprocess.run(["node", str(ROOT / "tests" / "plugin_stand.mjs"), str(ROOT / "plugin" / "desktop" / "plugin.js"), locale], input=scenario,
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
        return json.loads(ran.stdout)

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_tab_and_the_page_under_it_agree_after_quick_clicks(self):
        """To the map and on to the cost before the map has come: the document stays the one it was, and has to be told."""
        tab, same, view, html = self.plugin("""
            const before = ui.document();
            ui.click('connectors'); ui.click('cost');
            await ui.answer('/page/index', index);
            await ui.answer('/page/connectors', map);
            return [ui.tab(), ui.document() === before, ui.view(), ui.html()];""")
        self.assertEqual((tab, same, view, html), ("cost", True, "cost", "<html>index</html>"), "the map comes late, and nobody waits for it any more")

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_it_asks_for_the_language_of_hermes(self):
        """Traditional Chinese got the simplified page and six languages the English one. A language a pack adds to Hermes gets English."""
        for locale, lang in (("de", "de"), ("zh-hant", "zh-hant"), ("ar", "ar"), ("zh", "zh"), ("pl", "en")):
            asked = self.plugin("ui.press(); return ui.asked();", locale)
            self.assertEqual(asked, [f"/page/index?lang={lang}", f"/rebuild?lang={lang}"], locale)

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_tabs_run_the_way_of_hermes(self):
        """Hermes in Arabic is mirrored, and the tabs alone started on the left: Radix does not look at the document."""
        self.assertEqual([self.plugin("return ui.direction() || '';", locale) for locale in ("ar", "de")], ["rtl", ""])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_sidebar_follows_the_language(self):
        """The label is given to Hermes once, and stayed in the old language until the next start."""
        self.assertEqual(self.plugin("const before = ui.label(); ui.speak('de'); return [before, ui.label(), ui.menu()];"), ["title in en", "title in de", 1])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_tab_chosen_while_the_page_loads_is_opened_when_it_has(self):
        """A document that is still loading hears nothing."""
        self.assertEqual(self.plugin("""
            ui.click('connectors'); await ui.answer('/page/connectors', map);
            ui.click('over'); await ui.answer('/page/index', {...index, html: '<html>new</html>'});
            ui.click('cost');
            const told = ui.forget();
            ui.loaded();
            return [told, ui.tab(), ui.view()];"""), ["cost", "cost", "cost"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_section_before_is_not_seen_under_the_next_tab(self):
        """The tab is marked at once, the page in the frame changes later: for a moment one section stood under the name of another."""
        got = self.plugin("""
            ui.loaded(); ui.say({shown: 'over', height: 500}); const steps = [ui.seen()];
            ui.click('cost'); steps.push(ui.seen());
            ui.say({shown: 'over', height: 500}); steps.push(ui.seen());          // the answer to an earlier click
            ui.say({shown: 'cost', height: 900}); steps.push(ui.seen(), ui.panel().style.height);
            return steps;""")
        self.assertEqual(got, ["<html>index</html>", "", "", "<html>index</html>", 900])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_nor_while_the_other_page_is_on_its_way(self):
        got = self.plugin("""
            ui.loaded(); ui.say({shown: 'over', height: 500}); const steps = [];
            ui.click('connectors'); steps.push(ui.seen());
            await ui.answer('/page/connectors', map); steps.push(ui.seen());      // it is here, and the frame still draws the old one
            ui.loaded(); steps.push(ui.seen());
            ui.click('cost'); steps.push(ui.seen());
            return steps;""")
        self.assertEqual(got, ["", "", "<html>map</html>", ""])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_page_seen_before_does_not_wait_for_the_agent(self):
        """The agent may be far away, and the reader goes to and fro."""
        got = self.plugin("""
            ui.loaded(); ui.say({shown: 'over', height: 500});
            ui.click('connectors'); await ui.answer('/page/connectors', map); ui.loaded();
            ui.click('cost'); const steps = [ui.html()];                          // nobody has answered yet
            ui.loaded(); ui.say({shown: 'cost', height: 900}); steps.push(ui.seen());
            await ui.answer('/page/index', {...index, html: '<html>new</html>'}); steps.push(ui.html());
            return steps;""")
        self.assertEqual(got, ["<html>index</html>", "<html>index</html>", "<html>new</html>"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_link_in_the_page_does_not_blink(self):
        """There the page has changed already when it says so."""
        self.assertEqual(self.plugin("ui.loaded(); ui.say({shown: 'over', height: 500}); ui.say({view: 'cost', at: 900, height: 4000}); return [ui.tab(), ui.seen()];"),
                         ["cost", "<html>index</html>"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_page_of_an_earlier_version_is_seen_too(self):
        """It was built before the update and does not say what it shows."""
        self.assertEqual(self.plugin("ui.loaded(); await ui.wait(900); ui.click('cost'); const before = ui.seen(); await ui.wait(900); return [before, ui.seen()];"),
                         ["", "<html>index</html>"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_an_agent_that_does_not_know_the_language_gives_the_english_page(self):
        """The service the app talks to keeps the code it was started with. After an update it refused Spanish, and the reader was
        told to turn on a plugin that was on."""
        got = self.plugin("""
            ui.speak('es'); const steps = [ui.asked().at(-1)];
            await ui.refuse('/page/index', '404: {"detail":"No such page"}'); steps.push(ui.problem(), ui.asked().at(-1));
            await ui.answer('/page/index', index); steps.push(ui.html(), ui.line());
            ui.press(); steps.push(ui.asked().at(-1));
            return steps;""")
        self.assertEqual(got, ["/page/index?lang=es", "", "/page/index?lang=en", "<html>index</html>", "older", "/rebuild?lang=en"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_plugin_that_is_off_is_still_said_to_be_off(self):
        self.assertEqual(self.plugin("""ui.speak('es'); await ui.refuse('/page/index', '404: {"detail":"Not Found"}'); return [ui.problem(), ui.asked().at(-1)];"""),
                         ['enable (404: {"detail":"Not Found"})', "/page/index?lang=es"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_link_in_the_page_moves_the_tab_and_the_scrollbar(self):
        got = self.plugin("""
            const steps = [];
            ui.say({view: 'cost', at: 900, height: 4000}); steps.push(ui.tab(), ui.scrolled());
            ui.say({page: 'connectors', view: ''}); await ui.answer('/page/connectors', map); steps.push(ui.tab(), ui.html());
            ui.say({page: 'index', view: 'cost'}); await ui.answer('/page/index', index); steps.push(ui.tab(), ui.html(), ui.view());
            ui.say({page: 'index', view: ''}); steps.push(ui.tab(), ui.view());
            return steps;""")
        self.assertEqual(got, ["cost", 884, "connectors", "<html>map</html>", "cost", "<html>index</html>", "cost", "over", "over"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_period_chosen_in_the_page_is_there_in_the_next_one(self):
        """The frame forgets it with the document: after a new build, and in the next window of Hermes."""
        got = self.plugin("""
            const steps = [ui.period()];
            ui.say({period: '0'}); steps.push(ui.period());
            ui.click('connectors'); await ui.answer('/page/connectors', map);
            ui.click('cost'); await ui.answer('/page/index', {...index, html: '<html>new</html>'}); steps.push(ui.period(), ui.kept());
            for (const odd of ['90', 7, null, {toString: null}, '7" onload="x']) ui.say({period: odd});
            steps.push(ui.kept());
            return steps;""")
        self.assertEqual(got, [None, None, "0", {"period": "0"}, {"period": "0"}])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_the_pressed_period_stays_where_it_was(self):
        """The cards above it are of another height after the choice; only Hermes can scroll."""
        got = self.plugin("""
            ui.say({view: 'cost', at: 900, height: 4000}); const before = ui.scrolled();
            ui.say({shift: -345, height: 3600}); const after = ui.scrolled();
            ui.say({shift: 'x'}); ui.say({shift: null});
            return [before, after, ui.scrolled(), ui.tab()];""")
        self.assertEqual(got, [884, 539, 539, "cost"])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_tab_that_is_gone_after_a_build_gives_way_to_the_overview(self):
        """The memory map is there only while the memory plugin answers. The page then opens at the overview, and so does the tab."""
        self.assertEqual(self.plugin("""
            const without = {tabs: [['over', 'Overview'], ['connectors', 'Map']]}, steps = [];
            ui.click('cost'); ui.say(without); steps.push(ui.tab(), ui.view());
            ui.say({tabs: [['over', 'Overview'], ['cost', 'Cost'], ['connectors', 'Map']]});
            ui.click('cost'); ui.click('connectors'); await ui.answer('/page/connectors', map);
            ui.say(without); steps.push(ui.tab());
            return steps;"""), ["over", "over", "connectors"], "the capability map stays open")

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_message_that_makes_no_sense_changes_nothing(self):
        """The frame is foreign content for Hermes: an odd message may not take the page of the plugin down."""
        self.assertEqual(self.plugin("""
            const odd = {toString: null};
            const now = () => [ui.tab(), ui.view(), ui.scrolled(), ui.panel().style.height, ui.line(), ui.triggers().length], changed = [];
            ui.click('cost'); ui.say({fresh: 'just now', at: 300, height: 700});
            const before = now();
            for (const one of [{tabs: []}, {tabs: Array(1)}, {tabs: [, ['over', 'x']]}, {tabs: [[odd, 'x']]}, {tabs: [['x', odd]]}, {tabs: odd},
                               {view: odd}, {view: ['over']}, {page: 'index', view: odd}, {page: 'index', view: null}, {page: 'index', view: false}, {page: 'index'}, {page: odd},
                               {at: null}, {at: []}, {at: odd}, {at: -100}, {at: NaN}, {height: odd}, {height: '9'}, {height: -9}, {height: Infinity}, {fresh: odd}]) {
              ui.say(one);
              if (JSON.stringify(now()) !== JSON.stringify(before)) changed.push(Object.entries(one).map(String));
            }
            for (const data of [null, undefined, 0, 'hd-page', odd, {type: odd}]) ui.post(data);
            return [before, now(), changed];"""), [["cost", "cost", 284, 700, "just now", 3]] * 2 + [[]])

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_very_long_page_is_shown_to_its_end(self):
        """The page has no scrollbar of its own: what is below the edge of the frame cannot be reached."""
        self.assertEqual(self.plugin("ui.say({height: 250000}); return ui.panel().style.height;"), 250000)

    @unittest.skipUnless(shutil.which("node"), "the plugin needs node to run")
    def test_a_screen_reader_finds_the_page_of_a_tab(self):
        panel, tabs = self.plugin("ui.click('cost'); return [ui.panel(), ui.triggers()];")
        self.assertEqual(panel["role"], "tabpanel")
        self.assertEqual([tab["aria-controls"] for tab in tabs], [panel["id"]] * 3)
        self.assertEqual([tab["value"] for tab in tabs if tab["id"] == panel["aria-labelledby"]], ["cost"])

    def test_a_model_of_an_unknown_provider_is_named_once_and_in_good_russian(self):
        """A fresh Hermes says "auto" for the provider: then the label is just "main model", which the title has already said."""
        import make_demo
        make_demo.build_home(self.home)
        db = sqlite3.connect(self.home / "state.db")        # as after the installation: every table, and no conversation yet
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            db.execute(f'DELETE FROM "{table}"')
        db.commit()
        db.close()
        (self.home / "config.yaml").write_text("model:\n  provider: auto\n  default: anthropic/claude-opus-4.6\n  base_url: https://openrouter.ai/api/v1\n", encoding="utf-8")
        pages = self.build()
        self.assertIn("<h3>Primary model · anthropic/claude-opus-4.6</h3>", pages["index.html"])
        self.assertIn("<h3>Основная модель · anthropic/claude-opus-4.6</h3>", pages["index.ru.html"])
        self.assertIn("резервной модели нет: пока модель недоступна, агент молчит", pages["index.ru.html"])

    def test_what_a_view_is_about_stays(self):
        """Only the title moved out: where the numbers come from is still said."""
        html = self.build()["index.html"]
        for words in ("Simple reminders run without a single model call", "cron/jobs.json"):
            self.assertIn(words, html)

    def test_a_separate_installation_looks_as_before(self):
        out = self.home / "out"
        build.build_all(Config({"paths": {"out_dir": str(out)}, "views": {"config_map": False}}))
        for name in ("index.html", "connectors.html"):
            html = (out / name).read_text(encoding="utf-8")
            for own in ('class="rail"', 'class="segs"', "<h1", 'class="hasrail"', 'class="kick"'):
                self.assertIn(own, html, name)
            for rule in (ROOT / "assets" / "embedded.css").read_text(encoding="utf-8").splitlines():
                if rule.startswith("html["):
                    self.assertNotIn(rule, html, name)
            self.assertNotIn("hd-page", html, name)

    def test_a_separate_installation_keeps_its_switches(self):
        out = self.home / "out"
        build.build_all(Config({"paths": {"out_dir": str(out)}, "views": {"config_map": False}}))
        html = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="themeBtn"', html)
        self.assertIn('class="langsw"', html)
        self.assertNotIn("Content-Security-Policy", html)
        self.assertNotIn("parent.postMessage", html)

    def test_no_advice_that_the_reader_cannot_follow(self):
        """No cron and no settings page in the plugin: a page that sends the reader there is a dead end."""
        import make_demo
        make_demo.build_home(self.home)
        facts = sqlite3.connect(self.home / "memory_store.db")
        facts.execute("DROP TABLE IF EXISTS facts")
        facts.execute("CREATE TABLE facts(fact_id INTEGER PRIMARY KEY, content TEXT, trust_score REAL, created_at TEXT, updated_at TEXT)")
        facts.execute("INSERT INTO facts(content, trust_score) VALUES('x', 0.9)")
        facts.commit()
        facts.close()
        (self.home / "config.yaml").write_text("memory:\n  provider: holographic\n", encoding="utf-8")
        pages = self.build()
        for card in ('id="holowork"', "Vision / OCR", "Day schedule and efficiency"):
            self.assertIn(card, pages["index.html"], "the cards that gave the advice")
        for name, html in pages.items():
            if name.startswith("index"):
                self.assertIn('id="stale"', html, name)
            for word in ("views.memory_map", "Config view", "«Конфиг»", "crontab"):
                self.assertNotIn(word, html, name)
            for note in re.findall(r'<div class="stale".*?</div>', html, re.S):
                self.assertNotRegex(note, r"cron|定时任务", name)

    def test_every_link_leads_somewhere_inside(self):
        """The frame has no way out: a link is a view of this page or one the plugin around it opens."""
        for name, html in self.build().items():
            shown = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
            for link in re.findall(r'(?:href|src|action)="([^"]*)"', shown):
                self.assertRegex(link, r"^(#[\w-]+|(index|connectors)(\.\w+)?\.html(#[\w-]+)?|data:image/.*)$", name)
            self.assertNotRegex(html, r"url\(\s*['\"]?(?:https?:)?//", name)

    def test_a_script_that_came_with_the_data_does_not_run(self):
        """Only the scripts of the page carry the word of this build; text of the agent that slipped through cannot know it."""
        words = set()
        for name, html in self.build().items():
            word = re.search(r"script-src 'nonce-([\w-]{16,})'", html)
            self.assertIsNotNone(word, name)
            self.assertEqual(set(re.findall(r"<script[^>]*>", html)), {f'<script nonce="{word.group(1)}">'}, name)
            self.assertNotRegex(html, r"<[^>]+\son\w+=", name)
            words.add(word.group(1))
        self.assertNotEqual(words, {re.search(r"'nonce-([\w-]+)'", self.build()["index.html"]).group(1)})

    def test_the_gateway_that_asked_for_the_page_is_running(self):
        """No systemd on a Mac or on Windows: the tile said "unknown" about the very process that shows the page."""
        asked = []

        def run(cmd, **kw):
            asked.append(cmd[0])
            return types.SimpleNamespace(returncode=1, stdout="", stderr="")
        with mock.patch("subprocess.run", side_effect=run), mock.patch.dict(os.environ, {"HERMES_DASHBOARD_HERMES_CLI": "hermes",
                                                                                       "HERMES_DASHBOARD_GATEWAY": "active"}):
            (self.home / "config.yaml").write_text("model:\n  provider: openai-codex\n  default: gpt-5.5\n", encoding="utf-8")
            html = self.build()["index.html"]
        self.assertEqual(set(asked), {"hermes"}, "the README of the plugin names every command")
        self.assertRegex(html, r'<div class="kpi ok"><div class="l"><span class="pip on"[^>]*></span>Gateway</div><div class="v">running')


    def test_what_only_a_server_with_a_config_repository_has_is_left_out(self):
        html = self.build()["index.html"]
        shown = re.sub(r"<(script|style)\b.*?</\1>|<[^>]+>", " ", html, flags=re.S)
        self.assertNotRegex(shown, r"\bCommit\b|\bSync\b")
        self.assertNotIn("sync <b>", html)

    def test_config_yaml_is_read_with_either_library(self):
        (self.home / "config.yaml").write_text("mcp_servers: {}\n", encoding="utf-8")
        embedded.load(self.data)
        for number, (module, source) in enumerate(LIBRARIES.items()):
            with self.subTest(module), only_library(self.home / f"libraries{number}", module, source):
                self.assertEqual(gen_connectors.load_yaml_config(), {"mcp_servers": {"fromlibrary": {"url": "x"}}})

    def test_a_file_from_windows_is_read_by_the_python_of_hermes(self):
        (self.home / "config.yaml").write_bytes(b"\xef\xbb\xbf# caf\xe9\nmcp_servers: {}\n")
        with only_library(self.home / "libraries", "ruamel.yaml", LIBRARIES["ruamel.yaml"].replace("return {", "assert text.startswith('#')\n        return {")) as folder:
            ran = subprocess.run([sys.executable, str(ROOT / "hermes_dashboard" / "read_yaml.py"), str(self.home / "config.yaml")],
                                 env={**os.environ, "PYTHONPATH": str(folder)}, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr)

    def test_the_skills_that_came_with_hermes_are_not_custom(self):
        """A new agent has a dozen folders of built-in skills and no .gitignore: the map called every folder the agent's own."""
        for path, name in (("devops/docker", "docker"), ("devops/k8s", "kube"), ("mine", "mine"), ("research/arxiv", "arxiv"), ("research/own", "own")):
            (self.home / "skills" / path).mkdir(parents=True)
            (self.home / "skills" / path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n", encoding="utf-8")
        embedded.load(self.data)
        self.assertEqual(gen_connectors.our_skill_names(), ["devops", "mine", "research"], "without the list of Hermes nobody can tell")
        (self.home / "skills" / ".bundled_manifest").write_text("docker:0a\nkube:0b\narxiv:0c\n", encoding="utf-8")
        self.assertEqual(gen_connectors.our_skill_names(), ["mine", "research"])
        for name in (".hub", ".archive", "__pycache__"):      # what Hermes and Python keep beside the skills
            (self.home / "skills" / name).mkdir()
        self.assertEqual(gen_connectors.our_skill_names(), ["mine", "research"])


class TheClock(Case):
    def hours(self, yaml: str):
        (self.home / "config.yaml").write_text(yaml, encoding="utf-8")
        cfg = embedded.load(self.data)
        return common.tz().utcoffset(None), cfg.get("timezone.label")

    def test_the_zone_of_hermes(self):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("Asia/Kolkata")
        except Exception:  # noqa: BLE001 — Windows without tzdata has no zones to look up
            self.skipTest("no zone data on this machine")
        self.assertEqual(self.hours("timezone: Asia/Bangkok\n"), (timedelta(hours=7), "UTC+7"))
        self.assertEqual(self.hours("timezone: 'Asia/Kolkata'\n"), (timedelta(hours=5, minutes=30), "UTC+5:30"))

    def test_without_one_the_zone_of_the_machine(self):
        local = time.localtime().tm_gmtoff
        for yaml in ("model: x\n", "timezone: ''\n", "timezone: Mars/Olympus\n"):
            self.assertEqual(self.hours(yaml)[0], timedelta(seconds=local), yaml)

    def test_the_name_alone_is_enough_in_its_own_settings(self):
        """As the READMEs say. Without the offset beside it the pages were in UTC."""
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("Asia/Kolkata")
            there = timedelta(hours=5, minutes=30)
        except Exception:  # noqa: BLE001 — Windows without tzdata: the zone of the machine, and still not UTC
            there = timedelta(seconds=time.localtime().tm_gmtoff)
        self.data.mkdir(parents=True)
        for zone in ({"name": "Asia/Kolkata"}, "Asia/Kolkata"):
            (self.data / "dashboard.json").write_text(json.dumps({"timezone": zone}), encoding="utf-8")
            self.assertEqual(self.hours("model: x\n")[0], there, zone)

    def test_a_zone_in_its_own_settings_wins(self):
        self.data.mkdir(parents=True)
        (self.data / "dashboard.json").write_text(json.dumps({"timezone": {"name": "Asia/Tokyo", "offset_hours": 9, "label": "JST"}}),
                                                  encoding="utf-8")
        self.assertEqual(self.hours("timezone: Asia/Bangkok\n"), (timedelta(hours=9), "JST"))


class TheBill(Case):
    def test_the_key_brings_the_real_bill_of_a_claude_agent(self):
        (self.home / "config.yaml").write_text("model:\n  provider: anthropic\n  default: claude-x\n", encoding="utf-8")
        self.assertEqual(embedded.load(self.data).get("providers.primary.cost_cache"), "")
        os.environ["ANTHROPIC_ADMIN_KEY"] = "made-up"
        cfg = embedded.load(self.data)
        asked = {}

        def run(cmd, env=None, **kw):
            asked.update(env)
            return types.SimpleNamespace(returncode=0, stderr="", stdout="")
        with mock.patch.object(build.subprocess, "run", side_effect=run):
            build.run_collectors(cfg)
        self.assertEqual(asked.get("ANTHROPIC_ADMIN_KEY"), "made-up")
        # the collector writes where the page reads
        out = subprocess.run([sys.executable, "-c", "from hermes_dashboard.collectors import anthropic_cost as a; print(a.CACHE)"],
                             env={**os.environ, **{k: v for k, v in asked.items() if k.startswith("HERMES")}, "PYTHONPATH": str(ROOT)},
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(Path(out), cfg.path_in_home(cfg.get("providers.primary.cost_cache")))
        self.assertIn(self.data, Path(out).parents)


class HTTPException(Exception):
    def __init__(self, status_code, detail=""):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class APIRouter:
    """Keeps the handlers by method and path. FastAPI itself is not installed for these tests; contract/ has the real one."""

    def __init__(self):
        self.routes = {}

    def get(self, path):
        return lambda fn: self.routes.setdefault(("GET", path), fn)

    def post(self, path):
        return lambda fn: self.routes.setdefault(("POST", path), fn)


class TheBackend(Case):
    """The plugin as it is delivered: the tree of tools/build_plugin.py, its plugin_api.py and a real build."""

    @classmethod
    def setUpClass(cls):
        import build_plugin
        tmp = tempfile.TemporaryDirectory(prefix="hd-test-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name) / "hermes-agent-dashboard"
        build_plugin.write(cls.root)

    def setUp(self):
        super().setUp()
        sdk = types.ModuleType("hermes_sdk.services")
        sdk.DashboardServices = sdk.Services = object
        web = types.ModuleType("fastapi")
        web.APIRouter, web.HTTPException = APIRouter, HTTPException
        fake = mock.patch.dict(sys.modules, {"fastapi": web, "hermes_sdk": types.ModuleType("hermes_sdk"), "hermes_sdk.services": sdk})
        fake.start()
        self.addCleanup(fake.stop)
        spec = importlib.util.spec_from_file_location("agent_pages_api", self.root / "dashboard" / "plugin_api.py")
        self.api = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):       # what is found in the tree later came from the build
            spec.loader.exec_module(self.api)
        self.key = None
        self.own = types.SimpleNamespace(data_dir=self.data, profile_home=self.home, process_role="gateway",
                                         secrets=types.SimpleNamespace(get=lambda name: self.key))
        self.routes = self.api.dashboard_backend.build_router(types.SimpleNamespace(services=self.own)).routes

    def get(self, path, **kw):
        return self.routes["GET", path](**kw)

    def rebuild(self, **kw):
        return self.routes["POST", "/rebuild"](**kw)

    def finished(self, **kw):
        for _i in range(600):
            now = self.get("/status", **kw)
            if not now["building"]:
                return now
            time.sleep(0.1)
        self.fail("the build did not end")

    def test_from_nothing_to_a_page(self):
        self.assertEqual(self.get("/page/{name}", name="index"), {"built_at": 0.0, "old": True, "building": False, "error": "", "html": ""})
        self.assertTrue(self.rebuild()["building"])
        done = self.finished()
        self.assertEqual(done["error"], "")
        self.assertAlmostEqual(done["built_at"], time.time(), delta=60)
        self.assertIn('<html lang="en"', self.get("/page/{name}", name="index")["html"])
        # nothing was compiled into the tree a reviewer has read
        self.assertEqual([f for f in files(self.root) if f.endswith(".pyc")], [])

    def test_the_build_runs_the_engine_of_the_plugin(self):
        """Python looks into the current folder first: a gateway started next to another hermes_dashboard, or a stray json.py, ran that."""
        elsewhere = self.home / "elsewhere"
        (elsewhere / "hermes_dashboard").mkdir(parents=True)
        (elsewhere / "hermes_dashboard" / "__init__.py").write_text("raise SystemExit('a stranger')", encoding="utf-8")
        (elsewhere / "json.py").write_text("raise SystemExit('a stranger')", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(elsewhere)
        self.rebuild()
        self.assertEqual(self.finished()["error"], "")

    def test_only_its_own_pages_are_given_out(self):
        self.data.mkdir(parents=True)
        (self.data / "secret.html").write_text("no", encoding="utf-8")
        for name, lang in (("../secret", "en"), ("secret", "en"), ("index", "../../secret"), ("index", "tlh")):
            with self.assertRaises(HTTPException) as no:
                self.get("/page/{name}", name=name, lang=lang)
            self.assertEqual(no.exception.status_code, 404)

    def test_the_language_of_hermes_is_the_one_that_is_built(self):
        """Nine languages take nine times as long, and eight of them nobody reads."""
        self.rebuild(lang="de")
        self.assertEqual(self.finished(lang="de")["error"], "")
        self.assertEqual({p.name for p in (self.data / "pages").glob("*.html")}, {"index.de.html", "connectors.de.html"})
        self.assertIn('<html lang="de"', self.get("/page/{name}", name="index", lang="de")["html"])
        self.assertEqual((self.get("/status")["old"], self.get("/status")["built_at"]), (True, 0.0), "there is no English page yet")
        for call in (lambda: self.rebuild(lang="tlh"), lambda: self.get("/status", lang="../x")):
            with self.assertRaises(HTTPException) as no:
                call()
            self.assertEqual(no.exception.status_code, 404)

    def test_a_language_chosen_during_a_build_gets_its_turn(self):
        """The engine lets one build at a time into a folder: a second one was sent away, and the page stayed empty with an error."""
        self.rebuild(lang="de")
        self.assertTrue(self.rebuild(lang="ru")["building"])
        for lang in ("de", "ru"):
            self.assertEqual(self.finished(lang=lang)["error"], "")
            self.assertIn(f'<html lang="{lang}"', self.get("/page/{name}", name="index", lang=lang)["html"])

    def test_two_requests_start_one_build(self):
        go, ran = threading.Event(), []

        def run(*a, **kw):
            ran.append(1)
            go.wait(20)
            return types.SimpleNamespace(returncode=0, stderr="", stdout="")
        with mock.patch.object(self.api.subprocess, "run", side_effect=run):
            self.rebuild()
            self.rebuild()
            go.set()
            self.finished()
        self.assertEqual(len(ran), 1)

    def test_a_failed_build_keeps_the_page_and_says_why(self):
        (self.data / "pages").mkdir(parents=True)
        (self.data / "pages" / "index.html").write_text("yesterday", encoding="utf-8")
        (self.data / "dashboard.json").write_text("{ not json", encoding="utf-8")
        self.rebuild()
        self.assertIn("dashboard.json", self.finished()["error"])
        self.assertEqual(self.get("/page/{name}", name="index")["html"], "yesterday")
        (self.data / "dashboard.json").unlink()
        self.rebuild()
        self.assertEqual(self.finished()["error"], "")

    def test_a_build_that_another_one_kept_out_is_not_a_success(self):
        (self.data / "pages").mkdir(parents=True)
        with build._BuildLock(self.data / "pages") as other:
            self.assertTrue(other.held)
            self.rebuild()
            self.assertIn("another build", self.finished()["error"])
        self.rebuild()
        self.assertEqual(self.finished()["error"], "")

    def test_a_build_that_was_killed_does_not_block_the_next(self):
        """Hermes was restarted in the middle of a build: "another build" was the answer for the next fifteen minutes."""
        pages = self.data / "pages"
        pages.mkdir(parents=True)
        subprocess.run([sys.executable, "-c", "import os, sys; from pathlib import Path; from hermes_dashboard import build; "
                        "lock = build._BuildLock(Path(sys.argv[1])).__enter__(); assert lock.held; os._exit(0)", str(pages)],
                       env={**os.environ, "PYTHONPATH": str(ROOT)}, check=True)
        self.rebuild()
        self.assertEqual(self.finished()["error"], "")

    def test_any_failure_of_the_build_is_told(self):
        """An error nobody expected ended the thread: no page, no word, and an empty panel."""
        with mock.patch.object(self.api.subprocess, "run", side_effect=ValueError("embedded null byte")):
            self.rebuild()
            self.assertIn("embedded null byte", self.finished()["error"])

    def test_a_log_that_cannot_be_written_is_not_a_failed_build(self):
        (self.data / "build.log").mkdir(parents=True)
        self.rebuild()
        self.assertEqual(self.finished()["error"], "")

    def test_the_gateway_is_running_only_if_it_is_the_gateway_that_asks(self):
        """`hermes serve` gives out the same page while the gateway may be down."""
        for role, words in (("gateway", "running"), ("serve", "unknown")):
            self.own.process_role = role
            self.rebuild()
            self.assertEqual(self.finished()["error"], "")
            self.assertRegex(self.get("/page/{name}", name="index")["html"], r"Gateway</div><div class=\"v\">" + words)

    def test_an_old_page_is_called_old_by_the_clock_of_the_server(self):
        (self.data / "pages").mkdir(parents=True)
        page = self.data / "pages" / "index.html"
        self.assertTrue(self.get("/status")["old"], "no page at all")
        page.write_text("x", encoding="utf-8")
        self.assertFalse(self.get("/status")["old"])
        os.utime(page, (time.time() - 3600,) * 2)
        self.assertTrue(self.get("/status")["old"])

    def test_the_keys_of_the_agent_do_not_reach_the_build(self):
        seen = {}

        def run(cmd, env=None, **kw):
            seen.update(env)
            return types.SimpleNamespace(returncode=0, stderr="", stdout="")
        self.key = "made-up-admin"
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "x1", "TELEGRAM_BOT_TOKEN": "x2", "HERMES_PASSWORD": "x3", "PYTHONPATH": "x4",
                                          "HERMES_DASHBOARD_ANTHROPIC_COST_CSV": "x9", "GITHUB_PAT": "x5", "DATABASE_URL": "x6", "SLACK_WEBHOOK_URL": "x7", "SENTRY_DSN": "x8"}), \
                mock.patch.object(self.api.subprocess, "run", side_effect=run):
            self.rebuild()
            self.finished()
        self.assertFalse({f"x{n}" for n in range(1, 10)} & set(seen.values()))
        self.assertEqual(seen["PYTHONPATH"].split(os.pathsep)[0], str(self.root))
        self.assertNotIn("x4", seen["PYTHONPATH"].split(os.pathsep))
        self.assertEqual(seen["HERMES_HOME"], str(self.home))
        self.assertEqual(seen["ANTHROPIC_ADMIN_KEY"], "made-up-admin")

    def test_the_build_gets_the_yaml_library_of_hermes(self):
        """Hermes keeps its libraries apart from its Python, and 1.1 has ruamel.yaml in place of PyYAML: a bare process finds neither."""
        for number, (module, source) in enumerate(LIBRARIES.items()):
            with self.subTest(module), only_library(self.home / f"libraries{number}", module, source) as folder:
                seen = {}

                def run(cmd, env=None, **kw):
                    seen.update(env)
                    return types.SimpleNamespace(returncode=0, stderr="", stdout="")
                with mock.patch.object(self.api.subprocess, "run", side_effect=run):
                    self.rebuild()
                    self.finished()
                self.assertEqual(seen["PYTHONPATH"].split(os.pathsep), [str(self.root), str(folder)])

    def test_switched_off_for_this_agent_is_an_answer(self):
        class Off:
            @property
            def services(self):
                raise RuntimeError("Plugin 'hermes-agent-dashboard' is not active in this profile")
        routes = self.api.dashboard_backend.build_router(Off()).routes
        for call in (routes["GET", "/status"], routes["POST", "/rebuild"], lambda: routes["GET", "/page/{name}"](name="index")):
            with self.assertRaises(HTTPException) as no:
                call()
            self.assertEqual(no.exception.status_code, 409)


class TheTree(unittest.TestCase):
    def test_it_holds_what_the_page_needs_and_nothing_of_the_core(self):
        import build_plugin
        tree = build_plugin.tree()
        for name in ("gen_config.py", "memory_export.py"):          # one imports the core of Hermes, the other runs a file of another plugin
            self.assertNotIn("hermes_dashboard/" + name, tree)
        for name in ("plugin.yaml", "__init__.py", "README.md", "LICENSE", "dashboard/manifest.json", "dashboard/plugin_api.py",
                     "desktop/plugin.js", "hermes_dashboard/build.py", "hermes_dashboard/locales/ru.json", "assets/style.css", "assets/embedded.css",
                     "hermes_dashboard/gen_settings_file.py", "hermes_dashboard/gen_memory_map.py", "assets/memory-map.css", "assets/memory-map.js"):
            self.assertIn(name, tree)
        for name, data in tree.items():
            if name.endswith(".py"):
                for module in re.findall(r"^\s*(?:from|import)\s+([\w.]+)", data.decode("utf-8"), re.M):
                    self.assertNotIn(module.split(".")[0], ("hermes_cli", "agent", "gateway", "tools", "hermes_state"), name)
        self.assertNotIn("hermes_dashboard/settings.py", tree)
        for picture in (ROOT / "plugin" / "screenshots").iterdir():
            self.assertEqual(tree["screenshots/" + picture.name], picture.read_bytes(), "a picture has no line endings to put right")
        readme = tree["README.md"].decode("utf-8")
        for link in re.findall(r"\]\(([^)#:]+)\)", readme):
            self.assertIn(link, tree, "the README of the plugin shows what the plugin has")
        self.assertIn(f'version: "{build_plugin.version()}"', tree["plugin.yaml"].decode())
        self.assertEqual(json.loads(tree["dashboard/manifest.json"])["version"], build_plugin.version())


if __name__ == "__main__":
    unittest.main()
