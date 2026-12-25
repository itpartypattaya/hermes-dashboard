"""«What every request carries»: what the model gets before the first word of a message.

Hermes builds the system prompt when a conversation starts and sends the same text with every request until the
conversation is compressed (agent/system_prompt.py, checked at v1.1.1). state.db keeps it: `system_prompts` by hash,
in older cores `sessions.system_prompt` itself. Since v1.0.0 the tool descriptions lie in the same table, under the
hash in `sessions.tool_names`; before that the column held their names only.

The text has no table of contents, and a file of the user can quote any heading of Hermes. What holds the parts apart:
  * the persona is everything before the first sentence Hermes itself always adds (HELP);
  * project files follow a fixed introduction (FILES);
  * a memory block states its own length in characters, so its end is counted, not looked for;
  * the skill list comes before the project files in cores up to July 2026 and after them since. A copy quoted
    in a project file is therefore told from the real one by its place;
  * service lines (date, profile, server) close the text.
Whatever is not held by these goes to "everything else". No text of the prompt leaves this module but through
split(), which gen_rules compares with the files.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime

from .common import connect_ro, esc, fmt_tok, home, num, read_text_safe, tz
from .config import current
from .gen_memory import provider
from .gen_memory_map import pl
from .i18n import _, date_fmt

NOT_CHATS = ("cron", "subagent", "tool", "kanban", "oneshot", "curator")   # nobody talks to the agent there
# 20 000 characters, the most Hermes lets one instruction file take with a small model (CONTEXT_FILE_MAX_CHARS),
# are 5 000 tokens. A part above that is large by the measure of Hermes itself.
LARGE = 5000
DIFFERENT = 0.2             # scheduled jobs get a line of their own when they carry a fifth more or less than a chat

# agent/prompt_builder.py: HERMES_AGENT_HELP_GUIDANCE, both variants; the second line is from cores before v1.0.0
HELP = re.compile(r"\n\n(?:For help with Hermes Agent itself — configuring, setting up, using, extending, or troubleshooting it"
                  r"|You run on Hermes Agent \(by Nous Research\)\. When the user needs help with Hermes itself)")
FILES = "# Project Context\n\nThe following project context files have been loaded and should be followed:\n\n"
SKILLS = re.compile(r"\n\n## Skills(?: \(mandatory\))?\n(?:Before replying, scan|Scan) the skills below(?:(?!\n\n## Skills).)*?\n</available_skills>"
                    r"(?:\n\nOnly proceed without loading a skill if genuinely none are relevant to the task\.)?(?:\n\([^\n]*\))*", re.S)
MEMORY = re.compile(r"\n\n═{46}\n(MEMORY|USER PROFILE) \([^)\n]*\) \[\d+% — ([\d,]+)/[\d,]+ chars\]\n═{46}\n")
PINNED = '\n\n[IMPORTANT: The "'      # skills.auto_load: whole skills in the prompt
PLUGINS = "\n\n<!-- hermes-plugin-sections:start -->"
WORKSPACE = "\n\nWorkspace (snapshot at session start — re-check with `git` before acting on it):\n- Root: "
STARTED, PROFILE, RUNTIME = "\n\nConversation started: ", "\n\nActive Hermes profile: ", "\n\n# Hermes runtime environment\n\n"
CWD = re.compile(r"^Current working directory: (.+)$", re.M)
LABEL = re.compile(r"## ([^\n]+)\n\n")        # what stands above every project file
DEFAULT_PERSONA = "You are Hermes Agent, "      # DEFAULT_AGENT_IDENTITY, also written into a new SOUL.md

_CJK = re.compile("[\u1100-\u11ff\u2e80-\u9fff\ua960-\ua97f\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")


def tokens(text: str) -> int:
    """The estimate Hermes makes for itself (estimate_tokens_rough): a CJK character is a token, of the rest four
    bytes are. Characters / 4 would halve Russian. By its authors' measurements it is 1.24 of the real number
    for Russian and 0.68 for Greek, so it is shown as approximate."""
    rest = _CJK.sub("", text)
    return len(text) - len(rest) + (len(rest.encode("utf-8", "replace")) + 3) // 4


def newest(db, cron: bool, limit: int = 1) -> list[dict] | None:
    """The newest conversations with a stored prompt; None = this state.db has no place for one."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
    stored = [c for c in ("system_prompt_hash", "system_prompt") if c in cols]
    if not stored:
        return None
    where = "source = 'cron'" if cron else "coalesce(source,'') NOT IN (" + ",".join(f"'{s}'" for s in NOT_CHATS) + ")"
    # ids first: sorting whole rows would drag every inline prompt of an older core through the sorter
    ids = [r[0] for r in db.execute(f"SELECT id FROM sessions WHERE {where} AND coalesce({','.join(stored + ['NULL'])}) "
                                    "IS NOT NULL ORDER BY started_at DESC LIMIT ?", (limit,))]

    def text(key) -> str | None:
        found = db.execute("SELECT prompt FROM system_prompts WHERE hash = ?", (key,)).fetchone()
        return found[0] if found else None

    out = []
    for sid in ids:
        row = dict(db.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone())
        prompt = row.get("system_prompt") or (text(row["system_prompt_hash"]) if row.get("system_prompt_hash") else None)
        if prompt:
            names = row.get("tool_names")
            out.append({"source": row["source"], "started": row["started_at"], "cwd": row.get("cwd") or "", "prompt": prompt,
                        "tools": text(names) if names and re.fullmatch("[0-9a-f]{64}", names) else names})
    return out


def split(prompt: str, plugin: bool) -> dict:
    """The parts of a prompt by name, each the text or None: persona, hermes, files, skills, memory, user, provider.
    `plugin`: a memory plugin is set, its text may stand where nothing marks it. `files_whole` is False when the end
    of `files` is therefore unknown; `cwd` is the working folder the prompt names."""
    out = dict.fromkeys(("persona", "hermes", "files", "skills", "memory", "user", "provider"))
    helped = HELP.search(prompt)
    head = helped.start() if helped else 0
    if helped:
        out["persona"] = prompt[:head]

    tail = next((at for at in (prompt.rfind(STARTED), prompt.rfind(RUNTIME)) if at >= 0), len(prompt))
    profile = prompt.rfind(PROFILE, 0, tail)
    # a chat between bots has the time zone or the model there instead of the date
    if profile >= 0 and "\n\n" not in re.sub(r"\n\n(?=(?:Timezone|Session ID|Model|Provider|Platform): )", "\n", prompt[profile + 2:tail], count=1):
        tail = profile
    plugins = prompt.rfind(PLUGINS, 0, tail)
    body = plugins if plugins >= 0 else tail

    # a real block is the last of its kind; one quoted inside a block is jumped over together with it
    blocks, at = {}, head
    while (m := MEMORY.search(prompt, at, body)):
        end = m.end() + int(m[2].replace(",", ""))
        fits = end <= body and (end == body or prompt.startswith("\n\n", end))
        if fits:
            blocks["memory" if m[1] == "MEMORY" else "user"] = (m.start(), end, prompt[m.end():end])
        at = end if fits else m.start() + 1
    for kind, (_start, _end, words) in blocks.items():
        out[kind] = words
    memory = min((b[0] for b in blocks.values()), default=None)

    files = prompt.find("\n\n" + FILES, head)
    files = files if 0 <= files < (body if memory is None else memory) else None
    lists = list(SKILLS.finditer(prompt, head, body if memory is None else memory))
    before = [m for m in lists if files is not None and m.start() < files]
    skills = (before or lists)[-1] if lists else None
    if skills:
        out["skills"] = skills[0]
    # up to July 2026 the skills stood among the instructions, and the profile line followed them
    late = bool(skills) and not before and (files is not None or prompt.find(PROFILE, skills.end(), body) < 0)

    # where the part that Hermes puts last begins; None = nothing marks it, and the plugin's text may be there
    last = skills.start() if late else memory if memory is not None else None if plugin else body
    if files is not None:
        start = files + 2 + len(FILES)
        end = body if last is None else last
        work = prompt.rfind(WORKSPACE, start, end)
        out["files"], out["files_whole"] = prompt[start:work if work >= 0 else end], last is not None or work >= 0
    if helped:
        end = files if files is not None else last if last is not None else head
        pinned = prompt.find(PINNED, head, end)
        end = pinned if pinned >= 0 else end
        out["hermes"] = prompt[head:end]
        if skills and skills.end() <= end:
            out["hermes"] = prompt[head:skills.start()] + prompt[skills.end():end]
    after = max((b[1] for b in blocks.values()), default=skills.end() if late else None)
    if plugin and after is not None and prompt[after:body].strip():
        out["provider"] = prompt[after:body]
    place = CWD.search(prompt, tail) or CWD.search(prompt, head, files if files is not None else body if last is None else last)
    out["cwd"] = place[1].strip() if place else ""
    return out


def _tools(raw) -> dict | None:
    """{"n", "tokens"}; tokens None = only the names are stored. The stored array is what is sent (tool_snapshot.py)."""
    try:
        data = json.loads(raw or "")
    except ValueError:
        return None
    data = data.get("tools") if isinstance(data, dict) else data
    if not isinstance(data, list):
        return None
    whole = all(isinstance(t, dict) for t in data)
    text = json.dumps(data, ensure_ascii=False) if whole and data else ""
    return {"n": len(data), "chars": len(text) if whole else None, "tokens": tokens(text) if whole else None}


def _measure(chat: dict) -> dict:
    name = provider()
    text = split(chat["prompt"], bool(name))
    if text["files"] is not None and not text["files_whole"]:
        text["files"] = None                # the plugin's text may be in it: neither can be measured
    # without a SOUL.md of one's own the first lines are Hermes's standard character
    if text["persona"] and text["persona"].startswith(DEFAULT_PERSONA) and not read_text_safe(home() / "SOUL.md").strip("\ufeff \t\r\n"):
        text["hermes"], text["persona"] = text["persona"] + (text["hermes"] or ""), None
    parts = {k: {"chars": len(text[k]), "tokens": tokens(text[k])}
             for k in ("persona", "hermes", "files", "skills", "memory", "user", "provider") if text[k]}
    chars, total = len(chat["prompt"]), tokens(chat["prompt"])
    parts["other"] = {"chars": chars - sum(p["chars"] for p in parts.values()),
                      "tokens": max(0, total - sum(p["tokens"] for p in parts.values()))}
    label = LABEL.match(text["files"] or "")
    tools = _tools(chat["tools"])
    return {"source": chat["source"], "started": chat["started"], "chars": chars, "parts": parts, "tools": tools,
            "tokens": total + (tools["tokens"] or 0 if tools else 0),
            "file": re.split(r"[/\\]", label[1])[-1] if label else "", "provider": name}


def collect() -> dict | None:
    """{"chat", "cron"}: the newest prompt of each kind, measured; None in a place = no such conversation yet.
    The whole is None when state.db cannot be read."""
    try:
        db = connect_ro()
        if db is None:
            return None
        with closing(db):
            found = [newest(db, cron) for cron in (False, True)]
    except sqlite3.Error:
        return None
    if found[0] is None:
        return None
    return {kind: _measure(rows[0]) if rows else None for kind, rows in zip(("chat", "cron"), found)}


def _names(d: dict) -> dict:
    return {"persona": _("Character of the agent (SOUL.md)"), "hermes": _("Hermes's own instructions"),
            "files": _("Rules of the project ({f})").format(f=d["file"] or "AGENTS.md"), "skills": _("List of skills"),
            "memory": _("Notes of the agent (MEMORY.md)"), "user": _("About you (USER.md)"),
            "provider": _("Memory plugin ({p})").format(p=d["provider"]), "tools": _("Descriptions of tools"),
            "other": _("Everything else")}


def _advice(d: dict, parts: dict) -> str:
    """One sentence about the largest part the owner can change, or nothing when none is large."""
    notes = sum(parts[k]["tokens"] for k in ("memory", "user") if k in parts)
    can = {k: parts[k]["tokens"] for k in ("persona", "files", "skills", "tools") if k in parts}
    can["notes"] = notes
    top = max(can, key=can.get)
    if can[top] < LARGE:
        return ""
    how = {
        "tools": _("The largest part you can change is the descriptions of tools. Run <code>hermes tools</code> on the server and switch off what the agent does not need; a whole connected service is switched off with <code>enabled: false</code> under <code>mcp_servers</code> in config.yaml."),
        "skills": _("The largest part you can change is the list of skills. Run <code>hermes skills config</code> on the server and untick what the agent does not need."),
        "files": _("The largest part you can change is {f}. Keep in it what every conversation needs and move the rest to separate files the agent opens when it has to.").format(f=esc(d["file"] or "AGENTS.md")),
        "persona": _("The largest part you can change is SOUL.md. Keep the character in it and move reference material to separate files the agent opens when it has to."),
        "notes": _("The largest part you can change is the agent's notes. Ask the agent to shorten MEMORY.md and USER.md."),
    }[top]
    return f'<div style="font-size:12.5px;margin-top:12px">{how} {esc(_("It works from the next new conversation on."))}</div>'


def card(data: dict | None) -> str:
    head = f'<div class="card full" id="prompt"><div class="uhead"><h3>{esc(_("What every request carries"))}</h3>'

    def note(cls: str, pill: str, words: str) -> str:
        return head + f'<span class="pill {cls}">{esc(pill)}</span></div><div class="algo">{esc(words)}</div></div>'

    if data is None:
        return note("p-part", _("no data"), _("This could not be checked: the instructions sent to the model cannot be read from state.db."))
    d = data["chat"] or data["cron"]
    if d is None:
        return note("p-avail", _("no conversations yet"), _("The instructions sent to the model appear here after the first conversation."))
    tools, parts = d["tools"], dict(d["parts"])
    if tools and tools["tokens"]:
        parts["tools"] = tools
    names, vmax = _names(d), max(p["tokens"] for p in parts.values())
    own = {"hermes", "other", "provider"}       # grey: nothing for the owner to change here
    bars = "".join(
        f'<div class="bar"><span class="blab">{esc(names[k])}<i>{esc(_("{n} characters").format(n=num(p["chars"])))}</i></span>'
        f'<span class="btrack"><span class="bfill" style="width:{max(2, p["tokens"] * 100 // max(vmax, 1))}%;'
        f'background:var(--{"ink3" if k in own else "brand"})"></span></span><span class="bval">≈{fmt_tok(p["tokens"])}</span></div>'
        for k, p in sorted(parts.items(), key=lambda kv: (kv[0] == "other", -kv[1]["tokens"])) if p["chars"])
    label = str(current().get("sources", {}).get(d["source"], d["source"]))
    when = date_fmt(datetime.fromtimestamp(d["started"], tz()), "%d.%m.%Y %H:%M")
    intro = _("Before the first word of a message the model gets this, with every request. Taken from the newest conversation: {s}, {t}.").format(s=_(label), t=when)
    body = f'<div style="font-size:12.5px;margin-bottom:12px">{esc(intro)}</div>{bars}{_advice(d, parts)}'

    def sized(chat: dict) -> bool:          # no tools at all is a known size as well
        return bool(chat["tools"]) and chat["tools"]["tokens"] is not None

    cron, notes = data["cron"], []
    # one with the size of the tools and one without cannot be compared
    if data["chat"] and cron and sized(cron) == sized(d) \
            and abs(cron["tokens"] - d["tokens"]) >= DIFFERENT * max(cron["tokens"], d["tokens"], 1):
        notes.append(_("A scheduled job carries about {t} tokens, a conversation about {c}.").format(t=fmt_tok(cron["tokens"]), c=fmt_tok(d["tokens"])))
    if tools is None:
        notes.append(_("Descriptions of tools are sent too; their size is not stored here, so they are not counted."))
    elif tools["tokens"] is None:
        notes.append(pl(tools["n"], _("The description of {n} tool is sent too; its size is not stored here, so it is not counted.|The descriptions of {n} tools are sent too; their size is not stored here, so they are not counted.")))
    notes += [_("Characters are counted exactly; tokens are the approximate count Hermes itself uses."),
              _("Many providers charge less for text that repeats from request to request, but it takes room in the model's memory every time."),
              _("“Everything else” is the date, the server, the working folder, notes of plugins and what this page could not recognise.")]
    return (head + f'<span class="pill p-avail">{esc(_("≈{t} tokens").format(t=fmt_tok(d["tokens"])))}</span></div>{body}'
            f'<div class="algo" style="margin-top:12px">{" ".join(esc(n) for n in notes)}</div></div>')
