#!/usr/bin/env python3
"""List every English UI string the engine passes through _() so a locale file
can be checked for coverage:

    python tools/extract_strings.py            # all keys, one per line
    python tools/extract_strings.py ru         # what locales/ru.json lacks, and what is broken in it
    python tools/extract_strings.py all        # the same for every language, a line each
"""
from __future__ import annotations

import ast
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "hermes_dashboard"
TABLE_KEYS = {"TOOL_LABELS": 1, "STATUS_LABEL": 0, "DRIFT_LABEL": 1, "FLAG_LABEL": 0,
              "TOKEN_TYPE_LABELS": 1, "LABELS": 1}
# The forms of a countable phrase, where they are not the two of English; see i18n.pl()
FORMS = {"ru": 3, "ar": 6, "zh": 1, "zh-hant": 1, "ja": 1}
PLACEHOLDER = re.compile(r"\{\w*\}")
TAG = re.compile(r"</?(?:b|i|em|strong|code|a|span|small|br)\b[^>]*>")       # <name> in a text is a word


def call_keys(src: str) -> set[str]:
    """Every `_( "literal" )` argument, via the AST.

    A regex cannot do this: the long help texts are written as adjacent string
    literals across several lines, and a regex would capture only the first
    fragment — the locale would then hold a key that never appears at runtime,
    and the page would silently fall back to English while the coverage check
    reported success.
    """
    keys: set[str] = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return keys
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_" and node.args
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            keys.add(node.args[0].value)
    return keys


def collect() -> set[str]:
    keys: set[str] = set()
    for f in PKG.rglob("*.py"):
        s = f.read_text(encoding="utf-8")
        keys |= call_keys(s)
        for name in TABLE_KEYS:
            m = re.search(name + r"\s*=\s*\{(.*?)\n\}", s, re.S)
            if not m:
                continue
            for line in m.group(1).splitlines():
                # "key": ("Label", "css") / "key": "Label"  — labels are the values with spaces or capitals
                for pair in re.findall(r'"[^"]+"\s*:\s*\(?\s*"([^"]+)"', line):
                    keys.add(pair)
    keys.update(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
                 "w", "d", "h", "min", "no data", "since"])
    keys.update(schema_keys())
    keys.update(data_labels())
    return keys


def data_labels() -> set[str]:
    """Labels that reach _() as data: the default session sources and the windows of the quota cache."""
    sys.path.insert(0, str(ROOT))
    from hermes_dashboard.provider_status import WINDOW_LABELS
    from hermes_dashboard.config import DEFAULTS
    return set(DEFAULTS["sources"].values()) | set(WINDOW_LABELS.values())


def default_texts(lang: str) -> set[str]:
    """The {"en": …, "ru": …} texts of the defaults that do not have this language: Config.text() looks for the English one."""
    sys.path.insert(0, str(ROOT))
    from hermes_dashboard.config import DEFAULTS
    texts: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("en"), str) and node["en"] and lang not in node:
                texts.add(node["en"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(DEFAULTS)
    return texts


def schema_keys() -> set[str]:
    """Labels and help texts of the settings form (data, not _() call sites)."""
    sys.path.insert(0, str(ROOT))
    from hermes_dashboard.settings_schema import BUDGET_HELP, PAY_WAYS, SCHEMA
    out: set[str] = set()
    for section in SCHEMA:
        out.add(section["title"])
        for card in section["cards"]:
            out.update([card["title"], card.get("intro", ""), card.get("note", "")])
            for f in card["fields"]:
                out.add(f["label"])
                for opt in ("help", "add_label", "key_label", "val_label"):
                    if f.get(opt):
                        out.add(f[opt])
                out.add(f.get("unit", ""))
                for _v, text in f.get("options", []):
                    out.add(text)
                for sub in f.get("item", []):
                    out.add(sub["label"])
                    for _v, text in sub.get("options", []):
                        out.add(text)
    out.update(text for _v, text in PAY_WAYS)
    for unit, help_txt in BUDGET_HELP.values():
        out.update([unit, help_txt])
    # "" is a field without a unit; "%" and "$/1M" read the same in every language
    return {text for text in out if re.search("[a-z]", text)}


def load(lang: str) -> dict[str, str]:
    loc = PKG / "locales" / f"{lang}.json"
    return json.loads(loc.read_text(encoding="utf-8")) if loc.is_file() else {}


def missing(lang: str) -> list[str]:
    return sorted((collect() | default_texts(lang)) - set(load(lang)))


def broken(lang: str) -> list[str]:
    """Translations that lost a {parameter}, a tag or the space they are glued with, or have too few forms for i18n.pl()."""
    out = []
    for key, value in load(lang).items():
        if key != key.rstrip() and value == value.rstrip() and not value.endswith("。"):
            out.append(f"the space at the end is lost: {key!r} → {value!r}")
        english, forms = key.split("|"), value.split("|")
        countable = len(english) == 2       # twelve parts are the months
        if len(forms) != (FORMS.get(lang, 2) if countable else len(english)):
            out.append(f"{len(forms)} forms: {key} → {value}")
            continue
        for i, form in enumerate(forms):
            for rx in (PLACEHOLDER, TAG):
                found, wanted = Counter(rx.findall(form)), [Counter(rx.findall(k)) for k in (english if countable else english[i:i + 1])]
                # "no facts", "one fact", "two facts" are words in Arabic: such a form may do without the number
                spelled = countable and lang == "ar" and i < 3 and rx is PLACEHOLDER
                if found not in wanted and not (spelled and found + Counter({"{n}": 1}) in wanted):
                    out.append(f"{'parameter' if rx is PLACEHOLDER else 'tag'} lost: {key} → {form}")
    return out


def main() -> int:
    if sys.argv[1:] == ["all"]:
        langs = sorted(p.stem for p in (PKG / "locales").glob("*.json"))
        for lang in langs:
            print(f"{lang:8} {len(missing(lang)):5} missing {len(broken(lang)):5} broken")
        return int(any(missing(lang) or broken(lang) for lang in langs))
    if len(sys.argv) > 1:
        lang = sys.argv[1]
        lacks, bad = missing(lang), broken(lang)
        for line in lacks + bad:
            print(line)
        print(f"# {len(lacks)} missing of {len(collect() | default_texts(lang))}, {len(bad)} broken", file=sys.stderr)
        return 1 if lacks or bad else 0
    for k in sorted(collect()):
        print(k)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
