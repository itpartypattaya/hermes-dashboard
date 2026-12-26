"""Tiny gettext-style i18n: English strings are the keys.

    from hermes_dashboard.i18n import _
    _("Sessions · 7 days")            # → translated for the active language

`locales/<lang>.json` maps English → translation; a missing entry falls back
to English, so a half-translated locale still renders. The active language is
process-wide (`set_lang`), because the build renders one language per pass and
generators are plain functions.

A language is its file in locales/ and, where it differs from English, its lines in the tables below: how it is
called, which way it runs, how it writes numbers and dates, its plural forms, its marks.
`python tools/extract_strings.py <lang>` lists what a file lacks.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from pathlib import Path
from typing import NamedTuple

LOCALES = Path(__file__).parent / "locales"
# What the switcher shows, for a language whose code says nothing to its reader; the others show the code
NAMES = {"zh": "中文", "zh-hant": "繁體", "ja": "日本語", "ar": "العربية"}
# The value of <html lang>, where the code alone does not say which script: a browser picks the glyphs by it
HTML_LANG = {"zh": "zh-CN", "zh-hant": "zh-Hant"}
RTL = {"ar"}


class Style(NamedTuple):
    day: str = "%d.%m"
    date: str = "%d.%m.%Y"
    decimal: str = "."
    thousands: str = "\u00a0"      # a number is not broken between two lines
    week: int = 0           # the day it begins with, 0 is Monday


STYLES = {
    "en": Style(week=6),
    "zh": Style("%m-%d", "%Y-%m-%d", ".", ","),
    "zh-hant": Style("%m/%d", "%Y/%m/%d", ".", ",", 6),
    "ja": Style("%m/%d", "%Y/%m/%d", ".", ",", 6),
    "ar": Style("%d/%m", "%d/%m/%Y", ".", ",", 5),
    "de": Style("%d.%m.", "%d.%m.%Y", ",", "."),
    "es": Style("%d/%m", "%d/%m/%Y", ",", "."),
    "fr": Style("%d/%m", "%d/%m/%Y", ",", "\u202f"),
}
_lang = "en"
_table: dict[str, str] = {}
_phrases: set[str] = set()      # French only: a colon the code has put after one of ours gets a space, one in the name of a job does not
_missing: set[str] = set()


def available() -> list[str]:
    langs = ["en"]
    for p in sorted(LOCALES.glob("*.json")):
        if p.stem != "en":
            langs.append(p.stem)
    return langs


def set_lang(lang: str, allowed: list[str] | None = None, default: str = "en") -> str:
    """Select a locale and return the effective language.

    ``lang`` may originate in a request, so callers handling untrusted input
    can pass the configured allowlist.  Returning the effective value makes it
    harder for a caller to validate one value and render another.
    """
    global _lang, _table, _phrases
    if allowed is not None:
        _lang = lang if lang in allowed else (default if default in allowed else allowed[0])
    else:
        _lang = lang or default
    _table = {}
    p = LOCALES / f"{_lang}.json"
    if _lang != "en" and p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _table = {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError):
            _table = {}
    _phrases = {_plain(part) for value in _table.values() for part in value.split("|")} if _lang == "fr" else set()
    return _lang


def lang() -> str:
    return _lang


def canonical(code) -> str:
    """zh-CN, zh_Hans and ZH are simplified Chinese; zh-TW, zh-HK and zh-Hant are traditional."""
    if re.fullmatch(r"zh[-_](hant|tw|hk|mo)([-_]\w+)*", str(code), re.I):
        return "zh-hant"
    return "zh" if re.fullmatch(r"zh([-_]\w+)*", str(code), re.I) else code


def name(code: str) -> str:
    """The language as the switcher and the settings form call it: EN, RU, 中文."""
    return NAMES.get(code, code.upper())


def _(s: str) -> str:
    if _lang == "en" or not s:
        return s
    t = _table.get(s)
    if t is None:
        _missing.add(s)
        return s
    return t


def missing() -> set[str]:
    """English keys requested without a translation in the current language."""
    return set(_missing)


def date_fmt(d, fmt: str = "%d.%m") -> str:
    """A date in numbers: 24.12 and 24.12.2026, in Chinese 12-24 and 2026-12-24."""
    style = STYLES.get(_lang, Style())
    fmt = fmt.replace("%d.%m.%Y", style.date) if "%d.%m.%Y" in fmt else fmt.replace("%d.%m", style.day)
    return d.strftime(fmt)


def first_weekday() -> int:
    return STYLES.get(_lang, Style()).week


def number(text: str) -> str:
    """A number written as Python writes it, "1,234" or "$12.50", the way the language does: "1.234", "$12,50"."""
    style = STYLES.get(_lang, Style())
    return text.translate({ord(","): style.thousands, ord("."): style.decimal})


def pl(n: int, forms: str) -> str:
    """Pick the plural form of an already translated "one|other" (en) key: "one|few|many" (ru),
    "zero|one|two|few|many|other" (ar), a single form (zh, ja)."""
    parts = forms.split("|")
    if len(parts) == 6:
        i = n if n < 3 else 3 if 3 <= n % 100 <= 10 else 4 if n % 100 >= 11 else 5
    elif len(parts) == 3:
        i = 0 if n % 10 == 1 and n % 100 != 11 else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2
    elif len(parts) == 2:
        i = 0 if n == 1 or (n == 0 and _lang == "fr") else 1
    else:
        i = 0
    return parts[i].format(n=n)


# ── the marks between phrases ─────────────────────────────────────────
# The code glues translated phrases with ", " and ": " in a hundred places. punctuate() makes them the marks of the
# language when the page is written.

# Shown as they are kept: code, settings, and the words of the owner (facts, lines to copy into the chat)
_VERBATIM = re.compile(r'<(script|style|textarea|code|pre|bdi)\b.*?</\1>|<section class="view" id="v-cfg">.*?</section>'
                       r'|<p class="mm-t">.*?</p>|<h2 class="mm-h1 fact">.*?</h2>', re.S)
_TAGS = r"((?:</?(?:b|i|em|code|strong|a|span|small)\b[^>]*>)*)"


def _east_asian(letters: str, full: str):
    """Marks as wide as a character, without the space of a Latin comma. `full`: what stands for , . ; and :"""
    wide = dict(zip(",.;:", full))
    rules = [(re.compile(rx), to) for rx, to in (
        # brackets first: a full stop after them is Chinese when they are
        (rf"(?<=[{letters}”]) ?\(([^()<>'\"]*)\)", r"（\1）"),
        # after a Chinese word; before one; a number that ends a sentence
        (rf"(?<=[{letters}”）]){_TAGS}([,.;:]){_TAGS}(?=\s|$|[<\"{letters}“])", lambda m: m[1] + wide[m[2]] + m[3]),
        (rf"([,;:]){_TAGS} {_TAGS}(?=[{letters}“])", lambda m: wide[m[1]] + m[2] + m[3]),
        (rf"(：\d+)\. (?=[{letters}])", r"\1。"),
        (rf"([{full}！？]){_TAGS} +{_TAGS}(?!·)", r"\1\2\3"),
        (rf" +{_TAGS}（", r"\1（"), (rf"）{_TAGS} +(?=[{letters}])", r"）\1"))]

    def marks(html: str) -> str:
        for rx, to in rules:
            html = rx.sub(to, html)
        return html
    return marks


# What a reader reads: the text between tags, and the attributes that are shown
_READ = re.compile(r'(?:\A|(?<=>))[^<>]+(?=<|\Z)|(?<= title=")[^"]+|(?<= aria-label=")[^"]+|(?<= placeholder=")[^"]+|(?<= data-label=")[^"]+')


def _german(html: str) -> str:
    """A date and an abbreviation end in a full stop of their own: "am 24.12.", and the sentence needs no second one. A unit
    stays on the line of its number."""
    html = re.sub(rf"(\b\d\d\.\d\d\.|\b(?:Min|Mon)\.){_TAGS}\.(?![\d.])", r"\1\2", html)
    return _READ.sub(lambda m: re.sub(r"(?<=\d) (?=(?:T|h|%|Min\.)(?!\w))", "\u00a0", m[0]), html)


def _french(html: str) -> str:
    """A narrow space, on which no line breaks, goes before ; : ! ? and inside « »."""
    def marks(m: re.Match) -> str:
        text = re.sub(r"(?<=\S)[ \u00a0](?=[;:!?»](?:\s|$|[.,)]))|(?<=«)[ \u00a0]", "\u202f", m[0])
        text = re.sub(r"^(?=[;:] )", "\u202f", text)
        return re.sub(r"[^;:·\u202f]+(?=[;:](?: |$))", lambda w: w[0] + "\u202f" if _plain(w[0]) in _phrases else w[0], text)
    return _READ.sub(marks, html)


def _plain(text: str) -> str:
    """A phrase without its numbers and the signs around it, to know it again on the page."""
    return re.sub(r"\{\w+\}|\d[\d.,\u202f]*", "#", html_lib.unescape(re.sub(r"<[^>]+>", "", text))).strip(" \u202f…⚠\ufe0f")


_ARABIC = r"\u0600-\u06ff"
# A run of other letters: a path, a command, a name, a price with its sign, a date with its time
_WORD = rf"[^\s{_ARABIC}()\[\]«»“”\"·|←→—\u2066-\u2069]+"
# a word in brackets inside a list belongs to it: Signal, iMessage (Photon), IRC
_FIGURE = r"[$€≈−+-]*\d[\d.,:/]*%?"
# figures and a colon are a run of their own: in "since 18/03: 3 of 10" the date is read first, and held together with the 3 it came second
# a name with a word in brackets after it: Gemini (paid). A lone figure takes none: the brackets after it belong to the sentence
_NAMED = rf"(?:{_WORD} )*?(?=[^\s{_ARABIC}]*[A-Za-z]){_WORD} \({_WORD}(?: {_WORD})*\)(?!,? {_WORD})"
_RUN = re.compile(rf"{_FIGURE}(?: {_FIGURE})*:(?=\s)|{_NAMED}|{_WORD}(?:(?: \({_WORD}(?: {_WORD})*\),?)? {_WORD})*")
_PLAIN = re.compile(r"\d[\d.,:/]*")       # reads the same without help; a "%" after it does not, once an Arabic letter came before
_LEADING = re.compile(r"\s*(?:[·—←→]\s+)*")      # what stands between this and the words before it
_STEP = re.compile(r"(\s+[←→]\s+)")      # a chain runs the way of the page, each of its names its own way


def _arabic(html: str) -> str:
    """Arabic marks; arrows that point the way the text runs; and every run of other letters held together, or the browser
    puts the "~" of ~/.hermes and the "$" of a price on the far side of it (Unicode isolates, UAX #9)."""
    def isolate(m: re.Match) -> str:
        # the marks around a run belong to the sentence, and so does a "/" or "+" between it and an Arabic word
        glued = r"[/+]?" if re.match(f"[{_ARABIC}]", m.string[m.start() - 1:m.start()]) else ""
        slash = "/?" if re.match(f"[{_ARABIC}]", m.string[m.end():m.end() + 1]) else ""
        before, run, after = re.fullmatch(rf"((?:[.,;:!?…]+ |[/+] )?{glued})(.*?)((?: [/+])?{slash}[.,;:!?…]*)", m[0]).groups()
        if _PLAIN.fullmatch(run) or not re.search(r"\w", run):
            return m[0]
        return before + "\u2066" + run + "\u2069" + after

    def marks(m: re.Match) -> str:
        text = html_lib.unescape(m[0]).translate({ord("→"): "←", ord("←"): "→"})
        if re.search(f"[{_ARABIC}]| · ", text):
            text = _RUN.sub(isolate, text)
        else:       # words of the owner: the full stop at the end is theirs too
            def hold(m: re.Match) -> str:
                return m[0] if _PLAIN.fullmatch(m[0]) or not re.search(r"\w", m[0]) else f"\u2066{m[0]}\u2069"
            lead = _LEADING.match(text)[0]
            text = lead + "".join(re.sub(r"[^\s←→](?:.*\S)?", hold, one, count=1, flags=re.S) for one in _STEP.split(text[len(lead):]))
        for latin, arabic in (",،", ";؛", "?؟"):
            text = re.sub(rf"(?:(?<=[{_ARABIC}])|^){re.escape(latin)}(?=\s|$)|{re.escape(latin)}(?=\s+[{_ARABIC}])", arabic, text)
        return html_lib.escape(text, quote=False).replace('"', "&quot;")
    return _READ.sub(marks, html)


_HAN = r"\u4e00-\u9fff"
_PUNCTUATE = {"zh": _east_asian(_HAN, "，。；："), "zh-hant": _east_asian(_HAN + "」』", "，。；："),
              "ja": _east_asian(r"\u3040-\u30ff々」』" + _HAN, "、。；："), "de": _german, "fr": _french, "ar": _arabic}


def punctuate(html: str) -> str:
    """The page with the marks of its language; what is shown as it is kept stays as it is."""
    marks = _PUNCTUATE.get(_lang)
    if marks is None:
        return html
    out, at = [], 0
    for m in _VERBATIM.finditer(html):
        out += [marks(html[at:m.start()]), m[0]]
        at = m.end()
    return "".join(out) + marks(html[at:])
