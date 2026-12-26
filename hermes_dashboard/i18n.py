"""Tiny gettext-style i18n: English strings are the keys.

    from hermes_dashboard.i18n import _
    _("Sessions · 7 days")            # → translated for the active language

`locales/<lang>.json` maps English → translation; a missing entry falls back
to English, so a half-translated locale still renders. The active language is
process-wide (`set_lang`), because the build renders one language per pass and
generators are plain functions.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

LOCALES = Path(__file__).parent / "locales"
# What the switcher shows, for a language whose code says nothing to its reader; the others show the code
NAMES = {"zh": "中文"}
# The value of <html lang>, where the code alone does not say which script: a browser picks the glyphs by it
HTML_LANG = {"zh": "zh-CN"}
_lang = "en"
_table: dict[str, str] = {}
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
    global _lang, _table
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
    return _lang


def lang() -> str:
    return _lang


def canonical(code) -> str:
    """zh-CN, zh_Hans and ZH are the one Chinese there is."""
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
    if _lang == "zh":
        fmt = fmt.replace("%d.%m.%Y", "%Y-%m-%d").replace("%d.%m", "%m-%d")
    return d.strftime(fmt)


# Shown as they are kept: code, settings, and the words of the owner (facts, lines to copy into the chat)
_VERBATIM = re.compile(r'<(script|style|textarea|code|pre|bdi)\b.*?</\1>|<section class="view" id="v-cfg">.*?</section>'
                       r'|<p class="mm-t">.*?</p>|<h2 class="mm-h1 fact">.*?</h2>', re.S)
_TAGS = r"((?:</?(?:b|i|em|code|strong|a|span|small)\b[^>]*>)*)"
_WIDE = dict(zip(",.;:", "，。；："))
_HAN = r"\u4e00-\u9fff"
_MARKS = [(re.compile(rx), to) for rx, to in (
    # brackets first: a full stop after them is Chinese when they are
    (rf"(?<=[{_HAN}”]) ?\(([^()<>'\"]*)\)", r"（\1）"),
    # after a Chinese word; before one; a number that ends a sentence
    (rf"(?<=[{_HAN}”）]){_TAGS}([,.;:]){_TAGS}(?=\s|$|[<\"{_HAN}“])", lambda m: m[1] + _WIDE[m[2]] + m[3]),
    (rf"([,;:]){_TAGS} {_TAGS}(?=[{_HAN}“])", lambda m: _WIDE[m[1]] + m[2] + m[3]),
    (rf"(：\d+)\. (?=[{_HAN}])", r"\1。"),
    (rf"([。，；：！？]){_TAGS} +{_TAGS}(?!·)", r"\1\2\3"),
    (rf" +{_TAGS}（", r"\1（"), (rf"）{_TAGS} +(?=[{_HAN}])", r"）\1"))]


def punctuate(html: str) -> str:
    """The marks between phrases, in Chinese. The code glues translated phrases with ", " and ": " in a hundred places,
    and a Chinese page showed them between characters."""
    if _lang != "zh":
        return html

    def marks(text: str) -> str:
        for rx, to in _MARKS:
            text = rx.sub(to, text)
        return text

    out, at = [], 0
    for m in _VERBATIM.finditer(html):
        out += [marks(html[at:m.start()]), m[0]]
        at = m.end()
    return "".join(out) + marks(html[at:])


def pl(n: int, forms: str) -> str:
    """Pick the plural form of an already translated "one|other" (en) or "one|few|many" (ru) key."""
    parts = forms.split("|")
    if len(parts) == 3:
        i = 0 if n % 10 == 1 and n % 100 != 11 else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2
    elif len(parts) == 2:
        i = 0 if n == 1 else 1
    else:
        i = 0
    return parts[i].format(n=n)
