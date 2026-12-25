"""The page has to be readable: text the eye can pick out from its background, letters that are
not too small, and a token chart whose columns show the tokens and not the cache behind them.

Colours and sizes are read from assets/style.css itself, the chart from the page as it is built.
"""
from __future__ import annotations

import colorsys
import html as html_lib
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_usage, i18n  # noqa: E402

CSS = re.sub(r"/\*.*?\*/", "", (ROOT / "assets" / "style.css").read_text(encoding="utf-8"), flags=re.S)
# (selectors, declarations) of every rule; the header of an @media block is not a rule
RULES = [([re.sub(r"\s+", " ", s).strip() for s in sel.split(",")],
          {k.strip(): v.strip() for k, _sep, v in (d.partition(":") for d in body.split(";") if ":" in d)})
         for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)]


def variables(theme: str) -> dict:
    """The custom properties in force: the dark block is the default, light and print override it."""
    dark, light, printed = (next(d for s, d in RULES if s == sel) for sel in (
        [":root", "[data-theme=dark]"], ["[data-theme=light]"], [":root", "[data-theme=dark]", "[data-theme=light]"]))
    return {"dark": dark, "light": {**dark, **light}, "print": {**dark, **light, **printed}}[theme]


def rgba(value: str, env: dict) -> tuple:
    """(r, g, b, alpha) of a CSS colour, 0..1; var() is followed."""
    m = re.fullmatch(r"var\((--[\w-]+)\)", value)
    if m:
        return rgba(env[m.group(1)], env)
    if value.startswith("#"):
        h = value[1:] if len(value) == 7 else "".join(c * 2 for c in value[1:])
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1.0,)
    r, g, b, a = (float(x) for x in re.fullmatch(r"rgba\(([^)]*)\)", value).group(1).split(","))
    return r / 255, g / 255, b / 255, a


def over(top: tuple, below: tuple) -> tuple:
    a = top[3]
    return tuple(top[i] * a + below[i] * (1 - a) for i in range(3)) + (1.0,)


def contrast(a: tuple, b: tuple) -> float:
    """WCAG 2 contrast ratio of two opaque colours."""
    def lum(c):
        r, g, b = (x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in c[:3])
        return .2126 * r + .7152 * g + .0722 * b
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def declared(prop: str, *selectors: str) -> str:
    """The value the first of `selectors` that sets `prop` gives it; most specific first, as in the cascade."""
    for want in selectors:
        found = [d[prop] for sels, d in RULES if want in sels and prop in d]
        if found:
            return found[-1]
    raise AssertionError(f"no rule sets {prop} for {selectors}")


class ContrastTests(unittest.TestCase):
    """4.5:1 is the WCAG AA minimum for small text, and all the secondary text is small."""

    def readable(self, theme: str, ink: str, *layers: str):
        env = variables(theme)
        below = rgba(layers[0], env)
        for layer in layers[1:]:
            below = over(rgba(layer, env), below)
        ratio = contrast(rgba(ink, env), below)
        self.assertGreaterEqual(ratio, 4.5, f"{theme}: {ink} on {' + '.join(layers)} is {ratio:.2f}:1")

    def test_secondary_text_is_readable_on_every_surface(self):
        for theme in ("dark", "light", "print"):
            for surface in ("--void", "--tile", "--tile2", "--rail", "--edge3"):
                with self.subTest(theme=theme, surface=surface):
                    self.readable(theme, "var(--ink3)", f"var({surface})")

    def test_text_on_a_tinted_background_is_readable(self):
        """A tint eats contrast: what is readable on a plain card may not be on a coloured band."""
        chip = [d["background"] for s, d in RULES if s == [".cfhead .cfhd"] and "background" in d]
        spots = {
            "config map, group summary": (declared("color", ".cfhead .cfhm"), declared("background", ".cfhead td")),
            "config map, drift count": (declared("color", ".cfhead .cfhd"), declared("background", ".cfhead td"), *chip),
            "diagram, caption in the main node": (declared("fill", ".dg .nd-hub~.kd", ".dg .kd"),
                                                  declared("fill", ".dg .nd-hub")),
            "diagram, note in the main node": (declared("fill", ".dg .nd-hub~.ms", ".dg .ms"),
                                               declared("fill", ".dg .nd-hub")),
            "table header": (declared("color", "th"), declared("background", "th")),
            "neutral badge": (declared("color", ".tg.id"), declared("background", ".tg.id")),
            "unchanged delta": (declared("color", ".dlt-0"), declared("background", ".dlt-0")),
        }
        for theme in ("dark", "light", "print"):
            for name, (ink, *tints) in spots.items():
                for card in ("var(--tile)", "var(--tile2)"):
                    with self.subTest(theme=theme, spot=name, card=card):
                        self.readable(theme, ink, card, *tints)
            for badge in (".p-ok", ".p-part", ".p-avail", ".p-no"):
                with self.subTest(theme=theme, spot="badge " + badge):
                    self.readable(theme, declared("color", badge), "var(--tile)", declared("background", badge))
            for part in (".r", ".d"):   # the model in use: a green tint over the list's own background
                with self.subTest(theme=theme, spot="active model" + part):
                    self.readable(theme, declared("color", ".chainv .lnk.act " + part, ".chainv .lnk " + part),
                                  declared("background", ".chainv"), "var(--ok-bg)")

    def test_colours_made_for_lines_are_not_used_for_text(self):
        dim = re.compile(r"var\(--(lime-dim|flow-dim|edge\d?|line\d?|cyan-lt)\)")
        self.assertEqual([(s, d["color"]) for s, d in RULES if dim.search(d.get("color", ""))], [])


# Text drawn inside the diagrams: its size is in units of the drawing and scales with it.
SVG_TEXT = {".dg .ms", ".dg .kd", ".dg .lb", ".dg .lbc", ".dg .lba", ".dg .lbd"}


class FontSizeTests(unittest.TestCase):
    def test_no_text_is_smaller_than_11px(self):
        sizes = []
        for sels, d in RULES:
            for prop in ("font-size", "font"):
                m = re.search(r"(?:^|\s)([\d.]+)(px|pt)", d.get(prop, ""))
                if m:
                    sizes.append((float(m.group(1)) * (4 / 3 if m.group(2) == "pt" else 1), sels))
        self.assertGreater(len(sizes), 100, "the sizes were not read from the file")
        self.assertEqual([(px, s) for px, s in sizes if px < 11 and not set(s) <= SVG_TEXT], [])


class TokenChartTests(HomeCase):
    def chart(self) -> str:
        card = gen_usage.build()[1].split("Tokens by day · 30 days", 1)[1]
        return card[:card.index("Activity · 30 days")]

    def draw(self, *days) -> str:
        """days: (days ago, input, output with reasoning, reasoning, cache)."""
        self.sql("DELETE FROM sessions")
        for ago, i, o, r, c in days:
            self.session(f"d{ago}", ago=ago * DAY, input_tokens=i, output_tokens=o, reasoning_tokens=r,
                         cache_read_tokens=c)
        return self.chart()

    @staticmethod
    def plot(card: str) -> tuple:
        """(height of the plot in px, the columns as [(class, px), ...], their tooltips)."""
        m = re.search(r'<div class="stack"(?: style="height:(\d+)px")?>(.*?)<div class="sparx">', card, re.S)
        height = int(m.group(1) or re.match(r"\d+", declared("height", ".stack")).group())
        cols = re.findall(r'<div class="stc(?: z)?" title="([^"]*)">(.*?)</div>', m.group(2))
        return (height,
                [[(c, int(h)) for c, h in re.findall(r'<i class="(\w+)" style="height:(\d+)px"', segs)] for _t, segs in cols],
                [html_lib.unescape(t) for t, _s in cols])

    @staticmethod
    def scale(card: str) -> list:
        """[(px above the floor, tokens)] of the scale lines."""
        unit = {"": 1, "K": 1_000, "M": 1_000_000}
        return [(int(px), float(n) * unit[u]) for px, n, u in
                re.findall(r'class="gl" style="bottom:(\d+)px"><b>([\d.]+)([KM]?)</b>', card)]

    @staticmethod
    def tiles(card: str) -> dict:
        return dict(re.findall(r'<div class="uml">([^<]*)</div><div class="umv">([^<]*)</div>', card))

    def test_today_is_the_owners_day_and_not_the_servers(self):
        """-12 and +14 are 26 hours apart, so at any moment one of them has another date than this machine."""
        for hours in (-12, 0, 14):
            with self.subTest(offset=hours):
                self.use(dict(self.conf, timezone={"offset_hours": hours}))
                _height, cols, tips = self.plot(self.draw((0, 60_000, 40_000, 0, 0)))
                self.assertEqual([i for i, col in enumerate(cols) if any(px for _c, px in col)], [29], tips[-1])

    def test_a_session_without_a_model_call_is_not_spend_here_either(self):
        self.session("idle", calls=0, input_tokens=5_000_000)
        self.session("real", calls=1, input_tokens=1_000)
        self.assertNotIn("5.0M", self.chart())

    def test_cache_does_not_flatten_the_columns(self):
        """Cache is 20 times the rest on an ordinary day; the rest is what the owner came to see."""
        height, cols, _tips = self.plot(self.draw((1, 60_000, 40_000, 10_000, 2_000_000),
                                                  (3, 20_000, 10_000, 0, 600_000)))
        tallest = max(sum(px for cls, px in col if cls != "sc") for col in cols)
        self.assertGreater(tallest, height / 2)
        self.assertLessEqual(tallest, height + 1)

    def test_a_column_ends_where_the_scale_says(self):
        for peak in (90, 1_300, 125_000, 990_000, 1_240_000, 12_600_000):
            with self.subTest(peak=peak):
                card = self.draw((1, peak // 2, peak - peak // 2, peak // 10, peak * 20), (2, peak // 2, 0, 0, 0))
                height, cols, _tips = self.plot(card)
                lines = self.scale(card)
                self.assertEqual([px for px, _n in lines], [height, height // 2],
                                 "the top of the scale and its half are labelled")
                top = lines[0][1]
                self.assertAlmostEqual(lines[1][1], top / 2)
                self.assertIn(f"{top:.1e}"[:3], {"1.0", "2.0", "2.5", "5.0"}, "a round number at the top")
                drawn = sorted((sum(px for _c, px in col) for col in cols), reverse=True)
                self.assertGreater(drawn[0], height / 2)
                self.assertAlmostEqual(drawn[0] * top / height, peak, delta=2 * top / height)
                self.assertAlmostEqual(drawn[1] * top / height, peak // 2, delta=2 * top / height)

    def test_peak_and_average_are_of_what_is_drawn(self):
        tiles = self.tiles(self.draw((1, 60_000, 60_000, 10_000, 2_400_000), (3, 120_000, 60_000, 0, 600_000)))
        self.assertEqual(next(v for k, v in tiles.items() if k.startswith("Peak")), "180K",
                         "the busiest day by input and output, not the one with the most cache")
        self.assertEqual(tiles["Avg per day"], "10K", "300K over 30 days")

    def test_the_cache_is_still_told_as_a_number(self):
        card = self.draw((1, 60_000, 40_000, 10_000, 2_000_000), (4, 0, 0, 0, 300_000))
        tiles = self.tiles(card)
        self.assertEqual(tiles.get("Cache · 30d"), "2.3M")
        self.assertEqual(tiles.get("Total with cache · 30d"), "2.4M")
        self.assertIn("Cache is not drawn", text(card))
        self.assertIn("2.3M tokens were read from cache, 96% of everything processed", text(card))
        _h, cols, tips = self.plot(card)
        self.assertIn("cache 2.0M", next(t for t in tips if "100K" in t))
        only_cache = next(k for k, t in enumerate(tips) if "300K" in t)
        self.assertEqual(cols[only_cache], [], "a day of nothing but cache has no column")

    def test_an_empty_month_has_no_scale(self):
        card = self.draw()
        _height, cols, _tips = self.plot(card)
        self.assertEqual((len(cols), sum(cols, [])), (30, []))
        self.assertEqual(self.scale(card), [])

    def test_the_legend_and_the_columns_share_their_colours(self):
        card = self.draw((1, 60_000, 40_000, 10_000, 2_000_000))
        drawn = {cls for col in self.plot(card)[1] for cls, _px in col}
        legend = re.findall(r'<span class="dot (\w+)"></span>([^<]+)</i>', card)
        self.assertEqual({cls for cls, _name in legend}, drawn)
        self.assertEqual([name for _cls, name in legend], ["Input", "Answer", "Reasoning"])
        for cls, _name in legend:
            self.assertEqual(declared("background", ".stc ." + cls), declared("background", ".spleg ." + cls))

    def test_reasoning_is_a_lighter_shade_of_the_answer(self):
        """Amber means paid or an incident on this page, so reasoning may not wear it."""
        for theme in ("dark", "light", "print"):
            with self.subTest(theme=theme):
                env = variables(theme)
                answer, reasoning = (colorsys.rgb_to_hls(*rgba(declared("background", ".stc ." + c), env)[:3])
                                     for c in ("so", "sr"))
                self.assertLess(abs(answer[0] - reasoning[0]) * 360, 15, "the same hue")
                self.assertGreater(reasoning[1], answer[1] + .1, "lighter")

    def test_the_chart_and_the_recognition_card_speak_the_language_of_the_page(self):
        """Every word goes through the translation table; a word that bypasses it stays English in Russian."""
        class Marked(dict):
            def get(self, key, default=None):
                return "‹" + key + "›"
        self.session("d1", ago=HOUR, input_tokens=60_000, output_tokens=40_000, reasoning_tokens=10_000)
        with mock.patch.object(i18n, "_lang", "xx"), mock.patch.object(i18n, "_table", Marked()):
            usage, analytics = gen_usage.build()
        card = analytics[analytics.index("Tokens by day"):analytics.index("Activity · 30 days")]
        legend = card[card.index('class="spleg"'):card.index('class="umrow"')]
        words = re.findall(r"</span>([^<]*)</i>", legend)
        self.assertGreaterEqual(len(words), 3)
        tips = [t for t in self.plot(card)[2] if "60K" in t]
        self.assertEqual(len(tips), 1)
        for w in words + tips:
            self.assertRegex(w, r"^‹.*›$")
        self.assertIn("‹Vision / OCR›", usage)


if __name__ == "__main__":
    unittest.main()
