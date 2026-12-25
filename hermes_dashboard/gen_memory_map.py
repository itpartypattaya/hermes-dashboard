"""Memory map view: what the agent remembers, for a person to read.

The data is not read here. The holographic memory plugin ships an exporter
(`memory_map.py`, docs/memory-map.md in that repo) that turns ONE store into a
JSON snapshot and applies every privacy rule on the way: a forgotten fact is
its number and date, a corrected version has no text, a text the provider's
safety screen keeps out of answers is not exported, other scopes are never
opened. This module runs that exporter in a separate process, read-only, with a
timeout, and draws what it printed — nothing is added from the store, so the
dashboard cannot disagree with the plugin about what may be shown.

Off by default (`views.memory_map`). When it is on and the export fails for any
reason the tab says so instead of showing numbers, and the build log gets a
`[section] memory-map failed: …` line; the rest of the dashboard is unaffected.

Every string that comes from the snapshot is memory content written from chat
messages, so it is escaped like any other untrusted text.

The tab is made to be read: the first page is the memory itself, fact by fact in
plain sentences by month; numbers and record ids stay on a fact's own page. The
connections page is a list of facts in the HTML; its picture is drawn from that
list by assets/memory-map.js, so without a script the list is still there.
"""
from __future__ import annotations

import builtins
import json
import os
import re
import signal
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from .common import esc
from .config import Config, child_environment
from .i18n import _

ASSETS = Path(__file__).parent.parent / "assets"
SUPPORTED_SCHEMAS = (1,)
# The keys the view reads, and the shape each must have. A snapshot without them
# is not a smaller map, it is a different program's output.
REQUIRED = {"SNAP": dict, "ENT": list, "FACTS": list, "CONFLICTS": list, "PENDING": list,
            "TOMBS": list, "MERGES": list, "HIDDEN": list, "FEED": list}
ASKED_ON_OVERVIEW = 4   # questions quoted on the first page
NAMES_ON_OVERVIEW = 24  # names before «all names»
OPEN_FACTS = 80         # facts of the timeline before the older months fold
FRESH_DAYS = 30         # a fact first heard within so many days of the snapshot is new
GRAPH_NAMES, GRAPH_GROUPS, GRAPH_FACTS = 52, 8, 400   # more dots than this are a smudge, not a picture


class MapUnavailable(Exception):
    """The export did not give a usable snapshot. `code` picks the sentence the tab shows."""

    def __init__(self, code: str, detail: str = "", value=None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.value = code, value


# ── collecting ────────────────────────────────────────────────────────

def _python(cfg: Config) -> str:
    """memory_map.python, else the agent's venv (the plugin's own deps), else ours."""
    explicit = str(cfg.get("memory_map.python", "") or "")
    if explicit:
        return str(cfg.path_in_home(explicit))
    venv = cfg.venv_python
    if venv and Path(venv).is_file():
        return venv
    return sys.executable


def _tz(cfg: Config) -> str:
    """The snapshot's zone as a fixed offset: an IANA name needs tzdata, an offset never does."""
    off = cfg.number("timezone.offset_hours", 0, int)
    return "%s%02d:00" % ("-" if off < 0 else "+", abs(off))


def command(cfg: Config) -> list[str]:
    plugin = str(cfg.get("memory_map.plugin_dir", "") or "")
    if not plugin:
        raise MapUnavailable("not_configured")
    script = cfg.path_in_home(plugin) / "memory_map.py"
    if not script.is_file():
        raise MapUnavailable("no_plugin", str(script))
    store = cfg.path_in_home(str(cfg.get("memory_map.store", "memory_store.db") or "memory_store.db"))
    if not store.is_file():
        raise MapUnavailable("no_store", str(store))
    cmd = [_python(cfg), str(script), "--store", str(store), "--json", "--tz", _tz(cfg)]
    settings = Path(cfg.home) / "config.yaml"
    if settings.is_file():  # the search settings that order a contradiction's two sides
        cmd += ["--config", str(settings)]
    if cfg.get("memory_map.dreaming", True):
        cmd += ["--hermes-home", str(cfg.home)]
    return cmd


def _run(cmd: list[str], env: dict, timeout: float) -> tuple[int, bytes, bytes]:
    """(returncode, stdout, stderr). On POSIX the exporter gets a process group of its own, so a timeout stops
    what a wrapper in memory_map.python (uv run, a shell script) started too, not only the wrapper."""
    posix = os.name == "posix"
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=posix) as p:
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if posix:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    p.kill()
            else:
                p.kill()
            p.communicate()
            raise
    return p.returncode, out, err


_ERROR_NAME = re.compile(r"^(?:sqlite3\.)?([A-Za-z]+)(?::|$)")


def _known_error(name: str) -> bool:
    """A Python built-in exception class or one of sqlite3's: a name the exporter cannot make up from stored text."""
    cls = getattr(builtins, name, None)
    if isinstance(cls, type) and issubclass(cls, BaseException):
        return True
    import sqlite3
    cls = getattr(sqlite3, name, None)
    return isinstance(cls, type) and issubclass(cls, BaseException)


def _stderr_kind(err: bytes) -> str:
    """What the build log may say about a failed export: the error's class, never its message. A message can
    hold a stored text (a ValueError raised on a value read from the store), and the log is not behind the
    password."""
    lines = [ln.strip() for ln in err.decode("utf-8", "replace").splitlines() if ln.strip()]
    m = _ERROR_NAME.match(lines[-1]) if lines else None
    if m and _known_error(m.group(1)):
        return m.group(1)
    if lines and lines[-1].startswith("memory_map:"):
        return "memory_map error"
    return f"stderr {len(err)} bytes"


def collect(cfg: Config) -> dict:
    """Run the exporter and return its snapshot, or raise MapUnavailable."""
    timeout = cfg.number("memory_map.timeout_s", 60, float)
    cmd = command(cfg)
    try:
        # The exporter is the plugin's code: it gets the agent home, not the dashboard's own credentials.
        rc, out, err = _run(cmd, child_environment(cfg.home, credentials=False), timeout)
    except subprocess.TimeoutExpired:
        raise MapUnavailable("timeout", f"after {timeout:g} s", timeout) from None
    except OSError as e:
        raise MapUnavailable("not_run", type(e).__name__) from None
    if rc != 0:
        raise MapUnavailable("exit", f"rc={rc} {_stderr_kind(err)}", rc)
    try:
        data = json.loads(out.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MapUnavailable("not_json", f"{len(out)} bytes") from None
    if not isinstance(data, dict) or data.get("schema_version") not in SUPPORTED_SCHEMAS:
        got = data.get("schema_version") if isinstance(data, dict) else None
        # a number is shown, anything else only by its type: the value could be any text the exporter printed
        shown = got if isinstance(got, int) and not isinstance(got, bool) else type(got).__name__
        raise MapUnavailable("schema", f"schema_version {shown}")
    for key, kind in REQUIRED.items():
        if not isinstance(data.get(key), kind):
            raise MapUnavailable("schema", f"{key} is not a {kind.__name__}")
    return data


def load(cfg: Config) -> tuple[dict | None, MapUnavailable | None]:
    """(snapshot, None) or (None, why). The failure line has the shape build._safe prints."""
    try:
        return collect(cfg), None
    except MapUnavailable as e:
        print("[section] memory-map failed: %s" % (e,), file=sys.stderr)
        return None, e


# ── small formatting helpers ──────────────────────────────────────────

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


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _day(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


def pair(x: dict) -> frozenset:
    return frozenset((x.get("a"), x.get("b")))


def searchable(facts) -> tuple[list, list]:
    """Current facts as (what the agent's search still returns, what it does not)."""
    current = [f for f in facts if f.get("status") == "current"]
    # the export's word for «below the trust floor»: the agent's search does not return it any more
    dim = [f for f in current if "low_trust" in (f.get("weak") or [])]
    return [f for f in current if "low_trust" not in (f.get("weak") or [])], dim


def _by_id(items) -> dict:
    return {x["id"]: x for x in items if isinstance(x, dict) and _int(x.get("id")) is not None}


def _shown_of(snap: dict, key: str) -> tuple[int, int] | None:
    """(shown, total) when the export's size limit left some out (plugin 0.25.0+, SNAP.limits)."""
    limits = snap.get("limits") if isinstance(snap.get("limits"), dict) else {}
    x = limits.get(key) if isinstance(limits.get(key), dict) else {}
    shown, total = _int(x.get("shown")), _int(x.get("total"))
    return (shown, total) if shown is not None and total is not None and total > shown else None


def recallable(data: dict | None) -> int | None:
    """How many facts the agent can still find: the number in the map's own headline. None when nobody
    knows: no snapshot, a cut one, or an export that does not name the trust floor it judged by."""
    if data is None or _shown_of(data["SNAP"], "facts"):
        return None
    ranking = data["SNAP"].get("ranking")
    if not isinstance(ranking, dict) or ranking.get("min_trust") is None:
        return None
    return len(searchable(_by_id(data["FACTS"]).values())[0])


class _Ctx:
    """The snapshot with its lookups, built once per language pass."""

    def __init__(self, cfg: Config, data: dict):
        self.cfg, self.data = cfg, data
        self.snap = data["SNAP"]
        self.facts, self.ents = _by_id(data["FACTS"]), _by_id(data["ENT"])
        self.made = None
        try:
            self.made = datetime.fromisoformat(str(self.snap.get("made")))
        except (TypeError, ValueError):
            pass
        self.year = self.made.year if self.made else None
        self.conflicts = [c for c in data["CONFLICTS"] if isinstance(c, dict)]
        self.pending = [p for p in data["PENDING"] if isinstance(p, dict)]
        self.feed = [x for x in data["FEED"] if isinstance(x, dict)]
        # what waits for the person: every contradiction once (PENDING repeats them by number), then the night's.
        # A pair the night proposes to merge is one question, the merge: it takes the contradiction's answers in.
        self.merging = {frozenset((p.get("keep"), p.get("copy"))) for p in self.pending if p.get("kind") == "merge"}
        self.questions = [dict(x, kind="conflict") for x in self.conflicts if pair(x) not in self.merging] + [
            p for p in self.pending if p.get("kind") != "conflict"]
        self.current = [f for f in self.facts.values() if f.get("status") == "current"]
        self.live, self.dim = searchable(self.facts.values())
        self.dim_ids = {f["id"] for f in self.dim}
        self.repeats = {frozenset((f["id"], f["dup_of"])) for f in self.current
                        if _int(f.get("dup_of")) is not None and f["dup_of"] != f["id"]}
        self.repeats |= {frozenset((p.get("keep"), p.get("copy"))) for p in self.pending if p.get("kind") == "merge"
                         and _int(p.get("keep")) is not None and _int(p.get("copy")) is not None}
        self.repeated = {i for pair in self.repeats for i in pair}
        self.disputed = {i for x in self.conflicts for i in (x.get("a"), x.get("b"))}
        ranking = self.snap.get("ranking") if isinstance(self.snap.get("ranking"), dict) else {}
        self.floor = ranking.get("min_trust")   # below it search does not find a fact; None: not known
        self.hubs, self.dots = graph(self)
        self.drawn = {h for h, _kind, _text in self.hubs} | {f"f{f['id']}" for f, *_ties in self.dots}

    def d(self, v) -> str:
        """«13 December», with the year only when it is not the snapshot's."""
        day = _day(v)
        if day is None:
            return "—"
        name = _("{d} January|{d} February|{d} March|{d} April|{d} May|{d} June|{d} July|{d} August|{d} September|"
                 "{d} October|{d} November|{d} December").split("|")[day.month - 1].format(d=day.day)
        return name if day.year == self.year else _("{date} {year}").format(date=name, year=day.year)

    def built(self) -> str:
        made = str(self.snap.get("made") or "")
        return _("{d} at {t}").format(d=self.d(made), t=esc(made[11:16])) if self.made else "—"

    def age(self, v) -> int | None:
        """Days from a date to the snapshot."""
        day = _day(v)
        return (self.made.date() - day).days if day and self.made else None

    def names(self, f) -> list:
        return [e for e in f.get("ents") or [] if e in self.ents]


# ── labels (English keys; the locale has the rest) ────────────────────

def origin_label(o) -> str:
    return {"said": _("said by a person"), "confirmed": _("the agent’s guess, a person confirmed it"),
            "inferred": _("the agent’s guess")}.get(o, _("who said it is not recorded"))


def who(f) -> str:
    """Whose words a fact is, in a few words (HTML)."""
    if f.get("origin") in ("inferred", "confirmed"):
        return esc(origin_label(f["origin"]))
    return esc(f["by"]) if f.get("by") else esc(origin_label(f.get("origin")))


def used(f) -> str:
    n = _int(f.get("recalls"))
    if n is None:
        return ""
    return pl(n, _("came up {n} time|came up {n} times")) if n else _("never came up")


def category_label(cat) -> str:
    """The plugin's own four categories in words; any other is the agent's and is shown as it is."""
    return {"user_pref": _("Preferences"), "project": _("Projects and plans"), "tool": _("How to do things"),
            "general": _("Everything else")}.get(cat, str(cat or _("Everything else")))


def trust_label(level) -> str:
    return {"weak": _("weak trust"), "normal": _("normal trust"), "strong": _("strong trust")}.get(level, _("trust not set"))


def via_label(v) -> str:
    return {"tool": _("written in a conversation"), "auto_extract": _("extracted automatically from a message"),
            "mirror": _("copied from long-term memory"),
            "legacy": _("old record, written before sources were recorded")}.get(v, esc(v or "—"))


def chat_label(c) -> str:
    if not c:
        return _("chat not recorded")
    return {"dm": _("private chat"), "private": _("private chat"), "group": _("group chat"),
            "supergroup": _("group chat"), "channel": _("channel"), "thread": _("thread")}.get(c, esc(c))


def weak_label(c: _Ctx, code, f) -> str:
    if code == "near_duplicate" and _int(f.get("dup_of")) is not None:
        return _("Almost repeats fact {n}").format(n=fref(f["dup_of"]))
    known = isinstance(c.floor, (int, float))
    return {"low_trust": _("Gone quiet: trust is below {f}, search no longer finds it").format(f=f"{c.floor:g}") if known
            else _("Gone quiet: trust is too low, search no longer finds it"),
            "never_recalled": _("It never came up in 60+ days"),
            "unconfirmed_inference": _("The agent’s guess, nobody confirmed it in 60+ days"),
            "near_duplicate": _("Almost repeats another fact"),
            "no_source": _("Who said it is not recorded")}.get(code, esc(code))


def version_status(s) -> str:
    return {"current": _("in force"), "changed": _("changed"), "ended": _("closed"),
            "corrected": _("a mistake, corrected"), "merged": _("merged")}.get(s, str(s))


def type_label(c, e) -> str:
    """Why a name is taken for a person or a topic (HTML), "" when the export does not say."""
    t, by = e.get("type"), e.get("type_by")
    if t == "person":
        if by == "speaker":
            return esc(_("person: someone of this name wrote in the chat"))
        out = esc(_("person: a word for a relative or a role stands beside the name"))
        if _int(e.get("type_fact")) is not None:
            out += " — " + fref(e["type_fact"])
        return out
    if t == "topic":
        return esc({"digit": _("topic: the name has a digit"),
                    "identifier": _("topic: the name is written like an identifier"),
                    "mixed_case": _("topic: the name is written like a brand"),
                    "acronym": _("topic: the name is an abbreviation")}.get(by, _("topic")))
    return ""   # untyped, as most names are: the card says nothing rather than «not determined»


def screen_label(why) -> str:
    return {"credential": _("looks like a password or a key"), "instruction": _("an instruction to the assistant"),
            "markup": _("hidden markup")}.get(why, esc(why))


def alert_label(kind) -> str:
    return {"messages_unavailable": _("messages were unavailable — «nobody mentioned it» means nothing that night"),
            "memory_loss": _("long-term memory shrank unexpectedly"),
            "probe_missing": _("the pre-check did not run"),
            "pending_writes": _("writes are waiting for approval"),
            "duplicates_budget": _("more duplicates than one question a night can cover")}.get(kind, esc(kind))


# ── pieces ────────────────────────────────────────────────────────────

def fref(fid) -> str:
    """A link to a fact by its number; a value that is not one shows as an unknown number, never as its text."""
    n = _int(fid)
    return f'<a class="mm-fid" href="#mmap/f{n}">{_("№")}{n}</a>' if n is not None else _("№") + "?"


def ent_link(c: _Ctx, eid) -> str:
    return f'<a href="#mmap/e{int(eid)}">{esc(c.ents[eid].get("name"))}</a>'


def dot(*bits) -> str:
    return " · ".join(b for b in bits if b)


def is_new(c: _Ctx, f) -> bool:
    age = c.age(f.get("first") or f.get("rec"))
    return age is not None and age <= FRESH_DAYS


def states(c: _Ctx, f) -> list[str]:
    """What sets a fact apart, as the graph and the marks name it."""
    age = c.age(f.get("rec"))
    out = ["new"] if is_new(c, f) else ["chg"] if age is not None and age <= FRESH_DAYS and len(f.get("versions") or []) > 1 else []
    if f["id"] in c.disputed:
        out.append("dis")
    if f["id"] in c.repeated or "near_duplicate" in (f.get("weak") or []):
        out.append("rep")
    if f["id"] in c.dim_ids:
        out.append("dim")
    return out


def marks(c: _Ctx, f) -> str:
    words = {"new": _("new"), "chg": _("changed"), "dis": _("disputed"), "rep": _("a repeat")}
    return "".join(f' <span class="mm-mk {k}">{esc(words[k])}</span>' for k in states(c, f) if k in words)


def kind_of(c: _Ctx, f, hide=None) -> str:
    """The names a fact is about, as links; the kind of a fact that has none."""
    names = [ent_link(c, e) for e in c.names(f) if e != hide]
    return ", ".join(names) if names else "" if c.names(f) else f'<b>{esc(category_label(f.get("cat")))}</b>'


def fact_item(c: _Ctx, f, hide=None, kind: bool = True) -> str:
    st = states(c, f)
    return (f'<li class="{" ".join(st)}" data-f="{int(f["id"])}"><p class="mm-t"><a href="#mmap/f{int(f["id"])}">{esc(f.get("text"))}</a>'
            f'{marks(c, f)}</p><p class="mm-m">{dot(kind_of(c, f, hide) if kind else "", c.d(f.get("rec")) if f.get("rec") else "", who(f), used(f))}</p></li>')


def title(text: str, note: str = "") -> str:
    return f'<div class="mm-top"><h2 class="mm-h1">{text}</h2>' + (f'<p class="mm-lead">{note}</p>' if note else "") + '</div>'


def part(head: str, note: str, body: str, cls: str = "", ident: str = "") -> str:
    """A block with its heading on the left (above, on a phone)."""
    ident_attr = f' id="{ident}"' if ident else ""
    return (f'<section class="mm-mo{" " + cls if cls else ""}"{ident_attr}><h3>{head}'
            f'{f"<small>{note}</small>" if note else ""}</h3>'
            f'<div>{body}</div></section>')


def hint(html: str) -> str:
    return f'<p class="mm-hint">{html}</p>'


def says(answers: list[str]) -> str:
    return (f'<div class="mm-say"><span>{_("Write in the chat:")}</span>' + "".join(f"<code>{a}</code>" for a in answers)
            + '</div>') if answers else ""


# ── questions ("what is needed from you") ─────────────────────────────

def _side(c: _Ctx, fid, label: str) -> tuple[str, str, str]:
    f = c.facts.get(fid)
    if not f:   # the export's size limit left it out
        return label, _("№") + esc(fid if _int(fid) is not None else "?"), ""
    return label, f'<a href="#mmap/f{int(fid)}">{esc(f.get("text"))}</a>', dot(
        fref(fid), c.d(f.get("rec")) if f.get("rec") else "", who(f), used(f))


def _conflict(c: _Ctx, x: dict) -> dict:
    a, b = c.facts.get(x.get("a")), c.facts.get(x.get("b"))
    d = x.get("differ") if isinstance(x.get("differ"), dict) else None
    same = frozenset((x.get("a"), x.get("b"))) in c.repeats or bool(
        d is not None and not d.get("a") and not d.get("b") and d.get("negation") is False)
    q = {"kind": _("Almost the same") if same else _("Two facts disagree"), "title": _("Which of these is right?"),
         "why": _("Until you answer, the agent may say either."), "tech": "",
         "when": _("both stand since {d}").format(d=c.d(x["since"])) if x.get("since") else ""}
    if not a or not b:
        q.update(sides=[_side(c, x.get("a"), _("One side")), _side(c, x.get("b"), _("The other side"))],
                 why=esc(_("A side that is not on the map: the store is over the map’s size limit.")), answers=[])
        return q
    rel = x.get("relies") if isinstance(x.get("relies"), dict) else {}
    on = rel.get("on")
    if on in (a["id"], b["id"]):
        first, second = (a, b) if on == a["id"] else (b, a)
        q["sides"] = [_side(c, first["id"], _("Leans on now")), _side(c, second["id"], _("Disagrees"))]
        q["why"] = _("Both stay until you answer; for now the agent leans on the first.")
        why = _leans_why(c, rel, first["id"], second["id"])
        outdated, mistake = second["id"], first["id"]  # the side search does not lean on is the one to question
    else:
        first, second = (a, b) if str(a.get("rec") or "") <= str(b.get("rec") or "") else (b, a)
        q["sides"] = [_side(c, first["id"], _("Recorded earlier")), _side(c, second["id"], _("Recorded later"))]
        outdated, mistake = first["id"], second["id"]
        why = {"tie": _("Search weighs both the same: which comes first depends on the question."),
               "neither_found": _("Both are below the trust floor: search finds neither."),
               "rerank": _("The reranker orders them by the question’s text: which comes first depends on the question."),
               "settings_unknown": _("The memory settings could not be read, so the order is not known.")}.get(
            rel.get("why"), "")
    tech = (f"<p>{esc(why)}</p>" if why else "") + _differ(x, a["id"], b["id"])
    q["tech"] = f'<details class="mm-tech"><summary>{_("How the agent chooses now")}</summary>{tech}</details>' if tech else ""
    q["answers"] = [_("fact №{n} is outdated: …").format(n=int(outdated)), _("№{n} is a mistake").format(n=int(mistake)),
                    _("№{a} and №{b} are both right").format(a=int(a["id"]), b=int(b["id"]))]
    return q


def question(c: _Ctx, p: dict) -> dict:
    """One question in words: kind, title, why, sides [(label, text, meta)], answers — all HTML."""
    k = p.get("kind")
    if k == "conflict":
        q = _conflict(c, p)
        q["why"] = dot(q["why"].rstrip("."), q["when"]) if q["when"] else q["why"]
        return q
    q = {"kind": esc(k), "title": esc(k), "why": "", "sides": [], "answers": [], "tech": ""}
    when = _("asked {d}").format(d=c.d(p["asked"])) if p.get("asked") else ""
    if k == "merge":
        q.update(kind=_("Recorded twice"), title=_("Keep one record?"),
                 sides=[_side(c, p.get("keep"), _("Stays")), _side(c, p.get("copy"), _("Goes into its history"))],
                 why=_("Nothing is lost: the copy’s text and source stay in the history of the one that stays."),
                 answers=[_("yes {id}").format(id=esc(p.get("id"))), _("{id}: these are different").format(id=esc(p.get("id")))])
        if p.get("current") is False:
            q["why"] = _("One of the two changed since the question was made: it will be asked again.")
        else:
            q["why"] += " " + _("If you say they are different, it will not be asked again.")
            if p.get("covered"):
                q["tech"] = f'<p class="mm-m">{_("The copy has nothing of its own: every word that matters is in the record that stays.")}</p>'
            elif p.get("extra"):
                q["tech"] = (f'<p class="mm-m">{_("Only in the copy")}: '
                             + ", ".join(esc(w) for w in p["extra"] if isinstance(w, str)) + '</p>')
        if not when:
            when = dot(_("created {d}").format(d=c.d(p["created"])) if p.get("created") else "", _("not asked yet"))
        for x in c.conflicts:
            if pair(x) == frozenset((p.get("keep"), p.get("copy"))):
                other = _conflict(c, x)
                q["answers"] += other["answers"][:1]
                q["tech"] += other["tech"]
    elif k == "memory_conflict":
        q.update(kind=_("A fact against long-term memory"), title=_("Which of these is right?"),
                 sides=[_side(c, p.get("fact"), _("Fact")), (_("Long-term memory"), esc(p.get("entry")), "")],
                 why=_("After your answer either the fact or the memory entry is corrected."))
        if _int(p.get("fact")) is not None:
            q["answers"] = [_("fact №{n} is outdated: …").format(n=p["fact"]),
                            _("fact №{n} is right, correct long-term memory").format(n=p["fact"])]
        nums = [(_("numbers in the fact"), p.get("fact_numbers")), (_("numbers in memory"), p.get("memory_numbers")),
                (_("negations in the fact"), p.get("fact_negations")),
                (_("negations in memory"), p.get("memory_negations"))]
        shown = [f'{lbl}: {", ".join(esc(x) for x in v)}' for lbl, v in nums if isinstance(v, list) and v]
        if shown:
            q["tech"] = f'<p class="mm-m">{" · ".join(shown)}</p>'
    elif k == "relevant":
        days = p.get("last_mention_days")
        words = str(p.get("text") or "").split()
        entry = " ".join(words[:7]) + (" …" if len(words) > 7 else "")   # enough to know the entry by
        q.update(kind=_("Not mentioned for a long time"), title=_("Is this still needed?"),
                 sides=[(_("Long-term memory"), esc(p.get("text")),
                         pl(int(days), _("not mentioned for {n} day|not mentioned for {n} days"))
                         if isinstance(days, (int, float)) else "")],
                 why=_("Needed: it will not be asked about for 90 days. Not needed: it is removed from long-term memory; facts are not touched."),
                 answers=[_("«{entry}» is still needed").format(entry=esc(entry)), _("«{entry}» is not needed any more").format(entry=esc(entry))])
    elif k == "queue":
        q.update(kind=_("Waiting for approval"),
                 title=pl(_int(p.get("writes")) or 0, _("{n} write to long-term memory waits for approval|"
                                                        "{n} writes to long-term memory wait for approval")),
                 why=_("Until you approve them the agent does not remember them. Their text is not shown here: it is not memory yet."),
                 answers=["/memory pending"])
        when = _("oldest from {d}").format(d=c.d(p["oldest"])) if p.get("oldest") else ""
        if _int(p.get("unreadable")):
            q["tech"] = f'<p class="mm-m">{pl(p["unreadable"], _("{n} record could not be read|{n} records could not be read"))}</p>'
    if when:
        q["why"] = dot(q["why"].rstrip("."), when) if q["why"] else when
    return q


def question_block(q: dict) -> str:
    sides = "".join(f'<li><small>{label}</small><p class="mm-t">{text}</p>' + (f'<p class="mm-m">{meta}</p>' if meta else "") + '</li>'
                    for label, text, meta in q["sides"])
    return (f'<section class="mm-fk"><div><p class="mm-k">{q["kind"]}</p><h3>{q["title"]}</h3>'
            + (f'<p class="mm-m">{q["why"]}</p>' if q["why"] else "") + '</div><div>'
            + (f'<ol>{sides}</ol>' if sides else "") + says(q["answers"]) + q["tech"] + '</div></section>')


# ── panels ────────────────────────────────────────────────────────────

def limit_note(c: _Ctx) -> str:
    """What the export's size limit left out, or "" when nothing was cut."""
    parts = []
    for key, forms in (("facts", _("of {n} fact|of {n} facts")),
                       ("entities", _("of {n} name|of {n} names"))):
        cut = _shown_of(c.snap, key)
        if cut:
            parts.append(f"{cut[0]} " + pl(cut[1], forms))
    if not parts:
        return ""
    return _("The store is over the map's size limit: it shows {what}. Questions and the week's facts come first, "
             "then the newest.").format(what=", ".join(parts))


def _months(c: _Ctx) -> str:
    """How many of the facts in force were recorded in each of the last twelve months."""
    if not c.made:
        return ""
    end = c.made.year * 12 + c.made.month - 1
    count: dict[int, list[int]] = {end - i: [0, 0] for i in range(12)}
    older = 0
    for f in c.current:
        day = _day(f.get("rec"))
        if day is None:
            continue
        key = day.year * 12 + day.month - 1
        if key in count:
            count[key][f["id"] in c.dim_ids] += 1
        elif key < end:
            older += 1
    top = max(a + b for a, b in count.values()) or 1
    short = _("Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec").split("|")
    cols = ""
    for key in sorted(count):
        live, dim = count[key]
        px = lambda n: round(96 * n / top)  # noqa: E731
        cols += (f'<div class="mm-br{" now" if key == end else ""}" data-m="{key // 12}-{key % 12 + 1:02d}" data-n="{live + dim}">'
                 f'<b>{live + dim or ""}</b>' + (f'<i class="d" style="height:{px(dim)}px"></i>' if dim else "")
                 + (f'<i style="height:{px(live)}px"></i>' if live else "") + f'<span>{esc(short[key % 12])}</span></div>')
    has_dim = any(b for _a, b in count.values())
    key_line = [f'<span><i></i>{_("the agent remembers")}</span>', f'<span><i class="d"></i>{_("gone quiet")}</span>' if has_dim else "",
                f'<span>{pl(older, _("{n} more is older|{n} more are older"))}</span>' if older else ""]
    return (f'<div class="mm-chart"><div class="mm-bars" role="group" aria-label="{esc(_("Facts recorded by month"))}">{cols}</div>'
            f'<p class="mm-bk">{"".join(key_line)}</p></div>')


def _freshness(c: _Ctx) -> str:
    """When memory last learned something and last changed: next to the build time, so a quiet memory is not taken
    for a page that stopped being built."""
    facts = c.facts.values()
    born = max((str(f.get("first") or f.get("rec")) for f in facts if _day(f.get("first") or f.get("rec"))), default="")
    touched = max((str(f["rec"]) for f in facts if _day(f.get("rec"))), default="")
    if not born:
        return ""
    age = c.age(born)
    out = _("The last new fact came on {d}").format(d=f"<b>{c.d(born)}</b>")
    if age is not None and age > 0:
        out += ", " + pl(age, _("{n} day before this page was built|{n} days before this page was built"))
    out += "."
    if touched[:10] > born[:10]:
        out += " " + _("The last change on {d}.").format(d=f"<b>{c.d(touched)}</b>")
    fresh = sum(1 for f in c.current if is_new(c, f))
    return out + " " + (pl(fresh, _("{n} new fact in 30 days.|{n} new facts in 30 days.")) if fresh
                        else _("Nothing new in 30 days."))


def _names(c: _Ctx) -> str:
    count = {eid: 0 for eid in c.ents}
    for f in c.live:
        for e in c.names(f):
            count[e] += 1
    order = sorted(c.ents.values(), key=lambda e: (-count[e["id"]], str(e.get("name"))))
    chips = [f'<a class="mm-nm" href="#mmap/e{int(e["id"])}"><span>{esc(e.get("name"))}</span> <b>{count[e["id"]]}</b></a>' for e in order]
    loose = sum(1 for f in c.live if not c.names(f))
    if loose:
        chips.insert(NAMES_ON_OVERVIEW if len(chips) > NAMES_ON_OVERVIEW else len(chips),
                     f'<a class="mm-nm none" href="#mmap/loose"><span>{_("without a name")}</span> <b>{loose}</b></a>')
    if not chips:
        return ""
    head, rest = chips[:NAMES_ON_OVERVIEW + 1], chips[NAMES_ON_OVERVIEW + 1:]
    return (f'<nav class="mm-names" aria-label="{esc(_("Who and what the memory is about"))}">{"".join(head)}'
            + (f'<details><summary>{pl(len(rest), _("{n} more name|{n} more names"))}</summary>{"".join(rest)}</details>' if rest else "")
            + '</nav>')


def panel_loose(c: _Ctx) -> str:
    """The facts with no name, by the kind of fact: where the «without a name» button of the first page leads."""
    groups: dict[str, list] = {}
    for f in c.live:
        if not c.names(f):
            groups.setdefault(category_label(f.get("cat")), []).append(f)
    return (f'<a class="mm-back" href="#mmap">← {_("All memory")}</a>'
            + title(_("Facts without a name"), _("The agent did not tie them to a person or a thing: they are found by their words."))
            + "".join(part(esc(name), pl(len(fs), _("{n} fact|{n} facts")), "<ul>" + "".join(fact_item(c, f, kind=False) for f in fs) + "</ul>")
                      for name, fs in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))))


def _by_month(c: _Ctx, facts: list) -> str:
    """The facts by the month they were recorded in, newest first; after OPEN_FACTS the older months are folded."""
    full = _("January|February|March|April|May|June|July|August|September|October|November|December").split("|")
    groups: dict[str, list] = {}
    for f in sorted(facts, key=lambda f: (str(f.get("rec") or ""), f["id"]), reverse=True):
        day = _day(f.get("rec"))
        groups.setdefault(day.strftime("%Y-%m") if day else "", []).append(f)
    shown, out, old, old_n = 0, "", "", 0
    for key, fs in groups.items():
        name = full[int(key[5:]) - 1] + ("" if int(key[:4]) == c.year else " " + key[:4]) if key else _("No date")
        html = part(esc(name), pl(len(fs), _("{n} fact|{n} facts")), "<ul>" + "".join(fact_item(c, f) for f in fs) + "</ul>")
        if shown >= OPEN_FACTS:
            old, old_n = old + html, old_n + len(fs)
        else:
            out += html
        shown += len(fs)
    if old:
        out += f'<details class="mm-old"><summary>{pl(old_n, _("{n} older fact|{n} older facts"))}</summary>{old}</details>'
    return out


def _count_questions(n: int) -> str:
    return pl(n, _("{n} question for you|{n} questions for you"))


def panel_home(c: _Ctx) -> str:
    n = len(c.questions)
    if not c.current:
        return title(_("No facts in this store yet.")) + _scope(c)
    asked = ""
    if n:
        rows = ""
        for p in c.questions[:ASKED_ON_OVERVIEW]:
            q = question(c, p)
            quote = " ↔ ".join("<bdi>" + re.sub(r"</?a\b[^>]*>", "", text) + "</bdi>" for _label, text, _meta in q["sides"]) or q["title"]
            rows += f'<a href="#mmap/pending"><b>{q["kind"]}</b>{quote}</a>'
        if n > ASKED_ON_OVERVIEW:
            rows += f'<a class="mm-more" href="#mmap/pending">{_("All questions")} →</a>'
        asked = part(_("Now"), _("needed from you"), f'<div class="mm-ask"><p>{_count_questions(n)}</p>{rows}</div>')
    else:
        asked = part(_("Now"), "", f'<p class="mm-m">{_("Nothing is needed from you.")}</p>')
    gone = ""
    if c.dim:
        gone = part(_("Gone quiet"), pl(len(c.dim), _("{n} record|{n} records")),
                    f'<p class="mm-m">{_("They are still in memory, but search no longer finds them: the agent will not recall them by itself. If one is still needed, tell the agent again in the chat.")}</p><ul>'
                    + "".join(f'<li data-f="{int(f["id"])}"><p class="mm-t"><a href="#mmap/f{int(f["id"])}">{esc(f.get("text"))}</a></p></li>' for f in c.dim)
                    + '</ul>', "dim", "mm-dim")
    note = limit_note(c)
    # over the export's size limit the page has a part of the store: it counts what is here, not what is remembered
    head = _("{n} fact on the map|{n} facts on the map") if note else _("The agent remembers {n} fact|The agent remembers {n} facts")
    return (f'<div class="mm-hero"><div><h2 class="mm-h1">{pl(len(c.live), head)}</h2>'
            f'<p class="mm-lead">{_freshness(c)}</p></div>{_months(c)}</div>'
            + (f'<p class="mm-m mm-limit">{esc(note)}</p>' if note else "") + _names(c)
            + f'<div class="mm-tm">{asked}{_by_month(c, c.live)}{gone}</div>' + _scope(c))


def _scope(c: _Ctx) -> str:
    return (f'<p class="mm-foot">{_("This is one memory store, not everything the agent knows: note files (MEMORY.md, USER.md) and the stores of other chats and devices are separate.")} '
            f'{_("Read-only: changes go through the chat.")} <a href="#mmap/about">{_("About the map")}</a></p>')


def fact_tile(c: _Ctx, f, hide, big: bool) -> str:
    st = states(c, f)
    others = [ent_link(c, e) for e in c.names(f) if e != hide]
    return (f'<article class="mm-tile {"big " if big else ""}{" ".join(st)}"><p class="mm-t"><a href="#mmap/f{int(f["id"])}">{esc(f.get("text"))}</a>'
            f'{marks(c, f)}</p><p class="mm-m">{used(f)}<br>{dot(who(f), c.d(f.get("rec")) if f.get("rec") else "")}'
            + (f'<br>{_("also about")}: {", ".join(others)}' if others else "") + '</p></article>')


def panel_entity(c: _Ctx, e) -> str:
    eid = e["id"]
    mine = lambda fs: [f for f in fs if eid in (f.get("ents") or [])]  # noqa: E731
    live = sorted(mine(c.live), key=lambda f: (-(_int(f.get("recalls")) or 0), -f["id"]))
    dim, past = mine(c.dim), [f for f in mine(c.facts.values()) if f.get("status") != "current"]
    aliases = [a for a in (e.get("aliases") or []) + (e.get("text_aliases") or []) if isinstance(a, str)]
    last = max((str(f["rec"]) for f in live if _day(f.get("rec"))), default="")
    about = [type_label(c, e), f'{_("also")}: {esc(", ".join(aliases))}' if aliases else ""]
    out = (f'<a class="mm-back" href="#mmap">← {_("All memory")}</a><div class="mm-top"><h2 class="mm-h1">{esc(e.get("name"))}</h2>'
           f'<p class="mm-lead"><b>{pl(len(live), _("{n} fact|{n} facts"))}</b>'
           + (f' · {_("last recorded {d}").format(d=c.d(last))}' if last else "") + '</p></div>'
           + (f'<p class="mm-m mm-who">{dot(*about)}</p>' if any(about) else ""))
    if e.get("standing") == "provisional":
        out += hint(_("The agent took this name from one fact, nobody confirmed it.") + " "
                    + _("Confirm: «{name} is a name» · remove: «{name} is not a name» — the facts stay.").format(name=esc(e.get("name"))))
    rel: dict[int, int] = {}
    for f in live + dim:
        for o in c.names(f):
            if o != eid:
                rel[o] = rel.get(o, 0) + 1
    near = ""
    if f"e{eid}" in c.drawn:
        links = ", ".join(ent_link(c, o) for o, _k in sorted(rel.items(), key=lambda x: (-x[1], x[0]))[:12])
        near = (f'<article class="mm-tile near"><p class="mm-t">{_("Next to it in memory")}</p><p class="mm-m">'
                + (links or _("no other names in these facts"))
                + f'</p><a class="mm-btn" href="#mmap/graph/e{int(eid)}">{_("Show the connections")}</a></article>')
    big = 2 if len(live) >= 4 and _int(live[1].get("recalls")) else 0
    out += (f'<div class="mm-wall">{"".join(fact_tile(c, f, eid, i < big) for i, f in enumerate(live))}{near}</div>')
    lists = [(_("Gone quiet"), _("search no longer finds them"), dim, "dim"), (_("Before"), _("no longer in force"), past, "past")]
    out += "".join(part(h, note, "<ul>" + "".join(fact_item(c, f, eid) for f in fs) + "</ul>", cls) for h, note, fs, cls in lists if fs)
    return out


def timeline(c: _Ctx, f: dict, versions: list) -> str:
    """The versions as bars on one time axis: each from when it was recorded to when it was replaced; the current
    one runs to the snapshot, a closed fact's last one stops where it was closed. A corrected version shows no text."""
    end_day = _day(c.snap.get("made"))
    spans = []
    for i, v in enumerate(versions):
        start = _day(v.get("rec"))
        if start is None:
            continue
        stop = _day(v.get("closed"))
        if stop is None and v.get("status") == "ended":
            stop = _day(v.get("to"))
        if stop is None and v.get("status") != "current" and i + 1 < len(versions):
            stop = _day(versions[i + 1].get("rec"))
        if stop is None:
            stop = end_day if v.get("status") == "current" else start
        spans.append((v, start, max(stop, start)))
    if not spans or end_day is None:
        return ""
    first = min(a for _v, a, _b in spans)
    last = max([end_day] + [b for _v, _a, b in spans])
    total = max(1, (last - first).days)
    pct = lambda d: 100.0 * (d - first).days / total  # noqa: E731
    rows = ""
    for v, a, b in spans:
        left = pct(a)
        width = max(1.5, pct(b) - left)
        width = min(width, 100.0 - left) if left < 100 else 0.0
        status = str(v.get("status") or "")
        if status == "corrected":
            label = _("a mistake, corrected")
        elif v.get("hidden"):
            label = _("hidden")
        else:
            label = str(v.get("text") or "")
        tip = _("version {n}").format(n=v.get("seq")) + " · " + version_status(status) + " · " + c.d(a.isoformat())
        tip += " — " + (c.d(b.isoformat()) if status != "current" else _("now"))
        cls = status if status in ("current", "changed", "ended", "corrected", "merged") else "changed"
        rows += (f'<div class="mm-track"><div class="mm-bar {cls}{" hid" if v.get("hidden") else ""}" '
                 f'style="left:{left:.1f}%;width:{width:.1f}%" title="{esc(tip)}">'
                 + (f'<span>{esc(label)}</span>' if status == "corrected" else esc(label)) + '</div></div>')
    return (f'<div class="mm-tl"><div class="mm-tl-axis"><span>{c.d(first.isoformat())}</span>'
            f'<span>{_("snapshot {d}").format(d=c.d(end_day.isoformat()))}</span></div>{rows}'
            f'<div class="mm-tl-key"><span><i class="current"></i>{_("in force")}</span>'
            f'<span><i class="changed"></i>{_("the past")}</span>'
            f'<span><i class="corrected"></i>{_("a corrected mistake, no text")}</span></div></div>')


def panel_fact(c: _Ctx, f) -> str:
    fid = f["id"]
    ents = c.names(f)
    back = (f'<a class="mm-back" href="#mmap/e{int(ents[0])}">← {esc(c.ents[ents[0]].get("name"))}</a>' if ents
            else f'<a class="mm-back" href="#mmap">← {_("All memory")}</a>')
    notes = []
    if f.get("status") == "ended":
        notes.append(_("No longer in force") + (f' · {_("until {d}").format(d=c.d(f.get("to")))}' if f.get("to") else ""))
    others = [x.get("b") if x.get("a") == fid else x.get("a") for x in c.conflicts
              if fid in (x.get("a"), x.get("b")) and pair(x) not in c.merging]
    if others:
        notes.append(f'{_("Disagrees with")} {", ".join(fref(o) for o in others)} — <a href="#mmap/pending">{_("see the question")}</a>')
    if any(p.get("kind") == "merge" and fid in (p.get("keep"), p.get("copy")) for p in c.pending):
        notes.append(f'{_("Recorded twice")} — <a href="#mmap/pending">{_("see the question")}</a>')
    notes += [weak_label(c, w, f) for w in f.get("weak") or []] if f.get("status") == "current" else []
    conf = [x for x in f.get("conf") or [] if isinstance(x, dict)]
    rec = [c.d(f.get("rec")), via_label(f.get("via")), chat_label(f.get("chat"))]
    rec.append(_("from the words of {who}").format(who=esc(f.get("by"))) if f.get("by") else _("author of the message not recorded"))
    since = c.d(f.get("from")) if f.get("from") else _("{d} (no start date was named — counted from the record)").format(d=c.d(f.get("rec")))
    until = _("until {d}").format(d=c.d(f.get("to"))) if f.get("to") else _("to this day")
    usage = used(f) or "—"
    helpful = _int(f.get("helpful"))
    if helpful:
        usage += " · " + pl(helpful, _("marked useful {n} time|marked useful {n} times"))
    num = f.get("trust")
    trust = (f'{esc(trust_label(f.get("trust_level")))} ({num:.2f} {_("of 1")}). '
             if isinstance(num, (int, float)) else "")
    kv = (f'<dl class="mm-kv"><dt>{_("Who stands behind it")}</dt><dd>{esc(origin_label(f.get("origin")))}</dd>'
          f'<dt>{_("Recorded")}</dt><dd>{" · ".join(rec)}</dd>'
          f'<dt>{_("In force")}</dt><dd>{_("from")} {since} — {until}</dd>'
          f'<dt>{_("Confirmations")}</dt><dd>'
          + ("; ".join(c.d(x.get("d")) + (f' — {esc(x.get("by"))}' if x.get("by") else "") for x in conf) if conf
             else _("nobody confirmed it"))
          + f'</dd><dt>{_("Used")}</dt><dd>{usage}</dd>'
          f'<dt>{_("Trust")}</dt><dd>{trust}{_("Built from the origin, confirmations and usefulness marks; it is not a probability of truth.")}</dd>'
          + (f'<dt>{_("Category")}</dt><dd>{esc(f.get("cat"))}</dd>' if f.get("cat") else "") + '</dl>')
    versions = [v for v in f.get("versions") or [] if isinstance(v, dict)]
    vhtml = ""
    for v in versions:
        span = " ".join(x for x in [(_("from {d}").format(d=c.d(v.get("from"))) if v.get("from") else ""),
                                    (_("until {d}").format(d=c.d(v.get("to"))) if v.get("to") else "")] if x)
        if v.get("status") == "corrected":
            text = f'<span class="mm-dim">{_("The text of a corrected mistake is not shown: it never held.")}</span>'
        elif v.get("hidden"):
            text = f'<span class="mm-dim">{_("Hidden by the safety screen.")}</span>'
        else:
            text = esc(v.get("text"))
        vhtml += (f'<li class="{esc(v.get("status"))}"><p class="mm-t">{text}</p><p class="mm-m">'
                  + dot(_("version {n}").format(n=esc(v.get("seq"))), esc(version_status(v.get("status"))),
                        _("recorded {d}").format(d=c.d(v.get("rec"))), span) + '</p></li>')
    merged = [m for m in f.get("mergedFrom") or [] if isinstance(m, dict)]
    links = [ent_link(c, e) for e in ents]
    return (back + f'<h2 class="mm-h1 fact">{esc(f.get("text"))}{marks(c, f)}</h2>'
            f'<p class="mm-m mm-who">{dot(_("Fact №{n}").format(n=int(fid)), ", ".join(links))}</p>'
            + (f'<ul class="mm-notes">{"".join(f"<li>{n}</li>" for n in notes)}</ul>' if notes else "") + kv
            + (f'<a class="mm-btn" href="#mmap/graph/f{int(fid)}">{_("Show the connections")}</a>' if f"f{fid}" in c.drawn else "")
            + (part(_("How it changed"), pl(len(versions), _("{n} version|{n} versions")),
                    timeline(c, f, versions) + f'<ul>{vhtml}</ul>') if versions else "")
            + (part(_("Merged into it"), "", f"<ul>{_merged(c, merged)}</ul>") if merged else "")
            + hint(_("Read-only. To change it, say in the chat: «fact №{n} is outdated: …», «№{n} is a mistake» or «forget №{n}».").format(n=int(fid))))


def _merged(c: _Ctx, rows: list) -> str:
    return "".join(f'<li><p class="mm-t">{esc(m.get("text")) if m.get("text") is not None else _("Hidden by the safety screen.")}</p>'
                   f'<p class="mm-m">{_("№")}{esc(m.get("id", m.get("from")))}'
                   + (f' → {fref(m.get("into"))}' if "into" in m else "") + f' · {c.d(m.get("d"))}'
                   + (f' · {esc(m.get("prop"))}' if m.get("prop") else "") + '</p></li>' for m in rows)


def _leans_why(c: _Ctx, rel: dict, first: int, second: int) -> str:
    sides = rel.get("sides") if isinstance(rel.get("sides"), dict) else {}
    one, two = sides.get(str(first)) or {}, sides.get(str(second)) or {}
    num = lambda v: f"{v:.2f}" if isinstance(v, (int, float)) and not isinstance(v, bool) else "?"  # noqa: E731
    if rel.get("why") == "floor":
        return _("Search does not find №{b} at all: its trust {t} is below the floor {f}.").format(
            b=second, t=num(two.get("trust")), f=num(c.floor))
    text = _("When a question fits both equally, search puts №{a} first: trust {ta} against {tb}").format(
        a=first, ta=num(one.get("trust")), tb=num(two.get("trust")))
    if isinstance(one.get("decay"), (int, float)) and isinstance(two.get("decay"), (int, float)):
        text += _(", freshness {da} against {db}").format(da=num(one["decay"]), db=num(two["decay"]))
    return text + _(". ") + _("A question that fits the other’s words better can still bring it up first.")


def _differ(x: dict, a: int, b: int) -> str:
    d = x.get("differ") if isinstance(x.get("differ"), dict) else {}
    words = lambda k: [w for w in d.get(k) or [] if isinstance(w, str)]  # noqa: E731
    bits = []
    if words("a"):
        bits.append(_("only in №{n}: {w}").format(n=a, w=esc(", ".join(words("a")))))
    if words("b"):
        bits.append(_("only in №{n}: {w}").format(n=b, w=esc(", ".join(words("b")))))
    if d.get("negation") is True:
        bits.append(esc(_("one of them is the negation of the other")))
    return f'<p class="mm-small"><b>{_("What differs")}:</b> {" · ".join(bits)}</p>' if bits else ""


def panel_pending(c: _Ctx) -> str:
    n = len(c.questions)
    out = (title(_count_questions(n), _("Answer in the chat: nothing can be changed on this page."))
           + "".join(question_block(question(c, p)) for p in c.questions)) if n else \
        title(_("Nothing is needed from you."))
    groups: dict[str, list] = {}
    for f in c.live:   # what search no longer finds is on the first page, under its own words
        for w in f.get("weak") or []:
            groups.setdefault(w, []).append(f)
    names = {"never_recalled": _("Never came up in 60+ days"), "near_duplicate": _("Almost repeat another fact"),
             "unconfirmed_inference": _("The agent’s guesses nobody confirmed"), "no_source": _("Who said it is not recorded")}
    prov = [e for e in c.ents.values() if e.get("standing") == "provisional"]
    if groups or prov:
        out += (f'<div class="mm-top sub"><h2 class="mm-h2">{_("Worth a look, not urgent")}</h2>'
                f'<p class="mm-lead">{_("Not mistakes: records the agent is less sure of. Leave them, or tell the agent in the chat what is right.")}</p></div>')
    for code, fs in sorted(groups.items()):
        out += part(names.get(code, esc(code)), pl(len(fs), _("{n} fact|{n} facts")),
                    "<ul>" + "".join(fact_item(c, f) for f in fs) + "</ul>")
    if prov:
        rows = "".join(f'<li><p class="mm-t">{ent_link(c, e["id"])}</p><p class="mm-m">'
                       + dot(_("since {d}").format(d=c.d(e["since"])) if e.get("since") else "",
                             _("unconfirmed for 60+ days") if e.get("stale") else "") + "<br>"
                       + _("Confirm: «{name} is a name» · remove: «{name} is not a name» — the facts stay.").format(name=esc(e.get("name")))
                       + '</p></li>' for e in prov)
        out += part(_("Names taken from one fact"), pl(len(prov), _("{n} name|{n} names")), f"<ul>{rows}</ul>")
    return out


def feed_row(c: _Ctx, x) -> str:
    k = x.get("k")
    cls, label = {"new": ("new", _("new")), "chg": ("chg", _("changed")), "end": ("", _("closed")),
                  "conf": ("new", _("confirmed")), "del": ("", _("forgotten")), "mrg": ("", _("merged")),
                  "night": ("", _("night review"))}.get(k, ("", str(k or "?")))
    tip = ""
    if k in ("new", "chg", "end", "conf"):
        f = c.facts.get(x.get("f"))
        body = f'<a href="#mmap/f{int(x["f"])}">{esc(f.get("text"))}</a>' if f else _("№") + esc(x.get("f"))
        if k == "chg" and x.get("how") == "corrected":
            body += f' <span class="mm-m">{_("a mistake was corrected")}</span>'
        if k == "conf" and x.get("by"):
            body += f' <span class="mm-m">— {esc(x["by"])}</span>'
    elif k == "del":
        body = _("Fact №{n} was forgotten — its text is gone.").format(n=esc(x.get("id")))
    elif k == "mrg":
        body = _("№{a} merged into {b}").format(a=esc(x.get("from")), b=fref(x.get("into")) if _int(x.get("into")) else "—")
    elif k == "night":
        alerts = [a for a in x.get("alerts") or [] if isinstance(a, str)]
        stats = x.get("stats") if isinstance(x.get("stats"), dict) else {}
        body = "; ".join(f'<b class="mm-warn">{alert_label(a)}</b>' for a in alerts) if alerts else _("no warnings")
        tip = " · ".join(f"{k2} {v}" for k2, v in stats.items())   # the review's own counters, for whoever knows them
    else:
        body = esc(k)
    return (f'<li class="{"quiet" if k == "night" and not x.get("alerts") else ""}"{f" title={chr(34)}{esc(tip)}{chr(34)}" if tip else ""}>'
            f'<p class="mm-t"><span class="mm-mk {cls}">{esc(label)}</span> {body}</p></li>')


def panel_week(c: _Ctx) -> str:
    lead = _("{a} — {b}: what the agent learned, changed, confirmed and forgot, and what the nightly review did.").format(
        a=c.d(c.snap.get("week_from")), b=c.d(c.snap.get("made")))
    out = title(_("The last 7 days"), lead if c.feed else _("Nothing happened in the 7 days before the snapshot."))
    days: dict[str, list] = {}
    for x in c.feed:
        days.setdefault(str(x.get("d") or ""), []).append(x)
    for d in sorted(days, reverse=True):
        out += part(c.d(d), "", "<ul>" + "".join(feed_row(c, x) for x in days[d]) + "</ul>")
    return out + _removed(c)


def _removed(c: _Ctx) -> str:
    """What is no longer memory, four ways: a forgotten fact is its number and date, nothing else."""
    tombs = [t for t in c.data["TOMBS"] if isinstance(t, dict)]
    hidden = [h for h in c.data["HIDDEN"] if isinstance(h, dict)]
    merges = [m for m in c.data["MERGES"] if isinstance(m, dict)]
    ended = [f for f in c.facts.values() if f.get("status") == "ended"]
    rows = [(_("Forgotten on request"), _("the text is gone, only the number and the date are left"),
             "".join(f'<li><p class="mm-m"><b>{_("№")}{esc(t.get("id"))}</b> · {c.d(t.get("d"))}</p></li>' for t in tombs)),
            (_("No longer in force"), _("the history stays"), "".join(fact_item(c, f) for f in ended)),
            (_("Merged"), _("the copy became part of another fact’s history"), _merged(c, merges)),
            (_("Hidden by the safety screen"), _("the agent does not use them in answers either"),
             "".join(f'<li><p class="mm-m"><b>{_("№")}{esc(h.get("id"))}</b> · {_("recorded {d}").format(d=c.d(h.get("d")))} · '
                     f'{screen_label(h.get("why"))}</p></li>' for h in hidden))]
    body = "".join(part(h, note, f"<ul>{html}</ul>") for h, note, html in rows if html)
    return f'<div class="mm-top sub"><h2 class="mm-h2">{_("Forgotten and closed")}</h2></div>{body}' if body else ""


# ── connections ───────────────────────────────────────────────────────

def graph(c: _Ctx) -> tuple[list, list]:
    """What the connections page draws: hubs [(id, kind, text)] and facts [(fact, [hub ids], disputed with, repeats)].
    A fact is tied to the names it is about; one with no name to the kind of fact it is. A pair is named once, at its
    lower number. Over the limits the names with most facts stay, then the newest facts about them."""
    count: dict[str, int] = {}
    ties: dict[int, list[str]] = {}
    cats: dict[str, str] = {}
    for f in c.current:
        hubs = [f"e{int(e)}" for e in dict.fromkeys(c.names(f))]
        if not hubs:
            label = category_label(f.get("cat"))
            hubs = [cats.setdefault(label, f"g{len(cats)}")]
        ties[f["id"]] = hubs
        for h in hubs:
            count[h] = count.get(h, 0) + 1
    top = lambda kind, n: [h for h in sorted(count, key=lambda h: (-count[h], h)) if (h[0] == "g") == kind][:n]  # noqa: E731
    drawn = set(top(False, GRAPH_NAMES) + top(True, GRAPH_GROUPS))
    facts = [f for f in c.current if any(h in drawn for h in ties[f["id"]])]
    if len(facts) > GRAPH_FACTS:
        facts = sorted(facts, key=lambda f: (f["id"] in c.disputed or f["id"] in c.repeated, str(f.get("rec") or ""), f["id"]),
                       reverse=True)[:GRAPH_FACTS]
    ids = {f["id"] for f in facts}
    argue = {frozenset((x.get("a"), x.get("b"))) for x in c.conflicts}

    def mates(pairs, fid):
        return sorted(max(p) for p in pairs if len(p) == 2 and p <= ids and min(p) == fid)

    label_of = {h: label for label, h in cats.items()}
    used_hubs = {h for f in facts for h in ties[f["id"]]} & drawn
    hubs = [(h, "group" if h[0] == "g" else "name", label_of[h] if h[0] == "g" else str(c.ents[int(h[1:])].get("name") or ""))
            for h in sorted(used_hubs, key=lambda h: (-count[h], h))]
    return hubs, [(f, [h for h in ties[f["id"]] if h in used_hubs], mates(argue, f["id"]), mates(c.repeats, f["id"])) for f in facts]


def panel_graph(c: _Ctx) -> str:
    hubs, facts = c.hubs, c.dots
    if not facts:
        return title(_("No facts in this store yet."))
    nums = lambda ids: " ".join(f"f{int(i)}" for i in ids)  # noqa: E731
    hub_rows = "".join(f'<li data-n="{h}" data-k="{kind}">{esc(text)}</li>' for h, kind, text in hubs)
    fact_rows = "".join(
        f'<li data-n="f{int(f["id"])}" data-l="{" ".join(ls)}" data-x="{nums(x)}" data-r="{nums(r)}" data-s="{" ".join(states(c, f))}">'
        f'<p class="mm-t"><a href="#mmap/f{int(f["id"])}">{esc(f.get("text"))}</a>{marks(c, f)}</p>'
        f'<p class="mm-m">{dot(kind_of(c, f), _("gone quiet") if f["id"] in c.dim_ids else "", used(f))}</p></li>' for f, ls, x, r in facts)
    words = {"data-many": _("Facts that connect names"), "data-few": _("Choose a name or a dot"),
             "data-near": _("Next to it"), "data-card": _("Open the card")}
    attrs = "".join(f' {k}="{esc(v)}"' for k, v in words.items())
    cut = (f'<p class="mm-m">{_("Drawn: {what}. The names with most facts, then the newest facts.").format(what=f"{len(facts)} " + pl(len(c.current), _("of {n} fact|of {n} facts")))}</p>'
           if len(facts) < len(c.current) else "")
    return (title(_("What is connected with what"),
                  _("A big circle is a name, a dot is a fact. Two facts are connected when they are about the same name. Press a circle or a dot: the texts are in the list.")) + cut
            + f'<div class="mm-gr"{attrs}><div class="mm-cv" hidden><div class="mm-zoom"><button type="button" data-z="1" aria-label="{esc(_("Zoom in"))}">+</button>'
              f'<button type="button" data-z="-1" aria-label="{esc(_("Zoom out"))}">−</button>'
              f'<button type="button" data-z="0">{_("Whole map")}</button></div><div class="mm-tip" hidden></div></div>'
              f'<div class="mm-gs"><h3 class="mm-gt" aria-live="polite">{_("All facts")}</h3><ul class="mm-gl">{fact_rows}</ul></div>'
              f'<p class="mm-gk"><span><i class="name"></i>{_("a name")}</span><span><i class="group"></i>{_("facts without a name")}</span>'
              f'<span><i class="f"></i>{_("a fact")}</span><span><i class="f new"></i>{_("new")}</span>'
              f'<span><i class="f dim"></i>{_("gone quiet")}</span><span><i class="ln"></i>{_("disputed or a repeat")}</span></p>'
              f'<ul class="mm-gh" hidden>{hub_rows}</ul></div>')


def panel_about(c: _Ctx, every: int) -> str:
    s = c.snap
    counts = s.get("counts") if isinstance(s.get("counts"), dict) else {}
    n = lambda k: _int(counts.get(k)) or 0  # noqa: E731
    made = str(s.get("made") or "")
    inside = ", ".join([pl(n("current"), _("{n} current fact|{n} current facts")),
                        pl(n("ended"), _("{n} closed|{n} closed")), pl(n("merged"), _("{n} merged|{n} merged")),
                        pl(n("forgotten"), _("{n} forgotten, without text|{n} forgotten, without text")),
                        pl(n("corrected"), _("{n} corrected version, without text|{n} corrected versions, without text"))])
    inside += "; " + pl(n("entities"), _("{n} name|{n} names")) + (
        " (" + _("{n} not confirmed").format(n=n("provisional")) + ")" if n("provisional") else "")
    schema = s.get("schema") if isinstance(s.get("schema"), dict) else {}
    dreaming = s.get("dreaming") if isinstance(s.get("dreaming"), dict) else {}
    if dreaming.get("read"):
        night = _("read: questions and reports of the nightly review for this store")
    else:
        night = {"not_requested": _("not read: turned off in the dashboard settings"),
                 "other_store": _("not read: the nightly review works on another store")}.get(
            dreaming.get("reason"), _("not read"))
    left_out = dreaming.get("invalid") if isinstance(dreaming.get("invalid"), list) else []
    if left_out:  # the export names them (file, number, field); their contents stay out of the page
        night += "; " + pl(len(left_out), _("{n} record of another shape was left out|{n} records of another shape were left out"))
    legacy = n("legacy")
    kv = (f'<dl class="mm-kv"><dt>{_("Made")}</dt><dd>{c.d(made)} {esc(made[11:16])} ({esc(s.get("tz"))})</dd>'
          f'<dt>{_("Store")}</dt><dd>{esc(s.get("store"))}'
          + (" · " + esc(", ".join(f"{k} {v}" for k, v in schema.items() if v is not None)) if schema else "") + '</dd>'
          f'<dt>{_("Inside")}</dt><dd>{inside}'
          + (f'<br>{esc(limit_note(c))}' if limit_note(c) else "") + '</dd>'
          f'<dt>{_("Old records")}</dt><dd>'
          + (pl(legacy, _("{n} fact was written before memory recorded who said it. It is not counted as weak for that; its origin shows as unknown.|"
                          "{n} facts were written before memory recorded who said them. They are not counted as weak for that; their origin shows as unknown."))
             if legacy else _("none")) + '</dd>'
          f'<dt>{_("Hidden by the safety screen")}</dt><dd>{pl(n("hidden"), _("{n} fact, number and date only|{n} facts, number and date only"))}</dd>'
          f'<dt>{_("Nightly review")}</dt><dd>{night}</dd>'
          f'<dt>{_("Usage journal")}</dt><dd>{_("not included in this version")}</dd></dl>')
    freq = _("every {n} min").format(n=every) if every else _("on schedule")
    bounds = "".join(f'<p><b>{t}</b> {b}</p>' for t, b in [
        (_("Behind the dashboard’s password."), _("The tab is part of the dashboard page and makes no requests of its own.")),
        (_("Read-only."), _("There are no edit or delete buttons: every change to memory goes through the chat, so it has an author and a date.")),
        (_("A snapshot, rebuilt with the dashboard ({f}).").format(f=freq), _("What the agent learned or forgot after the moment above is not here yet; «forget» reaches this page on the next rebuild.")),
        (_("One store."), _("Stores of separate chats are not opened, not even counted. Note files (MEMORY.md, USER.md) and facts brought from other devices are not here either.")),
        (_("Downloaded copies are outside «forget».") , _("If you save or forward this page, deleting that copy is up to you.")),
    ])
    return title(_("About the map")) + kv + part(_("Boundaries"), "", f'<div class="mm-bounds">{bounds}</div>')


# ── the view ──────────────────────────────────────────────────────────

# The "experimental" label beside the tab's title: shown also when the export failed, so it is not in memory-map.css
# (inlined only with a map), and not in style.css, so a dashboard with the tab off stays byte-identical (Codex review)
_LABEL_CSS = ("<style>.vh h1 .exp{display:inline-block;vertical-align:middle;margin-left:6px;font-family:var(--f-num);"
              "font-size:11px;font-weight:400;letter-spacing:.08em;text-transform:uppercase;line-height:1.5;"
              "color:var(--ink2);border:1px solid var(--amber);border-radius:999px;padding:1px 8px;"
              "white-space:nowrap}</style>")


def _style() -> str:
    try:
        return "<style>" + (ASSETS / "memory-map.css").read_text(encoding="utf-8") + "</style>" + _LABEL_CSS
    except OSError:
        return _LABEL_CSS


def _title() -> str:
    return (f'<h1>{_("Memory map")} <span class="exp" title="{_("A new feature: its format and rules may still change. The memory plugin’s docs/memory-map.md lists its limits.")}">'
            f'{_("experimental")}</span></h1>')


def unavailable(cfg: Config, err: MapUnavailable | None) -> str:
    code = err.code if err else "crash"
    why = {"not_configured": _("memory_map.plugin_dir is not set in dashboard.json"),
           "no_plugin": _("memory_map.py was not found in the plugin folder"),
           "no_store": _("the memory store file does not exist"),
           "timeout": _("the export did not finish in {s} s").format(s=f"{err.value:g}" if err and isinstance(err.value, (int, float)) else "?"),
           "not_run": _("the export could not be started"),
           "exit": _("the export failed (exit code {n})").format(n=esc(err.value) if err else "?"),
           "not_json": _("the export printed something that is not JSON"),
           "schema": _("the snapshot has a format this dashboard does not know")}.get(code, _("the view could not be drawn"))
    return (f'<section class="view" id="v-mmap">{_LABEL_CSS}<div class="vh"><div class="kick">{_("What the agent remembers")}</div>{_title()}</div>'
            f'<div class="card"><h3>{_("Memory map unavailable")}</h3>'
            f'<p class="mm-small" style="margin:0">{esc(why)}. {_("Nothing is shown rather than numbers that could be wrong; the dashboard log has the details.")}</p></div>'
            f'<div class="printonly">{_("system dashboard")} · {_("Memory map")}</div></section>')


NAV = ("home", "graph", "pending", "week", "about")


def view(cfg: Config, data: dict | None, err: MapUnavailable | None = None, every: int = 0) -> str:
    """The <section id="v-mmap">: sub-navigation and one panel per page; memory-map.js switches them."""
    if data is None:
        return unavailable(cfg, err)
    c = _Ctx(cfg, data)
    labels = {"home": _("Memory"), "graph": _("Connections"), "pending": _("Needed from you"),
              "week": _("What changed"), "about": _("About the map")}
    badge = {"pending": len(c.questions)}
    on = ' class="on"'
    nav = "".join(f'<a href="#mmap/{key}" data-pg="{key}"{on if key == "home" else ""}>{esc(labels[key])}'
                  + (f'<b>{badge[key]}</b>' if badge.get(key) else "") + '</a>' for key in NAV)
    panels = {"home": panel_home(c), "loose": panel_loose(c), "graph": panel_graph(c), "pending": panel_pending(c),
              "week": panel_week(c), "about": panel_about(c, every)}
    body = "".join(f'<div class="mm-pg{" on" if key == "home" else ""}" data-pg="{key}">{html}</div>' for key, html in panels.items())
    body += "".join(f'<div class="mm-pg" data-pg="e{int(eid)}">{panel_entity(c, e)}</div>' for eid, e in sorted(c.ents.items()))
    body += "".join(f'<div class="mm-pg" data-pg="f{int(fid)}">{panel_fact(c, f)}</div>' for fid, f in sorted(c.facts.items()))
    return (f'<section class="view" id="v-mmap">{_style()}<div class="vh">{_title()}'
            f'<p class="mm-built">{_("Page built on {when}").format(when=f"<b>{c.built()}</b>")}</p></div>'
            f'<nav class="mm-nav">{nav}</nav>{body}'
            f'<div class="printonly">{_("system dashboard")} · {_("Memory map")}</div></section>')


# Sub-pages inside the view: #mmap/<page>, and #mmap/graph/<id> for the graph with something chosen. The shared view
# switcher only knows #<view>, so this script also turns the view on when such a hash is opened or followed.
def script() -> str:
    try:
        return "<script>" + (ASSETS / "memory-map.js").read_text(encoding="utf-8") + "</script>"
    except OSError:
        return ""
