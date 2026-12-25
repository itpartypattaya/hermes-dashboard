"""A row of small columns, one per day: how it went lately, readable without a scale."""
from __future__ import annotations

from .common import esc


def day_strip(days: list, label: str) -> str:
    """`days`, the oldest first: {"n": all, "bad": of them failed, "title": what a hover says}, or None for a day
    nothing is known about. A quiet day is a thin line and an unknown one a dot: they are not the same.
    `label` says the whole strip in words, for those who do not see it."""
    top = max((d["n"] for d in days if d), default=0) or 1
    out = ""
    for d in days:
        if d is None:
            out += '<i class="na"></i>'
        elif not d["n"]:
            out += f'<i class="z" title="{esc(d["title"])}"></i>'
        else:
            # one failure among a thousand runs still has to be seen
            bad = max(25, round(d["bad"] * 100 / d["n"])) if d.get("bad") else 0
            out += (f'<i style="height:{max(18, round(d["n"] * 100 / top))}%;--bad:{bad}%" title="{esc(d["title"])}"></i>')
    return f'<span class="dstrip" role="img" aria-label="{esc(label)}">{out}</span>'
