"""Edits of memory and skills that wait for a person (`write_approval` in config.yaml).

The agent stages such an edit in pending/<memory|skills>/<id>.json and tells the chat once; after
that nothing reminds of it. Only the number and the age are shown, never what the edit says.
"""
from __future__ import annotations

import json
import time

from .common import duration, esc, home, yaml_get
from .gen_memory_map import pl
from .i18n import _

KINDS = ("memory", "skills")
_ON = {"on", "true", "yes", "1", "approve", "enabled"}      # approval/write_approval.py


def collect(now: float | None = None) -> dict | None:
    """{"memory": {"count", "age" of the oldest, "gate"}, "skills": …}, or None when a folder cannot be read.

    No folder is a real zero: Hermes creates it together with the first staged edit.
    """
    now = time.time() if now is None else now
    known = (home() / "config.yaml").is_file()
    out = {}
    for kind in KINDS:
        folder, born = home() / "pending" / kind, []
        try:
            try:
                files = [p for p in folder.iterdir() if p.suffix == ".json"]
            except FileNotFoundError:
                files = []
            for p in files:
                try:
                    created = float(json.loads(p.read_text(encoding="utf-8-sig"))["created_at"])
                except FileNotFoundError:                       # approved while we were looking
                    continue
                except (ValueError, TypeError, KeyError):       # half-written: it still waits
                    created = p.stat().st_mtime
                born.append(created)
        except OSError:
            return None
        gate = yaml_get(f"{kind}.write_approval", "").lower() in _ON if known else None
        out[kind] = {"count": len(born), "age": max(0.0, now - min(born)) if born else None, "gate": gate}
    return out


def total(data: dict | None) -> int:
    return sum(data[k]["count"] for k in KINDS) if data else 0


def label(kind: str) -> str:
    return _("Memory edits") if kind == "memory" else _("Skill edits")


def card(data: dict | None) -> str:
    head = f'<div class="card full" id="approvals" style="margin-top:15px"><div class="uhead"><h3>{_("Waiting for your approval")}</h3>'
    if data is None:
        return (head + f'<span class="pill p-part">{_("no data")}</span></div><div class="algo">'
                + _("The queue could not be read: no access to the pending folder.") + '</div></div>')
    n = total(data)
    pill = f'<span class="pill {"p-part" if n else "p-ok"}">{esc(pl(n, _("{n} request|{n} requests")) if n else _("nothing waits"))}</span>'
    cells = ""
    for kind in KINDS:
        d = data[kind]
        gate = {True: _("approval is on"), False: _("approval is off: written at once"),
                None: _("approval setting unknown")}[d["gate"]]
        sub = _("the oldest waits {t}").format(t=duration(d["age"])) + " · " + gate if d["count"] else gate
        cells += (f'<div class="um"><div class="uml">{esc(label(kind))}</div><div class="umv">{d["count"]}</div>'
                  f'<div class="ubp">{esc(sub)}</div></div>')
    return (head + pill + f'</div><div class="umrow two">{cells}</div><div class="algo" style="margin-top:12px">'
            + _("Counted when the page was built. To review, send the agent <code>/memory pending</code> or <code>/skills pending</code> in the chat. The texts are not shown here.")
            + '</div></div>')
