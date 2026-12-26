"""«Background tasks» — what the side calls of the agent cost and which setting changes each.

Beside the answers themselves Hermes calls a model for chat titles, pictures, compression and so
on, and books such a call under its name in `session_model_usage.task`. The rows are cut and
priced by gen_models.cut(), so they are the helper part of the cards of the same tab.

The list below is what the core (v1.1.0) really books. It records a call only inside a turn
(agent/aux_accounting.py), so goal_judge, group_router, profile_describer, monitor and the kanban_*
tasks, which run between turns or from the command line, never get here; the curator and a
/review subagent are conversations of their own; the calls of moa_* are added to the conversation.
"""
from __future__ import annotations

import sqlite3

from . import periods
from .common import connect_ro, esc, fmt_tok, fmt_usd, home, num, sec, yaml_get
from .gen_models import cut, model_cell, money
from .i18n import _

ROWS = 8
_SUMS = ("calls", "in_tok", "out_tok")

# How the core reads the setting of a task:
#   slot  — auxiliary.<task>: provider, model or base_url, any of them is enough (agent/auxiliary_client.py)
#   fork  — auxiliary.<task>, but only a provider together with a model (agent/background_review.py)
#   image — image_gen.<service>.model, then image_gen.model; without them the service picks its own (plugins/image_gen)
#   chat  — always the model of the chat; the setting only governs how often such a call is made
TASKS = {
    "vision": "slot", "compression": "slot", "approval": "slot", "mcp": "slot", "title_generation": "slot",
    "memory_query_rewrite": "slot", "tts_audio_tags": "slot",
    "voice_chat": "slot",           # agent/voice_turn_route.py: a spoken turn of the conversation itself
    "background_review": "fork", "side_question": "fork",
    "image_generation": "image", "cache_warm": "chat", "prompt_suggestion": "chat",
}
OTHER_SETTINGS = {"image_generation": "image_gen.model", "cache_warm": "prompt_caching.cache_ttl",
                  "prompt_suggestion": "display.prompt_suggestions"}
CONVERSATION = "voice_chat"
_UNSET = ("", "auto", "main", "null", "~")


def is_set(path: str) -> bool:
    return yaml_get(path).lower() not in _UNSET


def setting_of(task: str) -> str | None:
    of_service = f"image_gen.{yaml_get('image_gen.provider')}.model"
    if task == "image_generation" and is_set(of_service):
        return of_service
    return OTHER_SETTINGS.get(task) or (f"auxiliary.{task}.model" if task in TASKS else None)


def has_own_model(task: str) -> bool:
    """The owner can give this task another model without touching the chat."""
    return TASKS.get(task) in ("slot", "fork", "image")


def _pinned(task: str) -> bool | None:
    """True: a model is set for the task; False: it is not; None: there is nothing to set or config.yaml is not there."""
    if not has_own_model(task) or not (home() / "config.yaml").is_file():
        return None
    if TASKS[task] == "image":
        return is_set(setting_of(task))
    provider, model, url = (is_set(f"auxiliary.{task}.{key}") for key in ("provider", "model", "base_url"))
    return provider and model if TASKS[task] == "fork" else provider or model or url


def collect(days: int = 30) -> dict | None:
    """{"rows": [{"task", "model", "owner", "kind", "usd", "calls", "in_tok", "out_tok", "setting", "pinned"}],
    "separated": bool}, the most expensive first; "kind", "owner" and "usd" are those of gen_models.cut().
    None = could not be checked; `separated` is False when this state.db does not name the tasks."""
    try:
        db = connect_ro()
        if db is None:
            return None
        try:
            if "task" not in {r[1] for r in db.execute("PRAGMA table_info(session_model_usage)")}:
                db.execute("SELECT id FROM sessions LIMIT 1")       # not a database of the agent at all: an error
                return {"rows": [], "separated": False}
            found = [r for _entry, part in cut(db, ("task", "model"), only="helper = 1", days=days) for r in part]
        finally:
            db.close()
    except sqlite3.Error:
        return None
    rows = [{**{k: r[k] for k in ("task", "model", "owner", "kind", "usd") + _SUMS},
             "setting": setting_of(r["task"]), "pinned": _pinned(r["task"])} for r in found]
    return {"rows": sorted(rows, key=lambda r: (-(r["usd"] or 0), -r["calls"], r["task"], r["model"])), "separated": True}


def task_words(task: str) -> tuple[str, str]:
    """(name, what it is for) of a task, plain text."""
    known = {
        "vision": (_("Looking at pictures"), _("describes photos and screenshots for the agent")),
        "compression": (_("Shortening long chats"), _("retells the old part of a long chat so that it fits")),
        "approval": (_("Checking risky commands"), _("decides whether a command may run without asking you")),
        "mcp": (_("Requests of connected services"), _("a connected service asks the agent's model for an answer")),
        "title_generation": (_("Chat titles"), _("gives a new chat its name")),
        "memory_query_rewrite": (_("Wording of memory searches"), _("turns your message into a query to the memory")),
        "tts_audio_tags": (_("Intonation of spoken replies"), _("marks up a text before it is read aloud")),
        "voice_chat": (_("Voice replies"), _("a conversation, not a background task: answers to what you said aloud")),
        "background_review": (_("Review after an answer"), _("decides what to keep in memory and skills")),
        "side_question": (_("Side questions"), _("answers /btw without touching the chat")),
        "image_generation": (_("Drawing pictures"), _("makes an image you asked for")),
        "cache_warm": (_("Keeping the chat warm"), _("a short request during a pause, so that the next answer costs less")),
        "prompt_suggestion": (_("Hints for the next message"), _("guesses what you are going to type")),
    }
    if task in known:
        return known[task]
    kind, _colon, plugin = task.partition(":")
    if kind in ("plugin_fork", "plugin_side_question"):
        return _("Plugin {name}").format(name=plugin or "?"), _("its own work beside the chat")
    return task, _("a task this dashboard does not know")


def _setting_cell(r: dict) -> str:
    if not r["setting"]:
        return "—"
    state = {"cache_warm": _("always the model of the chat; this is how long its cache lives"),
             "prompt_suggestion": _("always the model of the chat; false turns the hints off")}.get(r["task"])
    if state is None:
        state = (_("config.yaml not found") if r["pinned"] is None else _("set") if r["pinned"] else
                 _("not set: the image service picks the model") if r["task"] == "image_generation" else
                 _("not set: follows the main model"))
    return f'<code>{esc(r["setting"])}</code><span class="sm">{esc(state)}</span>'


def section(data: dict) -> str:
    """`data`: collect() of every period."""
    return sec(_("Background tasks: what they cost and what changes them"), _("already inside the cards of this tab"),
               periods.per(lambda days: card(data[days], days)), sec_id="helpers")


def card(data: dict | None, days: int = 30) -> str:
    def block(pill: str, body: str) -> str:
        return f'<div class="card full"><div class="cxpt">{esc(periods.name(days))}</div>{pill}{body}</div>'

    def note(text: str, pill: str = "") -> str:
        head = f'<div class="uhead"><span class="pill p-part">{esc(pill)}</span></div>' if pill else ""
        return block(head, f'<div class="algo">{esc(text)}</div>')

    if data is None:
        return note(_("Background tasks could not be checked: state.db is missing or cannot be read."), _("no data"))
    if not data["separated"]:
        return note(_("This version of Hermes does not keep background tasks apart from the conversations, so what they cost is not known. The money itself is in the cards of this tab."), _("no data"))
    rows = data["rows"]
    if not rows:
        return note(_("Hermes has booked no background requests in this period."))

    def line(label: str, paid: str, setting: str, model: str, part: list[dict], cls: str = "") -> str:
        calls, i, o = (sum(r[k] for r in part) for k in _SUMS)
        return (f'<tr{cls}><td>{label}</td><td>{esc(paid)}</td><td style="text-align:start">{setting}</td>'
                f'<td style="text-align:start">{model}</td><td>{num(calls)}</td><td>{fmt_tok(i)}</td><td>{fmt_tok(o)}</td></tr>')

    def total(part: list[dict]) -> str:
        usd = [r["usd"] for r in part if r["usd"] is not None]
        return "≈" + fmt_usd(sum(usd)) if usd else "—"

    body = ""
    for r in rows[:ROWS]:
        name, purpose = task_words(r["task"])
        body += line(f'{esc(name)}<span class="sm">{esc(purpose)}</span>', money(r["kind"], r["usd"]), _setting_cell(r), model_cell(r), [r])
    rest = rows[ROWS:]
    if rest:
        body += line(f'<span class="muted">{esc(_("…and {n} more").format(n=len(rest)))}</span>', total(rest), "", "", rest)
    body += line(f'<b>{esc(_("Total"))}</b>', total(rows), "", "", rows, ' class="sum"')
    heads = ((_("Task"), ""), (_("Money"), ""), (_("Setting in config.yaml"), ' style="text-align:start"'),
             (_("Model"), ' style="text-align:start"'), (_("Requests"), ""), (_("Input"), ""), (_("Answer"), ""))
    head = "".join(f"<th{style}>{esc(h)}</th>" for h, style in heads)
    notes = [_("Money is an estimate by the same rule as in the cards above; it is not added to them, it is a part of them."),
             _("To give a task another model, set <code>.provider</code> next to <code>.model</code>: the review after an answer and the side questions ignore a model without a provider."),
             _("Hermes books here only what it does during a chat: checks of goals, sorting of the task board and the like leave no trace in this table.")]
    return block("", f'<div class="tw"><table class="jtab"><tr>{head}</tr>{body}</table></div>'
                     f'<div class="algo" style="margin-top:12px">{" ".join(notes)}</div>')
