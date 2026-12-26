"""Every language Hermes has: English, Chinese (two scripts), Japanese, Arabic, Russian, French, German, Spanish.

Whoever switches Hermes to one of them reads the dashboard in it: no phrase is left in English, no number is lost in a
translation, and dates, numbers, plural forms, marks and the direction of the text are those of the language.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tools"), str(Path(__file__).resolve().parent)]

import extract_strings  # noqa: E402
import hermes_words  # noqa: E402,F401 — no Hermes of this machine is asked
import test_memory_map as mmap  # noqa: E402
from test_chinese import CODE, foreign  # noqa: E402
from test_language import CONF, PageCase, Shown  # noqa: E402

from hermes_dashboard import build, common, config, gen_connectors, history, i18n, render, settings  # noqa: E402

HERMES = {"en", "zh", "zh-hant", "ja", "ar", "ru", "fr", "de", "es"}      # apps/desktop/src/i18n/languages.ts, v1.1.1
NEW = sorted(HERMES - {"en", "ru", "zh"})
LETTERS = {"ja": r"[\u3040-\u30ff\u4e00-\u9fff]", "zh-hant": r"[\u4e00-\u9fff]", "ar": r"[\u0600-\u06ff]"}
# Characters only the simplified script has, among those a text about an agent cannot do without
SIMPLIFIED = set("个们这来时对设开关长门问间没无为实现应该运务动态权级费额总数据库记规则错误报缓读写连链图层历险网络语边远选择备复启终结显检验证经过还进达请响执频计划标题类线组织统")


def table(lang: str) -> dict:
    return json.loads((i18n.LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


class Case(unittest.TestCase):
    def setUp(self):
        self.addCleanup(i18n.set_lang, "en")


class TheTables(Case):
    def test_the_engine_and_the_plugin_have_the_languages_of_hermes(self):
        self.assertEqual(set(i18n.available()), HERMES)
        script = (ROOT / "plugin" / "desktop" / "plugin.js").read_text(encoding="utf-8")
        strings = script[script.index("const STRINGS"):script.index("const isKey")]
        self.assertEqual(set(re.findall(r"^  '?([\w-]+)'?: \{$", strings, re.M)), HERMES)
        for block in re.split(r"^  '?[\w-]+'?: \{$", strings, flags=re.M)[1:]:
            self.assertEqual(re.findall(r"(?:^ +|', |`, )(\w+): ", block, re.M),
                             ["title", "refresh", "building", "first", "built", "failed", "unavailable", "again", "large", "enable", "older"])

    def test_every_phrase_is_translated_and_whole(self):
        """The check a session runs by hand is the one that fails here: tools/extract_strings.py <lang>."""
        for lang in sorted(HERMES - {"en"}):
            with self.subTest(lang):
                self.assertEqual(extract_strings.missing(lang), [], "no translation")
                self.assertEqual(extract_strings.broken(lang), [], "a parameter, a tag or a plural form is lost")

    def test_nothing_is_kept_for_a_phrase_that_is_gone(self):
        for lang in NEW:
            self.assertEqual(sorted(set(table(lang)) - extract_strings.collect() - extract_strings.default_texts(lang)), [], lang)

    def test_the_check_sees_what_is_wrong(self):
        found = {}
        for value in ("{n} Fakten", "{n} Fakt|Fakten", "{n} Fakt|{n} Fakten|{n} Fakten", "{n} Fakt|{n} Fakten"):
            with mock.patch.object(extract_strings, "load", return_value={"{n} fact|{n} facts": value}):
                found[value] = len(extract_strings.broken("de"))
        self.assertEqual(list(found.values()), [1, 1, 1, 0])
        for value, wrong in ((".", 1), (". ", 0), ("。", 0)):      # it stands between two sentences
            with mock.patch.object(extract_strings, "load", return_value={". ": value}):
                self.assertEqual(len(extract_strings.broken("fr")), wrong, value)
        with mock.patch.object(extract_strings, "load", return_value={"<b>{n}</b> of {m}": "{n} von {m}", "On <b>{t}</b>": "Am <b>{d}</b>"}):
            self.assertEqual(len(extract_strings.broken("de")), 2)
            self.assertIn("Overview", extract_strings.missing("de"))
        with mock.patch.object(extract_strings, "load", return_value={"{n} fact|{n} facts": "لا حقائق|حقيقة واحدة|حقيقتان|{n} حقائق|{n} حقيقة|{n} حقيقة"}):
            self.assertEqual(extract_strings.broken("ar"), [], "none, one and two are words in Arabic")

    def test_a_phrase_is_in_its_own_script(self):
        for lang, letters in LETTERS.items():
            left = [k for k, v in table(lang).items() if not re.search(letters, v) and foreign([("", re.sub(r"\{\w+\}", "", v))], {"billing", "chat", "no"})]
            self.assertEqual(left, [], lang)
        self.assertEqual([v for v in table("zh-hant").values() if set(v) & SIMPLIFIED], [], "simplified characters")
        self.assertEqual([v for lang in ("de", "es", "fr") for v in table(lang).values() if re.search(r"[\u0400-\u06ff\u3040-\u9fff]", v)], [])

    def test_a_translation_is_not_the_english_phrase(self):
        """A copy counts as translated for the tool and is English for the reader. Short ones may really be the same: Status, Plan."""
        for lang in ("de", "es", "fr"):
            same = [k for k, v in table(lang).items() if v == k and len(re.findall(r"[a-z]{3,}", re.sub(r"\{\w+\}|<[^>]+>", "", k))) > 2]
            self.assertEqual(same, [], lang)

    def test_no_invisible_marks_in_the_files(self):
        """A reviewer and the scan of Hermes stop at them. The page gets its isolates when it is written."""
        for path in [*i18n.LOCALES.glob("*.json"), ROOT / "plugin" / "desktop" / "plugin.js", *(ROOT / "hermes_dashboard").glob("*.py")]:
            self.assertNotRegex(path.read_text(encoding="utf-8"), "[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]", path.name)


class NumbersAndDates(Case):
    def written(self, lang):
        i18n.set_lang(lang)
        day = datetime(2026, 12, 24, 14, 30)
        return (common.num(1234567), common.fmt_usd(12.5), common.fmt_tok(1_500_000),
                i18n.date_fmt(day), i18n.date_fmt(day, "%d.%m %H:%M"), i18n.date_fmt(day, "%d.%m.%Y"))

    def test_each_language_writes_its_own_way(self):
        old = ("1\u00a0234\u00a0567", "$12.50", "1.5M")
        self.assertEqual({lang: self.written(lang) for lang in sorted(HERMES)}, {
            "en": (*old, "24.12", "24.12 14:30", "24.12.2026"),
            "ru": (*old, "24.12", "24.12 14:30", "24.12.2026"),
            "zh": ("1,234,567", "$12.50", "1.5M", "12-24", "12-24 14:30", "2026-12-24"),
            "zh-hant": ("1,234,567", "$12.50", "1.5M", "12/24", "12/24 14:30", "2026/12/24"),
            "ja": ("1,234,567", "$12.50", "1.5M", "12/24", "12/24 14:30", "2026/12/24"),
            "ar": ("1,234,567", "$12.50", "1.5M", "24/12", "24/12 14:30", "24/12/2026"),
            "de": ("1.234.567", "$12,50", "1,5M", "24.12.", "24.12. 14:30", "24.12.2026"),
            "es": ("1.234.567", "$12,50", "1,5M", "24/12", "24/12 14:30", "24/12/2026"),
            "fr": ("1\u202f234\u202f567", "$12,50", "1,5M", "24/12", "24/12 14:30", "24/12/2026"),
        })

    def test_the_change_of_a_week_too(self):
        """It is worked out before the first language is chosen, and every language got it with an English point."""
        change = {"input7d": (2_500_000, 1_000_000), "facts": (3, None)}
        i18n.set_lang("de")
        self.assertIn("+1,5M", history.badges(change)["input7d"])
        self.assertEqual(history.badges(change)["facts"], "")

    def test_a_part_of_a_price_too(self):
        """A week of a subscription is $4.67, and a comma stands in it where the language has one."""
        from hermes_dashboard import gen_usage
        for lang, said in (("en", "$4.67"), ("de", "$4,67"), ("fr", "$4,67"), ("ja", "$4.67")):
            i18n.set_lang(lang)
            self.assertEqual((gen_usage._amount(20 * 7 / 30), gen_usage._amount(20)), (said, "$20"), lang)

    def test_plural_forms(self):
        def chosen(lang, forms, numbers):
            i18n.set_lang(lang)
            return [i18n.pl(n, forms) for n in numbers]
        self.assertEqual(chosen("fr", "{n} jour|{n} jours", (0, 1, 2)), ["0 jour", "1 jour", "2 jours"])
        self.assertEqual(chosen("de", "{n} Tag|{n} Tage", (0, 1, 2)), ["0 Tage", "1 Tag", "2 Tage"])
        self.assertEqual(chosen("en", "{n} day|{n} days", (0, 1, 2)), ["0 days", "1 day", "2 days"])
        self.assertEqual(chosen("ja", "{n} 日", (0, 1, 2)), ["0 日", "1 日", "2 日"])
        self.assertEqual(chosen("ar", "z|1|2|few {n}|many {n}|other {n}", (0, 1, 2, 3, 10, 11, 99, 100, 102, 103, 111)),
                         ["z", "1", "2", "few 3", "few 10", "many 11", "many 99", "other 100", "other 102", "few 103", "many 111"])


class Marks(Case):
    """What the code puts between two phrases, and what the browser would turn around."""

    def written(self, lang, html):
        i18n.set_lang(lang)
        return i18n.punctuate(html)

    def test_german_has_one_full_stop_after_a_date(self):
        self.assertEqual(self.written("de", "<p>Bis zum <b>24.12.</b>. Danach am 25.12..</p>"), "<p>Bis zum <b>24.12.</b> Danach am 25.12.</p>")
        self.assertEqual(self.written("de", '<p style="margin:0 5 T">Seit 14 Min.. Dann 30 T, 5 %…</p>'), '<p style="margin:0 5 T">Seit 14\u00a0Min. Dann 30\u00a0T, 5\u00a0%…</p>')

    def test_french_has_a_space_before_the_tall_marks(self):
        self.assertEqual(self.written("fr", '<b>x</b>: Requêtes: 3; prêt ! Voir « le journal » <i title="Requêtes: 3">Agent: nuit</i> 10:30 &amp; plus'),
                         '<b>x</b>\u202f: Requêtes\u202f: 3; prêt\u202f! Voir «\u202fle journal\u202f» <i title="Requêtes\u202f: 3">Agent: nuit</i> 10:30 &amp; plus')
        three = i18n.pl(3, i18n._("{n} layer|{n} layers"))
        self.assertEqual(i18n.punctuate(f"<b>{three}:</b> a, <i>{three} : b</i>"), f"<b>{three}\u202f:</b> a, <i>{three}\u202f: b</i>", "with a number in it, and one space only")

    def test_japanese_has_marks_as_wide_as_its_letters(self):
        self.assertEqual(self.written("ja", "<p>セッション, <b>メモリ</b>: 3 件 (今日). 完了</p>"), "<p>セッション、<b>メモリ</b>：3 件（今日）。完了</p>")

    def test_traditional_chinese_has_them_too(self):
        self.assertEqual(self.written("zh-hant", "<p>工作階段, <b>記憶</b>: 3 個 (今天). 完成</p>"), "<p>工作階段，<b>記憶</b>：3 個（今天）。完成</p>")

    def test_arabic_keeps_paths_prices_and_dates_together(self):
        """Without help "~/.hermes" is shown as "hermes./~" and "−5%" as "5%−" in a line that runs to the left."""
        got = self.written("ar", '<p title="الكلفة: $12.50">اقرأ ~/.hermes/config.yaml, ثم 24/12 14:30 (−5% &amp; 3 ملفات) →</p>')
        plain = re.sub("[\u2066\u2069]", "", got)
        self.assertEqual(plain, '<p title="الكلفة: $12.50">اقرأ ~/.hermes/config.yaml، ثم 24/12 14:30 (−5% &amp; 3 ملفات) ←</p>')
        for held in ("$12.50", "~/.hermes/config.yaml", "24/12 14:30", "−5% &amp; 3"):
            self.assertIn(f"\u2066{held}\u2069", got)

    def test_arabic_marks_stay_with_the_arabic(self):
        """The "/" of "الطرفية / shell" moved behind the shell, and the full stop of an English sentence before its first word."""
        for text, held in (("الطرفية / shell", "shell"), ("الرؤية/OCR: ضمن", "OCR"), ("/memory pending أو", "/memory pending"),
                           ("Speaks answers, out loud.", "Speaks answers, out loud."), ("الوكيل في plugins/.", "plugins/"),
                           ("اشتراك $20/شهر", "$20"), ("نحو 1.2M+ رمز", "1.2M+"),
                           ("قنوات: Signal, iMessage (Photon), IRC. تُفعّل", "Signal, iMessage (Photon), IRC")):
            got = self.written("ar", f"<p>{text}</p>")
            self.assertEqual(re.findall("\u2066(.*?)\u2069", got), [held], text)
            self.assertEqual(re.sub("[\u2066\u2069]", "", got), f"<p>{text}</p>")

    def test_arabic_reads_a_date_before_the_number_after_it(self):
        """"since 18/03/2026: 3 of 10" held as one run shows the 3 where a reader from the right begins, and the date after it."""
        for text, held in (("منذ 18/03/2026: 3 من 10", []), ("منذ 18/03 14:05: 3 من 10", ["18/03 14:05"]), ("فوق $5.00: 3.", ["$5.00"]),
                           ("منذ 25/05/2026: 8 × $20.", ["8 × $20"]), ("خطأ في line 5: command not found", ["line 5: command not found"])):
            got = self.written("ar", f"<p>{text}</p>")
            self.assertEqual(re.findall("\u2066(.*?)\u2069", got), held, text)
            self.assertEqual(re.sub("[\u2066\u2069]", "", got), f"<p>{text}</p>")

    def test_a_chain_in_arabic_begins_with_its_first_name(self):
        """The whole chain was held together as one run from the left, with its arrows turned: the last reserve was read as the first."""
        got = self.written("ar", "<p>Claude Sonnet → Gemini (paid) → Gemini (free key)</p>")
        self.assertEqual(got, "<p>\u2066Claude Sonnet\u2069 ← \u2066Gemini (paid)\u2069 ← \u2066Gemini (free key)\u2069</p>")

    def test_in_arabic_a_mark_stays_between_the_words_it_divides(self):
        """"— provider returned 503" held with its dash shows the dash behind the last word; "(paid)" came before the name it is about."""
        for text, want in (("— provider returned 503", "— \u2066provider returned 503\u2069"), ("· 4 LLM", "· \u20664 LLM\u2069"),
                           ("نموذج Gemini Flash (paid)", "نموذج \u2066Gemini Flash (paid)\u2069"), ("المجموع 3 (IRC)", "المجموع 3 (\u2066IRC\u2069)"),
                           ("استُخدم 33% من", "استُخدم \u206633%\u2069 من")):
            self.assertEqual(self.written("ar", f"<p>{text}</p>"), f"<p>{want}</p>")

    def test_a_long_number_is_not_broken_between_two_lines(self):
        for lang in sorted(HERMES):
            i18n.set_lang(lang)
            self.assertNotRegex(i18n.number("1,234,567"), r"\d \d", lang)

    def test_the_words_of_the_memory_drawing_fit_their_boxes(self):
        """An SVG does not wrap: a longer line runs over the frame of its box, and in English over the edge of the drawing."""
        source = (ROOT / "hermes_dashboard" / "gen_memory.py").read_text(encoding="utf-8")
        boxes = re.findall(r"out \+= box\((.*?)\n", source)
        words = {key for one in boxes for key in re.findall(r'_\("([^"]+)"\)', one)} | set(re.findall(r'<text class="ms"[^>]*>\{esc\(_\("([^"]+)"\)\)', source))
        words |= {"who you are, your ways", "profile and references"}
        self.assertGreater(len(words), 15, "the drawing is no longer read by this test")
        for lang in sorted(HERMES - {"ja", "zh", "zh-hant"}):        # a character there is as wide as two letters, and a word is short
            i18n.set_lang(lang)
            for key in words:
                self.assertLessEqual(len(i18n._(key)), 25, (lang, key, i18n._(key)))

    def test_arrows_in_arabic_point_the_way_the_text_runs(self):
        """The page turns every arrow of a phrase, so a file that has turned one itself gets it back the wrong way."""
        i18n.set_lang("ar")
        english = [k for k in i18n._table if "→" in k]
        self.assertTrue(english)
        for key in english:
            self.assertNotIn("→", i18n.punctuate(f"<p>{i18n._(key)}</p>"), key)

    def test_the_settings_are_not_called_like_the_config(self):
        """They stand side by side in the menu: Config is the one of Hermes, Settings are those of the dashboard."""
        for lang in sorted(HERMES):
            i18n.set_lang(lang)
            self.assertNotEqual(i18n._("Settings"), i18n._("Config"), lang)

    def test_a_tab_is_called_by_its_name(self):
        """A text that sends the reader to a tab names it as the tab is named."""
        for tab, key in (("Cost", "The day of the first payment. From it the Cost tab counts what the subscription has cost over all time; empty: it is left out of that total."),
                         ("Cost", "Added to the 30-day total on the Cost tab."), ("Automation", "The night job has a problem, see Automation.")):
            for lang in sorted(HERMES):
                i18n.set_lang(lang)
                self.assertRegex(i18n._(key), rf"(?<!\w){re.escape(i18n._(tab))}(?!\w)" if lang not in ("zh", "zh-hant", "ja", "ar") else re.escape(i18n._(tab)), f"{lang}: {key}")

    def test_a_reason_ends_where_the_page_ends_the_sentence(self):
        """The page adds the full stop, or "; " and the next one."""
        for key in ("the snapshot has a format this dashboard does not know",
                    "<b>Holographic</b> — single facts with trust and history; the ones that fit are recalled before a reply"):
            for lang in sorted(HERMES):
                i18n.set_lang(lang)
                self.assertNotRegex(i18n._(key), r"[.。]$", f"{lang}: {key}")

    def test_what_is_kept_stays_as_it_is(self):
        for lang in sorted(HERMES - {"en"}):
            for html in ('<code>~/.hermes: a, b</code>', '<script>var a = {"x": "a → b, c"}</script>', '<p class="mm-t">чай, tea: الشاي, 5</p>', '<i style="width:5%;color:red"></i>'):
                self.assertEqual(self.written(lang, html), html, lang)


class ThePages(PageCase):
    """The agent of test_language.py, whose owner writes Russian, in every new language and in English beside it."""
    HOST = {"dot": "var(--ok)", "gwt": "—", "sync": "—", "sha": "7", "commit": "7"}
    # Words that are the same in these languages, or names
    SAME = re.compile(r"\b(?:Gateway|Status|Plan|Prompt|Agent|Skill|Tokens?|Tools?|Cron|Codex|Claude|OpenRouter|Gemini|Hermes|Dreaming|Holographic|Telegram)\b|gpt-test|hermes-agent-dashboard|hermes agent|openai-codex|claude-\S+|vendor/\S+")

    def words(self, text, lang=None):
        """How many English words a piece has, without names, without the names of files and settings, and without the
        phrases that are spelled alike in the language: "Terminal / shell" is French too."""
        for phrase in sorted((k for k, v in (table(lang) if lang else {}).items() if k == v), key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", "", text)
        return len(re.findall(r"[A-Za-z]{3,}", CODE.sub("", self.SAME.sub("", text))))

    def in_language(self, lang):
        conf = json.loads(json.dumps(CONF))
        conf["i18n"] = {"default": lang, "languages": [lang]}
        self.use(conf)
        i18n.set_lang("en")     # as in a process that has just started
        out = self.home / f"public-{lang}"
        with mock.patch.object(build, "run_collectors"), mock.patch.object(build.sysinfo, "gateway_state", return_value="active"):
            build.build_all(self.cfg, None, out)
        return (out / "index.html").read_text(encoding="utf-8")

    def test_no_phrase_of_the_english_page_is_left(self):
        own = {"Home agent", "Sheets / Drive / Docs"}       # the owner's caption, the names of Google

        def phrases(html):
            return {t for _w, t in Shown(html).pieces if self.words(t) > 1} - own
        english = phrases(self.in_language("en"))
        self.assertGreater(len(english), 100)
        for lang in NEW:
            with self.subTest(lang):
                html = self.in_language(lang)
                left = {t for t in phrases(re.sub("[\u2066\u2069\u202f]", "", html)) & english if self.words(t, lang) > 1}
                self.assertEqual(sorted(left), [])
                self.assertIn(f'<html lang="{i18n.HTML_LANG.get(lang, lang)}"' + (' dir="rtl">' if lang == "ar" else ">"), html)

    def test_the_words_of_other_alphabets_are_translated_everywhere(self):
        """Pieces glued of a phrase and a number slip through the comparison above. Here every Latin word has to be a name."""
        for lang in LETTERS:
            with self.subTest(lang):
                html = re.sub("[\u2066\u2069]", "", self.in_language(lang))
                own = {"gpt-test", "openai-codex", "gone", "speak", "terminal", "memory", "messages", "knowledge", "pending", "home", "agent"}
                self.assertEqual(foreign(Shown(html).pieces, own), [])

    def test_the_memory_map_and_the_capability_map(self):
        def texts(html):
            html = re.sub(r"<(script|style).*?</\1>", "", re.sub("[\u2066\u2069\u202f]", "", html), flags=re.S)
            return {" ".join(html_lib.unescape(t).split()) for t in re.findall(r">([^<]+)<", html)}
        cfg, data = mmap.cfg_for(mmap.new_home()), mmap.rich_snapshot()
        own = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', json.dumps(data, ensure_ascii=False)))

        def both(lang):
            i18n.set_lang(lang)
            return texts(i18n.punctuate(build.gen_memory_map.view(cfg, data))), texts(i18n.punctuate(gen_connectors.build_page(cfg, lang, self.HOST)))
        english = both("en")
        for lang in NEW:
            for before, after in zip(english, both(lang)):
                left = [t for t in before & after if self.words(t, lang) > 1 and t.strip("← ") not in own]
                self.assertEqual(left, [], lang)


class TheSettingsPage(PageCase):
    def page_in(self, lang, conf):
        path = self.home / "dashboard" / "dashboard.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(conf), encoding="utf-8")
        i18n.set_lang(lang)
        return settings.build_page(settings.State(config.load_config(str(path))), lang, ThePages.HOST)

    def test_it_is_in_the_language(self):
        def phrases(html):
            html = re.sub(r"<textarea.*?</textarea>|<option.*?</option>|placeholder=\"[^\"]*\"", "", html, flags=re.S).replace(str(self.home), "~")
            return {t for _w, t in Shown(re.sub("[\u2066\u2069\u202f]", "", html)).pieces if ThePages.words(self, t) > 1}
        conf = json.loads(json.dumps(CONF))
        conf["i18n"] = {"default": "en", "languages": sorted(HERMES)}
        english = phrases(self.page_in("en", conf))
        self.assertGreater(len(english), 100)
        for lang in NEW:
            with self.subTest(lang):
                html = self.page_in(lang, conf)
                self.assertEqual(sorted(t for t in phrases(html) & english if ThePages.words(self, t, lang) > 1), [])
                self.assertIn(' dir="rtl">' if lang == "ar" else ">", html[:90])

    def test_the_words_of_the_owner_are_in_the_fields_as_they_stand(self):
        """What is in a field is saved: a mark made wide or an isolate put around a name would end up in dashboard.json."""
        name = 'Дом: 家族, (二) "a" → $5 24.12..'
        for lang in sorted(HERMES):
            conf = {"agent": {"name": name, "config_repo_label": name}, "i18n": {"default": lang, "languages": ["en", lang]}}
            html = self.page_in(lang, conf)
            values = [html_lib.unescape(v) for v in re.findall(r'<input[^>]* value="([^"]*)"', html)]
            self.assertGreaterEqual(values.count(name), 2, lang)

    SAME = ThePages.SAME


class TheDirection(Case):
    def test_only_arabic_runs_to_the_left(self):
        cfg = config.Config({})
        for lang in sorted(HERMES):
            i18n.set_lang(lang)
            for base in ("index", "connectors", "settings"):
                self.assertEqual('dir="rtl"' in render.head(cfg, "x", lang, base)[:60], lang == "ar", (lang, base))

    def test_the_page_can_mirror_itself(self):
        """A rule for the left side stays on the left when the text runs from the right: the accent of a tile, a number in a table."""
        for name in ("style.css", "memory-map.css", "embedded.css"):
            css = re.sub(r"/\*.*?\*/", "", (ROOT / "assets" / name).read_text(encoding="utf-8"), flags=re.S)
            css = re.sub(r"\[dir=rtl\][^}]*\}", "", css)
            left = re.findall(r"(?<![\w-])(?:(?:margin|padding|border)-(?:left|right)|left|right)\s*:[^;}]+|text-align:(?:left|right)", css)
            self.assertEqual(left, [], name)

    def test_drawings_and_code_do_not_mirror(self):
        """The coordinates of a drawing are written from the left: turned round, its words ran out of it. And a path is read from the left."""
        css = re.sub(r"/\*.*?\*/", "", (ROOT / "assets" / "style.css").read_text(encoding="utf-8"), flags=re.S)
        rtl = dict(re.findall(r"(?m)^\[dir=rtl\] ([^{\n]+)\{([^}]*)\}", css))
        self.assertIn("direction:ltr", rtl.get(".dg svg", ""))
        self.assertIn("direction:ltr", " ".join(rule for what, rule in rtl.items() if re.search(r"\bcode\b", what)))
        for lang in ("zh-Hant", "ja", "ar"):
            self.assertRegex(css, rf":root:lang\({lang}\)\{{--f-cjk:", "the letters of the language have no font of their own")


class TheNames(Case):
    def test_the_longer_names_of_a_language(self):
        for code, lang in (("zh-CN", "zh"), ("zh_Hans", "zh"), ("ZH", "zh"), ("zh-TW", "zh-hant"), ("zh_HK", "zh-hant"), ("zh-Hant-TW", "zh-hant"), ("de", "de")):
            self.assertEqual(i18n.canonical(code), lang)

    def test_a_separate_installation_has_three_until_it_asks_for_more(self):
        self.assertEqual(config.Config({}).languages, ["en", "ru", "zh"])
        cfg = config.Config({"i18n": {"default": "de", "languages": ["de", "ar", "zh-TW"]}})
        self.assertEqual((cfg.languages, cfg.validate()), (["de", "ar", "zh-hant"], []))
        self.assertEqual(re.findall(r'href="([^"]+)">([^<]+)<', render.lang_switch(cfg, "de")),
                         [("index.html", "DE"), ("index.ar.html", "العربية"), ("index.zh-hant.html", "繁體")])

    def test_the_captions_of_the_defaults_have_every_language(self):
        """They are {"en", "ru", "zh"} in config.py; a German page showed them in English."""
        cfg = config.Config({})
        legend = cfg.get("cron.default_category.legend")
        for lang in NEW:
            i18n.set_lang(lang)
            self.assertNotEqual(cfg.text(legend, lang), legend["en"], lang)
        self.assertEqual(cfg.text({"en": "Words of the owner"}, "de"), "Words of the owner")


if __name__ == "__main__":
    unittest.main()
