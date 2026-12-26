#!/usr/bin/env python3
"""Redraw the README pictures from the demo agent.

    pip install playwright pillow pyyaml # only for this script; uses your installed Chrome
    python tools/make_screenshots.py     # writes docs/screenshots/<name>.<lang>.webp
    python tools/make_screenshots.py ru  # one language only

The demo invents everything except the host: disk, RAM, load, Gateway state and
crontab are read from the machine that builds it. A picture in a public repo must
not carry those, so here they are invented too.
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]

LAPTOP, PHONE = (1440, 900), (390, 844)
# name, address inside the page, element to scroll to, theme, window
SHOTS = [
    ("overview", "index", "", "", "light", LAPTOP),
    ("cost", "index", "cost", "", "dark", LAPTOP),
    ("memory-map", "index", "mmap/graph", "", "light", LAPTOP),
    ("automation", "index", "cron", "", "light", LAPTOP),
    ("capability-map", "connectors", "", "", "dark", LAPTOP),
    ("phone", "index", "", "", "dark", PHONE),
]


def build(out: Path) -> None:
    import make_demo
    home = out / "_home"
    make_demo.build_home(home)
    os.environ["HERMES_HOME"] = str(home)

    from hermes_dashboard import build as engine, gen_cron, sysinfo
    sysinfo.gateway_state = lambda: "active"
    sysinfo.uptime_text = lambda: "3 %s 2 %s" % (sysinfo._("w"), sysinfo._("d"))
    sysinfo.loadavg = lambda: "0.42 0.38 0.35"
    sysinfo.cores = lambda: "4"
    words = "{free} GB\nfree of {total}"
    sysinfo.disk = lambda: (sysinfo._(words).format(free="49", total="80"), 39.0)
    sysinfo.ram = lambda: (sysinfo._(words).format(free="5.2", total="7.8"), 33.0)
    sysinfo.git_head = lambda: ("d3m0a9e", "d3m0a9e · evening summary: shorter")
    sysinfo.last_sync = lambda: "%s 09:30" % sysinfo.datetime.now(sysinfo.tz()).strftime("%Y-%m-%d")
    sysinfo.crontab_lines = lambda: ["*/30 * * * * hermes-agent-dashboard build"]
    gen_cron.load_system_jobs = lambda: ([], [])
    engine.run_collectors = lambda cfg: None    # with a key in the environment they would bring a real bill
    engine.main(["--config", str(home / "dashboard" / "dashboard.json"), "--out", str(out)])


def main(argv=None) -> int:
    langs = list(argv if argv is not None else sys.argv[1:]) or ["en", "ru", "zh"]
    from PIL import Image
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
        build(Path(tmp))
        browser = p.chromium.launch(channel="chrome")
        for lang in langs:
            suffix = "" if lang == "en" else "." + lang
            for name, page_name, view, anchor, theme, (w, h) in SHOTS:
                # a context per picture: the page remembers its theme and language in localStorage
                ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1.5,
                                          color_scheme=theme, locale=lang,
                                          reduced_motion="reduce")
                page = ctx.new_page()
                url = (Path(tmp) / (page_name + suffix + ".html")).as_uri()
                page.goto(url + ("#" + view if view else ""), wait_until="load")
                page.evaluate("document.fonts.ready.then(() => true)")
                if anchor:
                    page.locator(anchor).evaluate("e => e.scrollIntoView({block: 'start', behavior: 'instant'})")
                page.wait_for_timeout(300)
                target = OUT / ("%s.%s.webp" % (name, lang))
                Image.open(io.BytesIO(page.screenshot())).convert("RGB").save(target, quality=84, method=6)
                print(target.relative_to(ROOT), target.stat().st_size // 1024, "KB")
                ctx.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
