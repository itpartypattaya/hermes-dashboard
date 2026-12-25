"""Memory view: the layers of the agent's memory, how full they are, and what works on them."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from .common import esc, home, read_text_safe, yaml_get
from .config import Config
from .gen_cron import read_jobs
from .gen_memory_map import pl
from .i18n import _

# hermes_cli/config_defaults.py, "memory": what the core uses when config.yaml says nothing
CORE_LIMITS = {"memory_char_limit": 2200, "user_char_limit": 1375}
# agent/memory_provider.py, CORE_MEMORY_PROVIDER_SENTINELS: these names mean "no external memory"
BUILT_IN = frozenset(("", "default", "builtin", "built-in", "none", "null", "~"))
NAMES = {"holographic": "Holographic", "honcho": "Honcho", "mem0": "Mem0", "supermemory": "Supermemory",
         "hindsight": "Hindsight", "openviking": "OpenViking", "retaindb": "RetainDB", "byterover": "ByteRover"}
STORE = "plugins.hermes-memory-store."
SCOPES = {"user": "holographic-users", "chat": "holographic-chats", "thread": "holographic-chats"}    # _scoped_dir() of the plugin
_TRUE = frozenset(("1", "true", "yes", "on"))


# ── what this installation has ────────────────────────────────────────

def is_on(path: str, default: bool) -> bool:
    raw = yaml_get(path, "").lower()
    return raw in _TRUE if raw not in ("", "null", "~") else default


def provider() -> str:
    """The external memory of the agent (`memory.provider`), "" = only the built-in files."""
    name = yaml_get("memory.provider", "")
    return "" if name.lower() in BUILT_IN else name


def provider_name(name: str) -> str:
    return NAMES.get(name, name)


def holo_store(cfg: Config) -> Path:
    """The store of the whole profile: `db_path` of the plugin, or memory_store.db in the agent's home."""
    raw = yaml_get(STORE + "db_path", "") or "$HERMES_HOME/memory_store.db"
    return cfg.path_in_home(raw.replace("${HERMES_HOME}", str(home())).replace("$HERMES_HOME", str(home())))


def holo_stores(cfg: Config) -> tuple[str, list[Path]]:
    """(scope, files in use). With a scope every user or chat has a file of its own, and the profile's one is not read."""
    scope = yaml_get(STORE + "scope", "profile").lower()
    if scope not in SCOPES:
        return "profile", [holo_store(cfg)]
    return scope, sorted((holo_store(cfg).parent / SCOPES[scope]).glob("*.db"))


def store_name(cfg: Config) -> str:
    """What to call the store on the page: its file, or the folder of the separate ones, whose files bear people's ids."""
    return SCOPES.get(yaml_get(STORE + "scope", "").lower()) or holo_store(cfg).name


def open_store(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def facts_total(cfg: Config) -> int | None:
    """Facts the agent keeps in Holographic; None when it is not its memory or no store could be read."""
    if provider() != "holographic":
        return None
    total = None
    for path in holo_stores(cfg)[1]:
        if not path.is_file():
            continue
        try:
            db = open_store(path)
        except sqlite3.Error:
            continue
        try:
            total = (total or 0) + db.execute("SELECT count(*) FROM facts").fetchone()[0]
        except sqlite3.Error:
            pass
        finally:
            db.close()
    return total


DREAM_SCRIPTS = {"night": "dream-precheck.py", "extract": "dream-extract-precheck.py", "sweep": "dream-forget-sweep.py"}


def dreaming_home() -> Path | None:
    """The folder of the installed hermes-dreaming (a plugin or a skill), or None."""
    tail = "dreaming/scripts/dream.py"
    for root, pattern in ((home() / "plugins", "*/skills/" + tail), (home() / "skills", tail), (home() / "skills", "*/" + tail)):
        for found in sorted(root.glob(pattern)):
            return found.parents[3] if root.name == "plugins" else found.parents[1]
    return None


def dream_role(job: dict) -> str:
    """"night", "extract", "sweep", or "" for a job of somebody else. Like the plugin's own installer, by the script:
    the owner may give the job any name."""
    script = re.split(r"[\\/]", str(job.get("script") or ""))[-1]
    return next((role for role, name in DREAM_SCRIPTS.items() if name == script), "")


def has_dreaming() -> bool:
    if dreaming_home():
        return True
    return any(dream_role(j) == "night" for j in read_jobs() or [])


# ── the built-in files ────────────────────────────────────────────────

def _memory_dict(memch: int = 0, userch: int = 0, memlim: int = 0,
                 userlim: int = 0, ment: int = 0, memdef: bool = False, userdef: bool = False) -> dict:
    """The one place that says what memory_facts() returns.

    A second literal spelling the same keys (the fallback used when the probe
    fails) drifts the moment a key is added: the view indexes these directly,
    so a missing one turns a failed probe into a failed page.
    """
    return {"MEMCH": memch, "USERCH": userch, "MEMLIM": memlim, "USERLIM": userlim,
            "MEMENT": ment,
            # the limit is Hermes' own default, nobody set it
            "MEMDEF": memdef, "USERDEF": userdef,
            # no limit known → no percentage; a made-up denominator would be a lie
            "MEMPCT": memch * 100 // memlim if memlim else None,
            "USERPCT": userch * 100 // userlim if userlim else None}


MEMORY_UNKNOWN = _memory_dict()


def memory_facts(cfg: Config) -> dict:
    def limit(key: str) -> tuple[int, bool]:
        """(limit, is it the core's default)"""
        try:
            declared = int(yaml_get(f"memory.{key}", "") or 0)
        except ValueError:
            declared = 0
        declared = declared or cfg.number(f"memory.{key}_default", 0, int)
        return (declared, False) if declared else (CORE_LIMITS[key], True)

    memory = read_text_safe(home() / cfg.get("memory.memory_file", "memories/MEMORY.md"))
    user = read_text_safe(home() / cfg.get("memory.user_file", "memories/USER.md"))
    (memlim, memdef), (userlim, userdef) = limit("memory_char_limit"), limit("user_char_limit")
    return _memory_dict(len(memory), len(user), memlim, userlim, memory.count("§"), memdef, userdef)


def cls_pct(p) -> str:
    if p is None:
        return ""
    return "no" if p >= 97 else ("warn" if p >= 85 else "ok")


def pct_txt(p) -> str:
    return "—" if p is None else f"{p}%"


def limit_txt(cur: int, lim: int, default: bool = False) -> str:
    if not lim:
        return f"{cur} " + _("chars") + " · " + _("no limit declared")
    return f"{cur} / {lim} " + _("chars") + (" · " + _("Hermes’ own limit") if default else "")


def facts_caption(total, recall) -> str:
    """The store keeps what search has stopped finding; the memory map counts only the rest. One tile
    says both, or the two numbers on one page look like a mistake."""
    if not total:
        return "holographic · SQLite"
    if recall is None or recall > total:
        return _("all that is stored; search may not find a part of it")
    if recall == total:
        return _("the agent can recall all of them")
    return _("stored; the agent can recall {n}").format(n=recall)


def s(v, dash="—"):
    return dash if v is None else str(v)


def _plain_tile(label: str, value: str, sub: str, cls: str = "", size: int = 0) -> str:
    big = f' style="font-size:{size}px"' if size else ""
    return (f'<div class="kpi{" " + cls if cls else ""}"><div class="l">{label}</div><div class="v"{big}>{value}</div>'
            f'<div class="x">{sub}</div></div>')


def _stores_txt(cfg: Config) -> str:
    """"" for one store; otherwise the number on the tile is a sum over files, and the page says so."""
    scope, files = holo_stores(cfg)
    if scope == "profile":
        return ""
    return pl(len(files), {"user": _("in {n} separate store, one per person|in {n} separate stores, one per person"),
                           "chat": _("in {n} separate store, one per chat|in {n} separate stores, one per chat"),
                           "thread": _("in {n} separate store, one per topic|in {n} separate stores, one per topic")}[scope])


def facts_tile(cfg: Config, facts, recall, m: dict) -> str:
    """The memory tile of the Overview: whatever this agent remembers with."""
    name = provider()
    if name == "holographic":
        return _plain_tile(_("Facts in memory"), s(facts), esc(_stores_txt(cfg) or facts_caption(facts, recall)))
    if name:
        return _plain_tile(_("Long-term memory"), esc(provider_name(name)), esc(_("the provider keeps the facts itself")))
    if is_on("memory.memory_enabled", True):
        return _plain_tile("MEMORY.md", pct_txt(m["MEMPCT"]), limit_txt(m["MEMCH"], m["MEMLIM"], m["MEMDEF"]), cls_pct(m["MEMPCT"]))
    return _plain_tile(_("Long-term memory"), _("off"), esc(_("MEMORY.md is switched off in config.yaml")))


def _file_tile(name: str, on: bool, setting: str, m: dict, key: str, more: str = "") -> str:
    if not on:
        return _plain_tile(name, _("off"), f'<code>{setting}</code>')
    pct = m[key + "PCT"]
    return _plain_tile(name, pct_txt(pct), limit_txt(m[key + "CH"], m[key + "LIM"], m[key + "DEF"]) + more, cls_pct(pct))


def view_memory(cfg: Config, k: dict, m: dict, deltas: dict, host: dict) -> str:
    """`k` is empty when state.db could not be read: its counters are dashes then, the rest has files of its own."""
    external, dreaming = provider(), has_dreaming()
    rules_on, profile_on = is_on("memory.memory_enabled", True), is_on("memory.user_profile_enabled", True)
    references = (home() / "knowledge").is_dir()
    holo = external == "holographic"
    facts = s(k.get("FACTS"))
    # only with the tab on: off, this view is byte-for-byte what it was
    map_link = (f'<div class="sec"><a class="chip" href="#mmap">{_("What exactly the agent remembers — the memory map")} →</a></div>'
                if cfg.get("views.memory_map", False) else "")
    backup = cfg.get("memory.backup_branch", "")
    bounded = [n for n, on in (("MEMORY.md", rules_on), ("USER.md", profile_on)) if on]
    if bounded:
        lead = _("{files}: the agent reads them before every conversation, and they have a hard character ceiling.").format(files=" · ".join(bounded))
        lead += " " + (_("When it is close, the nightly review has to compress, not append.") if dreaming else
                       _("When it is close, the agent has to merge old entries before it can write a new one."))
    else:
        lead = _("The built-in memory files are switched off in config.yaml.") + ("" if external else " " + _("Between conversations the agent keeps only their transcripts."))
    meta = (_("limits: Hermes’ own") if all(m[x] for x, on in (("MEMDEF", rules_on), ("USERDEF", profile_on)) if on)
            else f'{_("limits from")} <b>config.yaml</b>') if bounded else ""
    if backup:
        meta += (" · " if meta else "") + f'{_("backup to branch")} <b>{esc(backup)}</b> {_("daily at")} {esc(host["sync_at"])}'
    tiles = ""
    if holo:
        growth = deltas.get("facts") or f'<span style="color:var(--ink3);font-size:13px">{_("history is accumulating")}</span>'
        tiles += (_plain_tile("Holographic", facts, esc(_stores_txt(cfg) or facts_caption(k.get("FACTS"), host.get("recall"))))
                  + _plain_tile(_("Fact growth"), growth, _("holographic dynamics · 7d"), size=17))
    elif external:
        tiles += _plain_tile(_("Long-term memory"), esc(provider_name(external)), esc(_("the provider keeps the facts itself")), size=17)
    tiles += _file_tile("MEMORY.md", rules_on, "memory.memory_enabled", m, "MEM", f' · {m["MEMENT"]} §')
    tiles += _file_tile("USER.md", profile_on, "memory.user_profile_enabled", m, "USER")
    if bounded:
        tiles += _plain_tile(_("Memory calls · 30d"), s(k.get("MEMCALLS")), f'{_("memory tools")} · {_("read+write")}')
    tiles += _plain_tile(_("Transcripts"), s(k.get("MSGS")), f'state.db · {_("short-term memory")}')
    layers = 1 + bool(bounded) + bool(external) + references
    return (
        '<section class="view" id="v-mem">'
        f'<div class="vh"><div class="kick">{esc(pl(layers, _("{n} layer|{n} layers")))}</div><h1>{_("Memory")}</h1>'
        f'<p>{esc(lead)}</p><div class="meta">{meta}</div></div>'
        f'<div class="kpis">{tiles}</div>'
        + map_link + host.get("approvals", "") + host.get("memwork", "") + host.get("rules", "")
        + memory_flow_svg(facts, s(k.get("MSGS")), pct_txt(m["MEMPCT"]), external=external, dreaming=dreaming, rules=rules_on,
                          profile=profile_on, references=references, store=store_name(cfg), layers=layers)
        + f'<div class="printonly">{_("system dashboard")} · {_("Memory")}</div></section>'
    )


def memory_flow_svg(facts: str, msgs: str, mempct: str, *, external: str, dreaming: bool, rules: bool, profile: bool,
                    references: bool, store: str, layers: int) -> str:
    """The way of a conversation into memory, drawn from what is installed: a box nobody has teaches a wrong thing."""
    holo, files = external == "holographic", rules or profile

    def box(cls: str, x: int, y: int, h: int, delay: str, kd: str, tt: str, *ms: str) -> str:
        lines = "".join(f'<text class="ms" x="{x + 18}" y="{y + 62 + 16 * i}">{esc(t)}</text>' for i, t in enumerate(ms))
        return (f'<g class="node-in" style="animation-delay:{delay}"><rect class="{cls}" x="{x}" y="{y}" width="{178 if x > 700 else 176}" height="{h}" rx="11"/>'
                f'<text class="kd" x="{x + 18}" y="{y + 22}">{esc(kd)}</text><text class="tt" x="{x + 18}" y="{y + 44}">{esc(tt)}</text>{lines}</g>')

    heads = [(104, _("INPUT")), (334, _("ACCUMULATION — AUTOMATIC"))]
    if files or dreaming:
        heads.append((564, _("NIGHT") if dreaming else _("DURING THE CONVERSATION")))
    if files:
        heads.append((795, _("DURABLE")))
    out = "".join(f'<line x1="{x}" y1="44" x2="{x}" y2="236" stroke="var(--line2)" stroke-dasharray="3 5"/>' for x in (223, 453, 683)[:len(heads) - 1])
    out += '<g class="kd" text-anchor="middle">' + "".join(f'<text x="{x}" y="28">{i} · {esc(t)}</text>' for i, (x, t) in enumerate(heads, 1)) + '</g>'
    out += box("nd", 16, 100, 76, ".05s", _("CHATS"), _("Conversation"), _("voice · photo · text"))
    if holo:
        out += box("nd-hub", 246, 52, 76, ".14s", _("LONG-TERM"), _("Holographic facts"), f"{store} · {facts}")
    elif external:
        out += box("nd-hub", 246, 52, 76, ".14s", _("LONG-TERM"), provider_name(external), _("kept by the provider"))
    short_y = 148 if external else 100
    out += box("nd", 246, short_y, 76, ".2s", _("SHORT-TERM"), _("Transcripts"), f"state.db · {msgs}")
    if external:
        out += ('<path class="fld" d="M192 128 C214 124, 222 98, 244 92" marker-end="url(#m-dim)"/>'
                '<path class="fld" d="M192 148 C214 152, 222 178, 244 184" marker-end="url(#m-dim)"/>')
    else:
        out += '<path class="fld" d="M192 138 L244 138" marker-end="url(#m-dim)"/>'
    out += f'<text class="lbd" x="218" y="252" text-anchor="middle">{esc(_("NO DECISION"))}</text>'
    if dreaming:
        out += box("nd-cy", 476, 90, 96, ".28s", _("FILTER · PRE-CHECK"), "Dreaming", _("keep what is stable,"), _("let go of the temporary"))
        out += (f'<g class="node-in" style="animation-delay:.5s"><rect class="nd-off" x="476" y="260" width="176" height="54" rx="11"/><text class="ms" x="494" y="284">{esc(_("not stored:"))}</text><text class="ms" x="494" y="302">{esc(_("one-off events · decay"))}</text></g>'
                '<path class="fld" d="M564 186 L564 258" marker-end="url(#m-dim)"/>')
    elif files:
        out += box("nd-cy", 476, 90, 96, ".28s", _("THE AGENT ITSELF"), _("Memory tool"), _("writes down what will"), _("be needed later"))
    if files or dreaming:
        if external:
            out += '<path class="flc draw" style="--len:70" d="M422 96 C448 102, 452 112, 474 120" marker-end="url(#m-cy)"/>' if dreaming else ""
            out += '<path class="flc draw" style="--len:70" d="M422 180 C448 174, 452 164, 474 156" marker-end="url(#m-cy)"/>'
        else:
            out += '<path class="flc draw" style="--len:70" d="M422 138 L474 138" marker-end="url(#m-cy)"/>'
        out += f'<text class="lbc" x="448" y="252" text-anchor="middle">{esc(_("READS THE WINDOW"))}</text>'
    if files:
        if rules:
            out += box("nd-hub", 706, 52, 76, ".36s", f'{_("HARD CEILING")} · {mempct}', "MEMORY.md", _("§ rules · memory tool"))
            out += '<path class="fl draw" style="--len:70" d="M652 126 C674 120, 682 98, 704 92" marker-end="url(#m-lime)"/>'
        if profile:
            out += box("nd", 706, 148, 76, ".42s", _("ABOUT THE OWNER"), "USER.md" + (" + knowledge" if references else ""),
                       _("profile and references") if references else _("who you are and how you like it"))
            if not dreaming:
                out += '<path class="fl draw" style="--len:70" d="M652 150 C674 156, 682 178, 704 184" marker-end="url(#m-lime)"/>'
        bottom = 224 if profile else 128
        out += (f'<text class="lb" x="678" y="252" text-anchor="middle">{esc(_("PROMOTES") if dreaming else _("WRITES"))}</text>'
                f'<path class="fl draw" style="--len:820" d="M790 {bottom} C790 312, 660 348, 420 348 C238 348, 104 332, 104 178" marker-end="url(#m-lime)"/>'
                f'<text class="lb" x="430" y="372" text-anchor="middle">{esc(_("WHAT WAS PROMOTED RETURNS INTO THE NEXT CONVERSATION") if dreaming else _("WHAT WAS WRITTEN DOWN RETURNS INTO THE NEXT CONVERSATION"))}</text>')

    about = [_("<b>state.db</b> — transcripts of all conversations and token telemetry")]
    if holo:
        about.append(_("<b>Holographic</b> — single facts with trust and history; the ones that fit are recalled before a reply"))
    elif external:
        about.append(_("<b>{name}</b> — an external memory: its facts live with the provider, so they are not counted here").format(name=esc(provider_name(external))))
    if files:
        about.append(_("<b>{files}</b> — short notes with a hard limit, in every conversation; changed through the memory tool").format(files=" / ".join(n for n, on in (("MEMORY.md", rules), ("USER.md", profile)) if on)))
    if references:
        about.append(_("<b>knowledge/</b> — reference notes the agent opens when it needs them"))
    night = (" " + _("At night <b>dreaming</b> looks for facts the conversations confirm and offers them for the notes; it deletes nothing by itself.")
             if dreaming else "")
    legend = [("lime", _("managed flow — promotion") if dreaming else _("the agent decides to write it down"))] if files else []
    if files or dreaming:
        legend.append(("cyan", _("reads the window")))
    legend.append(("flow-dim", _("happens by itself, no decision")))
    keys = "".join(f'<span><i style="background:var(--{color})"></i>{esc(t)}</span>' for color, t in legend)
    height = 400 if files else 320 if dreaming else 270
    markers = "".join(f'<marker id="m-{c}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path class="mk-{c}" d="M0 0L10 5L0 10z"/></marker>' for c in ("lime", "cy", "dim"))
    return (
        f'<div class="blk" style="margin-top:16px"><h2><em>◆</em> {_("Memory flow")} <span>{_("how a conversation becomes memory")}</span></h2><div class="body">'
        f'<div class="dg"><svg viewBox="0 0 900 {height}" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{esc(_("How a conversation becomes memory"))}">'
        f'<defs>{markers}</defs>{out}</svg></div><div class="dglg">{keys}</div>'
        f'<div class="algo"><b>{esc(pl(layers, _("{n} layer|{n} layers")))}:</b> {"; ".join(about)}.{night}</div></div></div>'
    )
