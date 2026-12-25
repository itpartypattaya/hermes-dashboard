"""«Does the agent see its rules»: the instruction files on the disk against the prompt the newest chat really got.

Hermes reads them when a conversation starts and keeps that text for the whole conversation (agent/prompt_builder.py,
agent/system_prompt.py, tools/memory_tool_store.py, checked at v1.1.1):
  * SOUL.md of the agent's home; of the project only the first kind found: .hermes.md / HERMES.md (up to the git
    root), the AGENTS.md of every folder from the git root down, CLAUDE.md, .cursorrules with .cursor/rules/*.mdc;
  * a long file is cut in the middle: 70 % of the limit from its beginning, 20 % from its end, a note between them.
    The limit is `context_file_max_chars` or depends on the model's window, which this page does not know. So a cut
    is read from that note in the prompt, never worked out from a limit;
  * a file in which the scanner sees an attack is replaced by a notice; of the memory only the single entry is.
    The memory is never cut;
  * a file that is not valid UTF-8 is skipped with one line in the log.
A conversation started with --ignore-rules carries none of this, and state.db does not say so: the newest chat that
carries anything at all is compared.
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .common import connect_ro, esc, home, num, tz, yaml_get
from .gen_memory import provider
from .gen_memory_map import pl
from .gen_prompt import DEFAULT_PERSONA, HELP, LABEL, newest, split
from .i18n import _, date_fmt

CHATS = 5                   # so many of the newest chats are looked through for one that loads its files
CUT = re.compile(r"\n\n\[\.\.\.truncated ([^\n]+?): kept (\d+)\+(\d+) of (\d+) chars\.")
BLOCKED = "[BLOCKED: {} contained potential prompt injection ("
TAKEN = re.compile(r"(?:(?<=\n\n)|\A)## ([^\n]+)\n\n\[BLOCKED: \1 contained potential prompt injection \(")
ENTRY = "\n§\n"
# a bot-to-bot section old desktop versions wrote into SOUL.md; Hermes drops it while loading (bots/roster_probe.py)
LEGACY = re.compile(r"\n*## Messaging other agents[ \t]*\n.*?(?=\n## |\Z)", re.S)
COMPARED = ("whole", "cut", "cut_fixed", "blocked", "blocked_edited", "old", "missing")


def _read(path: Path) -> tuple[str | None, str]:
    """(text as Hermes loads it, ""), or (None, why): "encoding" = Hermes cannot read it either, "denied" = we cannot."""
    try:
        return path.read_text(encoding="utf-8-sig").strip(), ""
    except UnicodeDecodeError:
        return None, "encoding"
    except OSError:
        return None, "denied"


def _changed(path: Path) -> float:
    try:
        st = path.stat()
    except OSError:
        return 0.0
    return max(st.st_mtime, st.st_ctime)        # a file moved into place keeps its old mtime


def _is(check) -> bool:
    try:
        return check()
    except OSError:         # a folder of somebody else is "not there" for Hermes as well
        return False


def _project(cwd: Path) -> list[dict]:
    """The files of the first kind Hermes finds, and those before it that it could not read: {label, path, text, why, group}."""
    cwd = cwd.resolve()
    root = next((p for p in (cwd, *cwd.parents) if _is((p / ".git").exists)), None)
    up = [p for p in (cwd, *cwd.parents) if root and (p == root or root in p.parents)] or [cwd]     # from here to the root

    def load(label: str, path: Path) -> dict:
        # Hermes does not follow a link out of the project, or out of the folder when the project holds the whole home
        area = root or cwd
        area = path.parent if area == Path.home().resolve() or area in Path.home().resolve().parents else area
        target = path.resolve()
        text, why = (_read(path) if area in target.parents and (target.suffix in (".md", ".mdc") or target.name == ".cursorrules")
                     else (None, "link"))
        return {"label": label, "path": path, "text": text, "why": why, "group": ""}

    def first(folder: Path, names: tuple, label) -> list[dict]:
        out = []
        for name in names:
            path = folder / name            # on Windows and macOS agents.md is AGENTS.md once more
            if _is(path.is_file) and not any(os.path.samefile(path, f["path"]) for f in out):
                out.append(load(label(name), path))
                if out[-1]["text"]:
                    break
        return out

    def hermes_md() -> list[dict]:
        for folder in up:
            name = next((n for n in (".hermes.md", "HERMES.md") if _is((folder / n).is_file)), None)
            if name:
                found = load(name, folder / name)
                text = found["text"] or ""
                end = text.find("\n---", 3) if text.startswith("---") else -1
                if end != -1:               # _strip_yaml_frontmatter
                    found["text"] = text[end + 4:].lstrip("\n") or text
                return [found]
        return []

    def agents_md() -> list[dict]:
        out = []
        for folder in reversed(up):
            out += first(folder, ("AGENTS.override.md", "AGENTS.md", "agents.md"), (f"..{os.sep}" * up.index(folder)).__add__)
        seen = set()                        # a copy of the same text further down is not loaded twice
        out = [f for f in out if not f["text"] or not (f["text"] in seen or seen.add(f["text"]))]
        return [{**f, "group": "AGENTS.md"} for f in out]

    def cursor() -> list[dict]:
        rules = [cwd / ".cursorrules"] if _is((cwd / ".cursorrules").is_file) else []
        rules += sorted((cwd / ".cursor" / "rules").glob("*.mdc")) if _is((cwd / ".cursor" / "rules").is_dir) else []
        return [{**load(p.relative_to(cwd).as_posix(), p), "group": ".cursorrules"} for p in rules]

    out = []
    for kind in (hermes_md, agents_md, lambda: first(cwd, ("CLAUDE.md", "claude.md"), str), cursor):
        found = kind()
        out += [f for f in found if f["text"] or f["why"]]
        if any(f["text"] for f in found):
            break
    return out


def _cuts(text: str) -> list[dict]:
    """Real cut notes of the project files: {label, at, name, seen, total, head}. A file that quotes such a note is not
    one: exactly as many characters as the note says must lie between it and the heading of its file."""
    out = []
    for m in CUT.finditer(text):
        kept, end, total = int(m[2]), int(m[3]), int(m[4])
        start = m.start() - kept
        head = LABEL.match(text, start) if start == 0 or start > 1 and text[start - 2:start] == "\n\n" else None
        if head:
            out.append({"label": head[1], "at": start, "name": m[1], "seen": kept + end, "total": total, "head": kept})
    return out


def _fits(length: int, cut: dict) -> bool:
    """Would the file as it is now get in whole? The limit was at least head / 0.7, unless the config names one today."""
    limit = yaml_get("context_file_max_chars", "")
    return length <= (int(limit) if limit.isdecimal() and int(limit) else cut["head"] / 0.7)


def _project_rows(found: list[dict], files: str | None, whole: bool, began: float) -> list[dict]:
    good = [f for f in found if f["text"]]
    parts = [f'## {f["label"]}\n\n{f["text"]}' for f in good]
    text = files or ""
    heads = [(m[1], m.start()) for m in re.finditer(r"(?:(?<=\n\n)|\A)## ([^\n]+)\n\n", text)]
    cuts = _cuts(text)
    joined = "\n\n".join(parts)
    # `whole` False: behind the files stands the text of the memory plugin, or of an older edition; the agent has all of these either way
    all_there = bool(parts) and (text == joined or not whole and text.startswith(joined + "\n\n"))
    group = next((c for c in cuts if c["at"] == 0 and good and good[0]["group"]
                  and (c["name"].endswith("(directory chain)") or good[0]["group"] == ".cursorrules")), None)
    if group and not all_there:             # the limit fell on all the files together
        return [{"name": good[0]["group"], "state": "cut_fixed" if _fits(len(joined), group) else "cut",
                 "seen": group["seen"], "total": group["total"]}]
    rows = []
    for f in found:
        label, row = f["label"], {"name": f["label"].replace("\\", "/"), "why": f["why"]}
        cut = next((c for c in cuts if c["label"] == label), None)
        places = [at for name, at in heads if name == label]       # a file can quote its own heading
        edited = _changed(f["path"]) > began
        body = f'## {label}\n\n{f["text"]}'
        # the present text at the beginning of a longer old one is not the whole of it: another file or the end must follow
        if f["text"] and (all_there or any(text.startswith(body, at) and (at + len(body) == len(text) or any(
                text.startswith("\n\n" + p.partition("\n")[0] + "\n\n", at + len(body)) for p in parts)) for at in places)):
            row["state"] = "whole"
        elif cut:
            row.update(state="cut_fixed" if f["text"] and _fits(len(body), cut) else "cut", seen=cut["seen"], total=cut["total"])
        elif any(text.startswith(BLOCKED.format(label), at + len(f"## {label}\n\n")) for at in places):
            row["state"] = "blocked_edited" if edited else "blocked"
        elif f["why"] == "denied" or places and f["why"] == "link":
            row["state"] = "unread"
        elif places:
            row["state"] = "old"
        elif label.startswith(".." + os.sep):
            continue                        # a core before v1.0.0 reads the working folder only
        else:
            row["state"] = "later" if edited and not f["why"] else "missing"
        rows.append(row)
    return rows


def _soul_row(persona: str | None, prompt: str, began: float) -> dict:
    path = home() / "SOUL.md"
    text, why = _read(path) if _is(path.exists) else ("", "")
    if text == "":
        return {"name": "SOUL.md", "why": "", "state": "gone" if persona and not persona.startswith(DEFAULT_PERSONA) else "none"}
    row = {"name": "SOUL.md", "why": why, "state": "unread"}
    if text and "## Messaging other agents" in text and not (persona or "").startswith(text):
        text = LEGACY.sub("\n", text).strip()
    edited = _changed(path) > began
    cut = next((m for m in CUT.finditer(prompt) if m[1] == "SOUL.md" and m.start() == int(m[2])), None)
    # HELP.match: the file itself may quote the sentence that ends it
    if text and prompt.startswith(text) and (HELP.match(prompt, len(text)) or persona is None and prompt.startswith("\n\n", len(text))):
        row["state"] = "whole"
    elif cut:
        fits = text and _fits(len(text), {"head": int(cut[2])})
        row.update(state="cut_fixed" if fits else "cut", seen=int(cut[2]) + int(cut[3]), total=int(cut[4]))
    elif persona is None or why == "denied":
        pass                                # where the character ends is unknown, or the file is closed to us
    elif persona.startswith(BLOCKED.format("SOUL.md")):
        row["state"] = "blocked_edited" if edited else "blocked"
    elif not persona.startswith(DEFAULT_PERSONA):
        row["state"] = "old"
    else:                                   # Hermes's standard character stands in its place
        row["state"] = "later" if edited and not why else "missing"
    return row


def _memory_row(name: str, setting: str, block: str | None, began: float) -> dict:
    row = {"name": name, "why": ""}
    if yaml_get("memory." + setting, "true").lower() in ("false", "no", "off", "0"):
        return {**row, "state": "off"}
    path = home() / "memories" / name
    text, row["why"] = _read(path) if _is(path.exists) else ("", "")
    if row["why"] == "denied":
        return {**row, "state": "unread"}
    own = list(dict.fromkeys(e for e in (x.strip() for x in (text or "").split(ENTRY)) if e))
    shown = block.split(ENTRY) if block else []
    hidden = sum(1 for e in shown if e.startswith(f"[BLOCKED: {name} entry contained threat pattern") and e not in own)
    # the notice does not say which entry it hides; it is one the chat does not show, and none is left once it was deleted
    hidden = min(hidden, sum(1 for e in own if e not in shown))
    if hidden:
        return {**row, "state": "blocked", "n": hidden}
    if shown == own and not row["why"]:
        return {**row, "state": "whole" if own else "none"}
    if block:
        return {**row, "state": "old"}
    return {**row, "state": "later" if _changed(path) > began and not row["why"] else "missing"}


def collect() -> dict | None:
    """{"began", "rows", "folder", "bare", "chats"}. `began` None = no conversation has a prompt yet. `folder`: "ok",
    "gone" = the project folder is not on this server, "" = the chat has none. `bare` = none of the newest chats
    carries any file of the agent. None = state.db could not be read."""
    try:
        db = connect_ro()
        if db is None:
            return None
        with closing(db):
            chats = newest(db, cron=False, limit=CHATS)
    except sqlite3.Error:
        return None
    if chats is None:
        return None
    if not chats:
        return {"began": None, "rows": [], "folder": "", "bare": False, "chats": 0}
    read = [(c, split(c["prompt"], bool(provider()))) for c in chats]
    # the standard character is no sign: a chat without any file has it too
    loaded = [(c, p) for c, p in read if p["files"] or p["memory"] or p["user"]
              or (p["persona"] and not p["persona"].startswith(DEFAULT_PERSONA))]
    chat, parts = (loaded or read)[0]
    began = chat["started"] or 0.0
    rows = [_soul_row(parts["persona"], chat["prompt"], began)]

    named = parts["cwd"] or chat["cwd"] or yaml_get("terminal.cwd", "")
    cwd = Path(named).expanduser() if named not in ("", ".", "auto", "cwd") else None
    folder = "" if cwd is None else "ok" if _is(cwd.is_dir) else "gone"
    # when Hermes falls back to its own source folder it leaves the AGENTS.md of its developers out
    own_source = folder == "ok" and parts["files"] is None and (home() / "hermes-agent").resolve() in (cwd.resolve(), *cwd.resolve().parents)
    found = _project(cwd) if folder == "ok" and not own_source else []
    project = _project_rows(found, parts["files"], parts.get("files_whole", True), began)
    label = LABEL.match(parts["files"] or "")
    if not project and label:               # the chat has a file that is not in the folder, or the folder is not here
        seen = {label[1]: {"state": "gone" if folder == "ok" else "unread"}}
        if folder != "ok":                  # what the chat proves by itself, of every file in it
            seen.update((c["label"], {"state": "cut", "seen": c["seen"], "total": c["total"]}) for c in _cuts(parts["files"]))
            seen.update((name, {"state": "blocked"}) for name in TAKEN.findall(parts["files"]))
        project = [{"name": name.replace("\\", "/"), "why": "", **row} for name, row in seen.items()]
    rows += project
    rows += [_memory_row("MEMORY.md", "memory_enabled", parts["memory"], began),
             _memory_row("USER.md", "user_profile_enabled", parts["user"], began)]
    return {"began": began, "rows": rows, "folder": folder, "chats": len(chats),
            "bare": not loaded and any(r["state"] == "missing" for r in rows)}


def _fix(row: dict) -> str:
    if row["state"] == "cut":
        return _("Shorten the file or raise <code>context_file_max_chars</code> in config.yaml.")
    if row["state"] == "blocked":
        return (_("Remove those entries or word them differently; the log of Hermes says what it took for an attack.") + " "
                + _("It works from the next new conversation on.") if "n" in row else
                _("Hermes took a passage in it for an attack; its log says which. Word that passage differently."))
    return {"encoding": _("The file is not saved as UTF-8, and Hermes skips such files. Save it as UTF-8."),
            "link": _("It is a link to a file outside the project folder, and Hermes does not follow such links. Put the file itself there."),
            }.get(row["why"], _("Check that Hermes may read the file, then start a new conversation."))


def _said(row: dict) -> str:
    """What is wrong, as HTML: the same words in the card and in "Needs attention"."""
    f = f'<b>{esc(row["name"])}</b>'
    if row["state"] == "cut":
        return _("{f} is cut: the agent sees {a} of {b} characters").format(f=f, a=num(row["seen"]), b=num(row["total"]))
    if row["state"] == "blocked":
        return (pl(row["n"], _("{n} entry of {f} is hidden from the agent by Hermes's protection|{n} entries of {f} are hidden from the agent by Hermes's protection").replace("{f}", f))
                if "n" in row else _("{f} is hidden from the agent by Hermes's protection").format(f=f))
    return _("{f} did not reach the agent").format(f=f)


def problems(data: dict, now: float) -> list[dict]:
    """Rows for "Needs attention": {color, html, view, at, short, age}, as gen_attention.items() makes them."""
    row = {"color": "var(--part)", "view": "mem", "at": "rules", "short": _("the agent's rules"), "age": None}
    if data["bare"]:
        # one chat may have been started without the files on purpose, all of the newest hardly
        return [{**row, "html": _("The newest conversations carry none of the agent's files: neither its character nor its rules and notes.")}] if data["chats"] > 1 else []
    return [{**row, "html": _said(r) + ". " + _fix(r)} for r in data["rows"] if r["state"] in ("cut", "blocked", "missing")]


def unchecked(data: dict | None) -> list[str]:
    """What "Needs attention" names under "Not checked"."""
    if data is None:
        return [_("the agent's rules")]
    names = [r["name"] for r in data["rows"] if r["state"] == "unread"]
    return [_("the agent's rules: {n}").format(n=", ".join(names))] if names else []


def known(data: dict) -> bool:
    """True when there were files and every one was compared with the prompt: puts the check on the "fine" line."""
    states = {r["state"] for r in data["rows"]}
    return not data["bare"] and "unread" not in states and not states.isdisjoint(COMPARED)


def _about(row: dict) -> tuple[str, str, str]:
    """(class of the pill, its text, what it means as HTML)."""
    state, builtin = row["state"], row["name"] in ("MEMORY.md", "USER.md")
    if state in ("cut", "blocked", "missing"):
        return "p-part", {"cut": _("cut"), "blocked": _("hidden"), "missing": _("not seen")}[state], _said(row) + ". " + _fix(row)
    return {
        "whole": ("p-ok", _("sees all of it"), ""),
        "cut_fixed": ("p-avail", _("fixed"), _("In this chat the file is cut, but it is shorter now or the limit is higher: a new chat will read all of it.")),
        "blocked_edited": ("p-avail", _("edited"), _("In this chat the file is hidden by Hermes's protection. It has been edited since: a new chat will show whether that helped.")),
        "old": ("p-avail", _("another edition"), _("The notes have changed since this chat began; a new chat will have the present ones.") if builtin else
                _("The file is not the one this chat began with. The chat goes on by its own edition; a new chat will read the present one.")),
        "later": ("p-avail", _("from the next chat"), _("The file is newer than this chat: a new chat will read it.")),
        "gone": ("p-avail", _("no such file now"), _("This chat still works by it; a new chat will not have it.")),
        "unread": ("p-part", _("not checked"), _("This page cannot open the file or tell it apart in the instructions, so it is not known whether the agent sees it.")),
        "off": ("p-avail", _("switched off"), _("This memory is switched off in config.yaml.")),
        "none": ("p-avail", _("empty") if builtin else _("not set"), _("Nothing is written there yet.") if builtin else
                 _("There is no SOUL.md of your own: the agent has the standard character of Hermes.")),
    }[state]


def card(data: dict | None) -> str:
    head = f'<div class="card full" id="rules" style="margin-top:15px"><div class="uhead"><h3>{esc(_("Does the agent see its rules"))}</h3>'

    def note(cls: str, pill: str, words: str) -> str:
        return head + f'<span class="pill {cls}">{esc(pill)}</span></div><div class="algo">{esc(words)}</div></div>'

    if data is None:
        return note("p-part", _("no data"), _("This could not be checked: the instructions sent to the model cannot be read from state.db."))
    if data["began"] is None:
        return note("p-avail", _("no conversations yet"), _("After the first conversation this shows whether the agent got its files whole."))
    rows = data["rows"]
    bad = sum(1 for r in rows if r["state"] in ("cut", "blocked", "missing"))
    if bad:
        pill = ("p-part", pl(bad, _("{n} file with a problem|{n} files with a problem")))
    elif any(r["state"] == "unread" for r in rows):
        pill = ("p-part", _("not all checked"))
    else:
        pill = ("p-ok", _("everything in place")) if known(data) else ("p-avail", _("nothing to compare"))
    body = ""
    for r in rows:
        cls, state, words = _about(r)
        # not a table: its cells do not wrap, and here whole sentences stand
        body += (f'<div class="bar" style="align-items:flex-start"><span class="blab" style="flex-basis:120px">{esc(r["name"])}</span>'
                 f'<span style="flex:1;min-width:0;font-size:12.5px"><span class="pill {cls}">{esc(state)}</span> {words}</span></div>')
    notes = []
    if data["bare"]:
        notes.append(_("The newest conversations carry none of the agent's files. That is right only if they were started with <code>--ignore-rules</code> or <code>--safe-mode</code>."))
    if data["folder"] == "gone":
        notes.append(_("The working folder of this chat is not on this server, so rules of the project could not be compared."))
    elif not any(r["name"] not in ("SOUL.md", "MEMORY.md", "USER.md") for r in rows):
        notes.append(_("There are no rules of a project (AGENTS.md, CLAUDE.md and the like) in the working folder. That is fine if you did not write any."))
    if provider():
        notes.append(_("Facts of the memory plugin are not here: Hermes adds them to single messages."))
    when = date_fmt(datetime.fromtimestamp(data["began"], tz()), "%d.%m.%Y %H:%M")
    notes.append(_("Compared with what the model really got in the newest conversation, begun {t}. A conversation keeps the edition it began with. Scheduled jobs and helpers are not looked at: they leave some of the files out on purpose.").format(t=when))
    return head + f'<span class="pill {pill[0]}">{esc(pill[1])}</span></div>{body}<div class="algo" style="margin-top:12px">{" ".join(notes)}</div></div>'
