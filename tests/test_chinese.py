"""The Chinese page is Chinese, and it is there for whoever asks for it.

The agent is the one of test_language.py, whose owner writes Russian. So a word in Latin letters on the
Chinese page is either a name (Telegram, cron, config.yaml) or a phrase nobody translated: every one is looked at,
not only the words of a list.
"""
from __future__ import annotations

import copy
import html as html_lib
import json
import re
import sys
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(Path(__file__).resolve().parent)]

import extract_strings  # noqa: E402
import test_memory_map as mmap  # noqa: E402
import hermes_words as hw
from test_language import CONF, DAY, PageCase, Shown  # noqa: E402

from hermes_dashboard import build, config, gen_connectors, i18n, render, settings  # noqa: E402

HAN = re.compile(r"[\u4e00-\u9fff]")

# What stays in Latin letters on a Chinese page: names of products, protocols and engines, and the few words the
# Chinese README keeps too. Anything else is a phrase nobody translated.
NAMES = set("""
    token cost cron crontab gateway hermes tirith dreaming holographic telegram line cli tui api stt tts ocr oauth mcp csv
    json llm ai pdf git utc url codex claude openrouter gemini anthropic openai google sheets drive docs calendar gmail
    chatgpt plus sql like fts5 systemd evals email fail-open fail-closed prompt id basic-auth web node python venv
    shell html http chromium shield flash sonnet sqlite ip js en ru zh ok gb hermes-agent-dashboard
    glm kimi minimax qwen stepfun
""".split())
# what the invented agent itself brings: its models, its jobs and the technical names of its tools
OWN = {"gpt-test", "openai-codex", "gone", "speak", "terminal"}
# file, setting, command and database names, versions, links: names whatever they are made of
CODE = re.compile(r"[\w<>*-]*(?:[./_=:][\w<>*-]+)+/?|\b\w+/(?!\w)|/\w+(?:\spending)?|--[\w-]+|\b[A-Z][A-Z0-9_]{2,}\b|\$?≈?\d[\w.%/]*|[\w-]*\d[\w-]*")
WORD = re.compile(r"[A-Za-z][A-Za-z-]+")


def foreign(pieces, names=frozenset()) -> list[str]:
    """Pieces with Latin words that are not names, as "view: words — the text around them"."""
    found = []
    for where, piece in pieces:
        words = sorted({w.lower() for w in WORD.findall(CODE.sub(" ", piece))} - NAMES - set(names))
        if words:
            found.append(f"{where}: {', '.join(words)} — {piece[:110]}")
    return sorted(set(found))


def chinese_conf() -> dict:
    conf = copy.deepcopy(CONF)
    conf["i18n"] = {"default": "zh", "languages": ["zh"]}
    conf["agent"]["tagline"]["zh"] = "家里的智能体"
    conf["security"]["shield_bullets"] = {"zh": ["不要把密码发到聊天里"]}
    conf["security"]["evals_bullets"] = {"zh": ["带有他人指令的邮件"]}
    return conf


class ChinesePageTests(PageCase):
    conf = chinese_conf()
    lang = "zh"
    own = ("Василиса", "家里的智能体", "Дайджест новостей", "Сторож сканера", "带有他人指令的邮件", "Codex", "OpenRouter")

    HOST = {"dot": "var(--ok)", "gwt": "运行中", "sync": "—", "sha": "7", "commit": "7"}

    def assertChinese(self, html: str):
        found = foreign(Shown(html).pieces, OWN | {"memory", "messages", "knowledge", "pending"})
        self.assertEqual(found, [], "\nNot Chinese on the Chinese page:\n" + "\n".join(found))
        self.assertIn('<html lang="zh-CN">', html)

    def test_every_view_speaks_chinese(self):
        self.assertChinese(self.page())

    def test_when_things_go_wrong_too(self):
        self.bill(age_days=40)
        hw.keys(self.home, openai_codex=[hw.SIGNED_OUT])
        quota = json.loads((self.home / "cache" / "quota.json").read_text(encoding="utf-8"))
        self.write("cache/quota.json", json.dumps({**quota, "fetched_at": self.iso(5 * DAY)}))
        self.assertChinese(self.page())

    def test_the_capability_map(self):
        """An agent with something in every section; config.yaml is given parsed, PyYAML is not on every machine."""
        self.write("plugins/voice/plugin.yaml", "name: voice\n")
        self.write("skills/recipes/SKILL.md", "# x\n")
        installed = {
            "mcp_servers": {"google_workspace": {"command": "uvx"}, "notion": {"command": "npx", "enabled": False}},
            "platforms": {"telegram": {"enabled": True}, "discord": {"enabled": False}}, "plugins": {"enabled": ["voice"]},
            "model": {"provider": "openai-codex", "default": "gpt-test"}, "fallback_providers": [{"provider": "gemini", "model": "gemini-2.5-flash"}],
            "stt": {"provider": "openai"}, "tts": {"provider": "openai"}, "browser": {"engine": "chromium"}, "web": {"search_backend": "tavily"}}
        i18n.set_lang("zh")
        with mock.patch.object(gen_connectors, "load_yaml_config", return_value=installed):
            html = gen_connectors.build_page(self.cfg, "zh", self.HOST)
        shown = Shown(html).pieces
        everything = " ".join(t for _w, t in shown)
        for section in ("能力地图", "数据连接器", "插件与桥接", "渠道", "网络访问"):
            self.assertIn(section, everything, "a section is missing: its words are not checked")
        self.assertEqual(foreign(shown, OWN | {"platforms", "default", "discord", "notion", "npx", "uvx", "recipes", "voice", "tavily", "workspace", "enabled", "auto"}
                                 | {w.lower() for name, _key in gen_connectors.CHANNELS.values() for w in re.findall(r"[A-Za-z-]+", name)}), [])

    def test_the_settings_page(self):
        i18n.set_lang("zh")
        path = self.home / "dashboard" / "dashboard.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(self.conf), encoding="utf-8")
        state = settings.State(config.load_config(str(path)))
        page = settings.build_page(state, "zh", self.HOST)
        page = re.sub(r"<textarea.*?</textarea>|<option.*?</option>|placeholder=\"[^\"]*\"", "", page, flags=re.S)
        page = page.replace(str(self.home), "~")
        shown = Shown(page).pieces
        self.assertIn("模型价格", " ".join(t for _w, t in shown))
        found = foreign(shown, OWN | {"index", "public", "systemctl", "is-active", "dashboard",
                                     "de", "es", "fr"})        # the languages to tick are named as in the switch: EN, RU, DE
        self.assertEqual(found, [], "\n".join(found))


class ChineseMemoryMapTests(unittest.TestCase):
    def test_the_map_speaks_chinese(self):
        """Its facts here are English, so the words of the page are looked for by what they are in English."""
        self.addCleanup(i18n.set_lang, "en")
        cfg, data = mmap.cfg_for(mmap.new_home()), mmap.rich_snapshot()
        self.addCleanup(mmap.tearDownModule)
        i18n.set_lang("en")
        english = build.gen_memory_map.view(cfg, data)
        i18n.set_lang("zh")
        chinese = build.gen_memory_map.view(cfg, data)
        own = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', json.dumps(data, ensure_ascii=False)))

        def texts(html):
            html = re.sub(r"<(script|style).*?</\1>", "", html, flags=re.S)
            return {" ".join(t.split()) for t in re.findall(r">([^<]+)<", html)} | set(
                re.findall(r'data-[a-z]+="([A-Z][a-z][^"]*)"', html))
        same = {t for t in texts(english) & texts(chinese) if re.search(r"[A-Za-z]{3}", t) and t not in own}
        left = foreign((("map", t) for t in same), {w.lower() for w in WORD.findall(own)})
        self.assertEqual(left, [])
        for words in ("需要你处理", "关联", "10 月 28 日"):
            self.assertIn(words, chinese)


class ChineseLocaleTests(unittest.TestCase):
    PLACEHOLDER = re.compile(r"\{\w*\}")
    TAG = re.compile(r"</?[a-z]+[^>]*>")

    @classmethod
    def setUpClass(cls):
        cls.table = json.loads((i18n.LOCALES / "zh.json").read_text(encoding="utf-8"))

    def test_every_key_is_translated(self):
        self.assertEqual(sorted(extract_strings.collect() - set(self.table)), [])

    def test_a_phrase_is_chinese(self):
        """A "translation" that repeats the key counts as translated for the tool and is English for the reader."""
        left = [k for k, v in self.table.items() if not HAN.search(v) and foreign([("", v)], {"billing", "chat", "what", "name"})]
        self.assertEqual(left, [])

    def test_placeholders_tags_and_forms_survive_translation(self):
        broken = []
        for key, value in self.table.items():
            forms = key.split("|")
            # one form for every number: a bar in the value would show the word "{n}" of a second form to nobody
            if value.count("|") != (0 if len(forms) == 2 else len(forms) - 1):
                broken.append(f"{key[:90]} → {value.count('|') + 1} forms")
            for form in value.split("|"):
                for rx in (self.PLACEHOLDER, self.TAG):
                    if Counter(rx.findall(form)) not in [Counter(rx.findall(k)) for k in forms]:
                        broken.append(f"{key[:90]} → {form[:90]}")
        self.assertEqual(broken, [])


INLINE = re.compile(r"</?(?:b|i|em|code|strong|a|span|small)\b[^>]*>")
GLUE = re.compile(r"[\u4e00-\u9fff”）][,.;:](?=\s|$|[\u4e00-\u9fff“])|[。，；：！？] (?!·)|[,;:] (?=[\u4e00-\u9fff“])|[\u4e00-\u9fff] ?\(| （")
DOTTED = re.compile(r"\b[0-3]\d\.(?:0\d|1[0-2])(?:\.20\d\d)?(?= |$|:)")


def sentences(html: str) -> list[str]:
    """The lines a reader sees, whole: a phrase is glued across <b> and <code>."""
    html = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
    titles = re.findall(r'(?:title|aria-label)="([^"]*)"', html)
    return [" ".join(html_lib.unescape(t).split()) for t in re.sub(r"<[^>]+>", "\n", INLINE.sub("", html)).split("\n") + titles if t.strip()]


class ChineseTypographyTests(PageCase):
    """The words were Chinese and what stood between them was not: "3, 辅助请求：12. 长聊天"."""
    conf = chinese_conf()
    lang = "zh"
    own = ("Василиса",)

    def test_the_marks_between_the_words_are_chinese(self):
        found = [f"{m.group(0)!r} — {t[max(0, m.start() - 30):m.end() + 30]}" for t in sentences(self.page()) for m in GLUE.finditer(t)]
        self.assertEqual(sorted(set(found)), [])

    def test_the_memory_map_too_but_not_the_words_of_the_owner(self):
        """A fact is shown as it is kept, and a line to copy into the chat is copied as it is kept."""
        home, own = mmap.new_home(), "喜欢茶, 咖啡 (不加糖). 很好"
        self.addCleanup(mmap.tearDownModule)
        data = mmap.rich_snapshot()
        data["FACTS"][0]["text"] = own
        data["ENT"][0]["aliases"] = ["Dima"]
        i18n.set_lang("zh")
        html = i18n.punctuate(build.gen_memory_map.view(mmap.cfg_for(home), data))
        self.assertIn(f">{own}</a>", html)
        self.assertNotIn(own.replace(", ", "，"), html)
        found = [t for t in sentences(html) if GLUE.search(t.replace(own, ""))]
        self.assertEqual(found, [])

    def test_code_settings_and_other_languages_are_left_alone(self):
        i18n.set_lang("zh")
        kept = ('<code>键: 值, 二</code>', '<script>var a = {"名": "一, 二"}</script>', '<p class="mm-t">茶, 咖啡</p>',
                '<section class="view" id="v-cfg"><td>你好, 世界</td></section>', "<p>运行 10:30, 3.5M token</p>", "<li>1. 打开页面</li>")
        for html in kept:
            self.assertEqual(i18n.punctuate(html), html)
        self.assertEqual(i18n.punctuate("<b>不同</b>: 只有 <b>3</b>, 其他 (2 个). 完"), "<b>不同</b>：只有 <b>3</b>，其他（2 个）。完")
        i18n.set_lang("ru")
        self.assertEqual(i18n.punctuate("<p>да, 茶, 咖啡</p>"), "<p>да, 茶, 咖啡</p>")

    def test_a_date_is_written_the_way_it_is_read(self):
        """24.12 reads as a number to a Chinese reader; the pages of one build do not share a format."""
        self.assertEqual(sorted({t[:60] for t in sentences(self.page()) if DOTTED.search(t)}), [])
        self.use({**self.conf, "i18n": {"default": "en", "languages": ["en", "zh"]}})
        hw.keys(self.home, openai_codex=[hw.LIMIT.format(left="1d 0h")])     # resting: its card names the hour it is back
        i18n.set_lang("en")     # as in a process that has just started
        with mock.patch.object(build, "run_collectors"), mock.patch.object(build.sysinfo, "gateway_state", return_value="active"):
            build.build_all(self.cfg, None, self.home / "public")
        pages = [(self.home / "public" / n).read_text(encoding="utf-8") for n in ("index.html", "index.zh.html")]
        self.assertTrue(any(DOTTED.search(t) for t in sentences(pages[0])), "English keeps day.month")
        self.assertEqual(sorted({t[:60] for t in sentences(pages[1]) if DOTTED.search(t)}), [])

    def test_the_year_comes_before_the_day(self):
        self.addCleanup(mmap.tearDownModule)
        i18n.set_lang("zh")
        c = build.gen_memory_map._Ctx(mmap.cfg_for(mmap.new_home()), mmap.rich_snapshot())
        self.assertEqual(c.d("2025-12-20"), "2025 年 12 月 20 日")
        i18n.set_lang("en")
        self.assertEqual(c.d("2025-12-20"), "20 December 2025")


class ThreeLanguagesTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.set_lang, "en")

    def links(self, cfg, lang, base):
        return re.findall(r'<a class="lsw( on)?" data-lang="(\w+)" href="([^"]+)">([^<]+)</a>', render.lang_switch(cfg, lang, base))

    def test_the_switch_has_three_languages_by_default(self):
        cfg = config.Config({})
        self.assertEqual(self.links(cfg, "zh", "index"),
                         [("", "en", "index.html", "EN"), ("", "ru", "index.ru.html", "RU"), (" on", "zh", "index.zh.html", "中文")])
        self.assertEqual([x[2] for x in self.links(cfg, "en", "connectors")],
                         ["connectors.html", "connectors.ru.html", "connectors.zh.html"])
        self.assertEqual([x[2] for x in self.links(cfg, "en", "settings")], ["?lang=en", "?lang=ru", "?lang=zh"])

    def test_the_build_writes_every_page_the_switch_leads_to(self):
        """No languages in dashboard.json: the pages come in three, and each can be reached from every other."""
        home = mmap.new_home()
        self.addCleanup(mmap.tearDownModule)
        pages, _log = mmap.build_pages(home, {"i18n": {}})
        self.assertEqual(set(pages), {f"{base}{suffix}.html" for base in ("index", "connectors") for suffix in ("", ".ru", ".zh")})
        for name, html in pages.items():
            hrefs = re.findall(r'<a class="lsw[^"]*" data-lang="\w+" href="([^"]+)"', html)
            self.assertEqual(len(hrefs), 3, name)
            self.assertLessEqual(set(hrefs), set(pages), name)

    def test_the_longer_names_of_chinese_mean_chinese(self):
        """README.zh-CN.md shows the code that people will write; it gave an English page that called itself zh-CN."""
        for code in ("zh-CN", "zh_CN", "ZH", "zh-Hans"):
            cfg = config.Config({"i18n": {"default": code, "languages": ["en", code]}})
            self.assertEqual((cfg.languages, cfg.validate()), (["zh", "en"], []), code)

    def test_two_languages_asked_for_stay_two(self):
        cfg = config.Config({"i18n": {"default": "en", "languages": ["en", "ru"]}})
        self.assertEqual([x[1] for x in self.links(cfg, "en", "index")], ["en", "ru"])
        self.assertEqual(cfg.validate(), [])

    def test_a_text_without_chinese_falls_back_to_english(self):
        cfg = config.Config({})
        for value in ({"en": "Command scanner", "ru": "Сканер команд"}, {"en": "Command scanner", "zh": ""}):
            self.assertEqual(cfg.text(value, "zh"), "Command scanner")
        self.assertEqual(cfg.list_text({"en": ["one"], "zh": []}, "zh"), ["one"])

    def test_every_text_the_engine_ships_has_all_languages(self):
        """The texts that do not live in locales/: pairs {"en": …, "ru": …} in the defaults and in the example."""
        def walk(node, path):
            if isinstance(node, dict):
                if "en" in node and "ru" in node:
                    self.assertEqual(bool(node["en"]), bool(node.get("zh")), f"{path} has no Chinese")
                for k, v in node.items():
                    walk(v, f"{path}.{k}")
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}]")
        example = json.loads((ROOT / "dashboard.example.json").read_text(encoding="utf-8"))
        walk(config.DEFAULTS, "DEFAULTS")
        walk(example, "example")
        self.assertEqual(config.DEFAULTS["i18n"]["languages"], ["en", "ru", "zh"])
        self.assertEqual(example["i18n"]["languages"], ["en", "ru", "zh"])


if __name__ == "__main__":
    unittest.main()
