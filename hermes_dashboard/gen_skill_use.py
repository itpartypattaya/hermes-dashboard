"""«Skills nobody uses» card — the skills the agent carries in its instructions and never opens.

Hermes puts one line about every skill into the system prompt (agent/prompt_builder.py, "Skills
index") and counts in skills/.usage.json how often each was opened (tools/skill_usage.py). What
follows from the core, v1.1.0:
  * the index is built from the files alone. `state` in .usage.json is not looked at, so a `stale`
    skill is listed like any other; an archived one is gone only because its folder is in .archive/;
  * `skills.disabled` and a foreign `platforms:` keep a skill out of the prompt;
  * opening a skill (the agent, a /command, a scheduled job) adds to `use_count`, for a skill of any
    origin. A built-in skill gets its record with the first opening, so no record = never opened.

Left out of the count: skills shown only under a condition (GATES) — the page cannot tell when it
holds — and skills from plugins, projects and skills.external_dirs, which are not in this folder.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime

from . import gen_connectors, gen_cron, skill_files
from .common import esc, home, jobs_path, num, parse_ts, read_text_safe, tz, yaml_get
from .i18n import _, date_fmt, pl
from .skill_files import ESSENTIAL, yaml_list

DAY = 86400
UNUSED_DAYS = 60
KNOWN_DAYS = 30             # a skill that has just been installed is not "unused"
TOP_N = 12
SMALL = 2000                # tokens; below this the list is about order, not about savings

OS_NAMES = {"macos": "darwin", "windows": "win32"}      # agent/skill_utils.py, PLATFORM_MAP
GATES = ("environments", "requires_apps", "fallback_for_toolsets", "requires_toolsets", "fallback_for_tools",
         "requires_tools", "session_platforms")


def _in_prompt() -> list[dict]:
    """Skills with a line in the system prompt: {"name", "rel", "chars", "born"}."""
    block = re.search(r"^skills:.*\n((?:(?:[ \t].*|#.*)?(?:\n|\Z))*)", read_text_safe(home() / "config.yaml"), re.M)
    disabled = set(yaml_list(block[1], "disabled")) - {ESSENTIAL} if block else set()
    limit = yaml_get("skills.index_desc_limit", "")
    limit = max(60, min(int(limit), 1024)) if limit.isdecimal() else 60
    out = {}
    for skill in skill_files.found():
        name, path, head = skill["name"], skill["path"], skill["head"]
        systems = [s.lower() for s in yaml_list(head, "platforms")]
        if ({name, path.name} & disabled or any(yaml_list(head, gate) for gate in GATES)
                or (systems and not any(sys.platform.startswith(OS_NAMES.get(s, s)) for s in systems))):
            continue
        try:
            born = (path / "SKILL.md").stat().st_ctime
        except OSError:             # a dangling link
            continue
        # the line itself: "    - name: description"
        out.setdefault(name, {"name": name, "rel": skill["rel"], "born": born,
                              "chars": len(f"    - {name}: \n") + min(len(skill_files.about(head)), limit)})
    return list(out.values())


def _needed_by_jobs() -> set[str]:
    """Skills named in scheduled jobs, paused ones too: without its skill such a job breaks (cron/jobs.py)."""
    refs = set()
    for job in gen_cron.read_jobs() or []:
        named = job.get("skills") or job.get("skill") or []
        refs.update(str(n).strip().lstrip("/") for n in ([named] if isinstance(named, str) else named))
    return refs


def collect(now: float | None = None) -> dict | None:
    """{"unused": [{"name", "ours", "state", "last", "created"}], "total", "tokens", "since", "early"}.

    None = skills/.usage.json is missing or broken, or cron/jobs.json is broken and may name any skill. `early` = the records are younger than 60 days
    (or there are none yet): nothing can be called unused, and the empty `unused` is not good news.
    """
    now = time.time() if now is None else now
    try:
        usage = json.loads((home() / "skills" / ".usage.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(usage, dict) or (jobs_path().exists() and gen_cron.read_jobs() is None):
        return None
    usage = {name: rec for name, rec in usage.items() if isinstance(rec, dict)}
    since = min((t for t in (parse_ts(rec.get("created_at")) for rec in usage.values()) if t), default=None)
    early = since is None or now - since < UNUSED_DAYS * DAY
    skills = _in_prompt()
    # The allowlist in .gitignore or, without one, every folder: then only the manifest tells the built-in ones.
    our_folders = set(gen_connectors.our_skill_names())
    bundled = {line.partition(":")[0].strip()
               for line in read_text_safe(home() / "skills" / ".bundled_manifest").splitlines()}
    needed = _needed_by_jobs()
    unused, chars = [], 0
    for skill in [] if early else skills:
        name, rel = skill["name"], skill["rel"]
        rec = usage.get(name, {})
        last = max((t for t in (parse_ts(rec.get(k)) for k in ("last_used_at", "last_viewed_at")) if t), default=None)
        created = parse_ts(rec.get("created_at"))
        # Without a record the core knows no date; the file has been on this disk since `born` at the latest.
        if (rec.get("pinned") or name == ESSENTIAL or {name, rel, rel.rpartition("/")[2]} & needed
                or now - (created or skill["born"]) < KNOWN_DAYS * DAY
                or now - max(last or 0, parse_ts(rec.get("last_patched_at")) or 0) < UNUSED_DAYS * DAY):
            continue
        by = rec.get("created_by")
        ours = by in ("agent", "learn") or (
            rel.partition("/")[0] in our_folders and name not in bundled and by != "installed")
        unused.append({"name": name, "ours": ours, "state": str(rec.get("state") or "active"),
                       "last": last, "created": created})
        chars += skill["chars"]
    unused.sort(key=lambda s: (not s["ours"], s["last"] or 0, s["name"]))
    return {"unused": unused, "total": len(skills), "tokens": round(chars / 4), "since": since, "early": early}


def _date(t: float) -> str:
    return date_fmt(datetime.fromtimestamp(t, tz()), "%d.%m.%Y")


def card(data: dict | None) -> str:
    head = f'<div class="card full" id="skilluse"><div class="uhead"><h3>{esc(_("Skills nobody uses"))}</h3>'

    def note(cls: str, pill: str, words: str) -> str:
        return head + f'<span class="pill {cls}">{esc(pill)}</span></div><div class="algo">{esc(words)}</div></div>'

    if data is None:
        return note("p-part", _("no data"), _("Skill use could not be checked: skills/.usage.json is missing or cannot be read, or cron/jobs.json is broken."))
    if data["early"]:
        return note("p-avail", _("too early to judge"), _("A skill counts as unused after {d} days without a single opening.").format(d=UNUSED_DAYS) + " " + (
            _("Hermes has kept count here only since {date}.").format(date=_date(data["since"])) if data["since"]
            else _("Hermes has not counted anything here yet.")))
    unused = data["unused"]
    if not unused:
        return note("p-ok", _("nothing extra"), _("Every skill was opened in the last {d} days, is new, is pinned by you or is needed by a scheduled job.").format(d=UNUSED_DAYS))
    shown = unused[:TOP_N]
    groups = ""
    for ours, title in ((True, _("The agent's own")), (False, _("Built-in and installed"))):
        chips = "".join(
            f'<span class="chip">{esc(s["name"])} <span class="muted">· {esc(_date(s["last"]) if s["last"] else _("never"))}</span></span>'
            for s in shown if s["ours"] is ours)
        if chips:
            groups += f'<div class="ubp" style="margin-top:14px">{esc(title)}</div><div class="chips" style="margin-top:6px">{chips}</div>'
    if len(unused) > TOP_N:
        groups += f'<div class="ubp" style="margin-top:10px">{esc(_("…and {n} more").format(n=len(unused) - TOP_N))}</div>'
    size = _("Not opened for {d} days or more; next to the name is the last time. Together they take about {t} tokens of the instructions sent to the model with every request.").format(
        d=UNUSED_DAYS, t=num(data["tokens"]))
    if data["tokens"] < SMALL:
        size += " " + _("That is not much: this is about order rather than savings.")
    return (head + f'<span class="pill p-part">{len(unused)} {esc(pl(data["total"], _("of {n} skill|of {n} skills")))}</span></div>'
            f'<div style="font-size:12.5px">{esc(size)}</div>{groups}<div class="algo">'
            + _("To switch a skill off, run <code>hermes skills config</code> on the server and untick it, or add its name to <code>skills.disabled</code> in config.yaml. Nothing is deleted, and it works from the next conversation on. Skills you pinned and skills used by scheduled jobs are not listed.")
            + '</div></div>')
