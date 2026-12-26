"""The Config view inside Hermes: what the owner has set in config.yaml, by subject.

Hermes writes into config.yaml only what differs from its defaults or was set by hand, so the file alone answers "what is
set on this agent". The defaults themselves would have to come from the core, which this build never imports: the view of a
separate installation, gen_config.py, does that.

The page may be shown to somebody, so a value is shown only if it looks like a setting: yes or no, a number, a word such as a model, a
time or a zone. Everything else is said to be there, and how much of it. In the sections anybody can write into (plugins,
messengers, MCP servers, whatever this page does not know) and in those made for secrets a word is shown only if it is one of
WORDS, and a number only if it is small or by its name a size.
"""
from __future__ import annotations

import re
import sys

from .common import esc, home
from .config import Config
from .i18n import _, pl
from .read_yaml import read_yaml
from .render import script_tag, view_head

MOST = 600              # rows; more is not a page to read, and the frame of Hermes has a limit
DEEPEST = 8

# {group: the sections of config.yaml whose words are Hermes' own}. The sections of "chats" and "plugins" are left open to others.
GROUPS = {
    "model": "model providers custom_providers fallback_providers fallback_model fallback credential_pool_strategies model_catalog model_overrides "
             "models_dev auxiliary moa openrouter bedrock vertex nous local_runtime prompt_caching delegation smart_model_routing",
    "agent": "agent toolsets tools tool_output tool_loop_guardrails goals loops code_execution kanban context_file_max_chars context_file_read_timeout "
             "file_read_max_chars max_concurrent_sessions max_live_sessions cron timezone",
    "memory": "memory compression context session sessions session_reset checkpoints skills curator",
    "safety": "approvals command_allowlist security privacy hooks_auto_accept secrets vault auth proxy",
    "tools": "terminal web browser x_search vision computer_use bot_desktop lsp worktrees worktree_min_free_gb attachments mcp mcp_discovery_timeout "
             "mcp_single_query_discovery_timeout",
    "voice": "tts stt voice wake_word",
    "look": "display dashboard webapp desktop streaming human_delay onboarding paste_collapse_threshold paste_collapse_threshold_fallback "
            "paste_collapse_char_threshold",
    "chats": "gateway platforms platform_toolsets platform_hints telegram discord slack whatsapp signal matrix mattermost line weixin qqbot email "
             "hosted_rooms bot_mode quick_commands group_sessions_per_user unauthorized_dm_behavior",
    "plugins": "plugins mcp_servers hooks",
    "system": "database runtime logging network monitoring telemetry updates doctor _config_version",
}
GROUP_OF = {section: group for group, sections in GROUPS.items() for section in sections.split()}
OPEN = frozenset(("chats", "plugins", "other"))
OPEN_SECTIONS = frozenset("secrets auth vault proxy command_allowlist".split())
FRAMES = frozenset("extra config settings options entries tools".split())   # maps of settings; a map under any other name may be one of people
NAMES_OF_PLUGINS = (["plugins", "enabled"], ["plugins", "disabled"])        # the capability map names them too
WORDS = frozenset("auto on off none default all new never always manual smart ask allow deny pair open closed local cloud remote polling webhook websocket socket "
                  "stdio http https sse oauth low medium high minimal debug info warning error text markdown html".split())

# ── what is not shown ─────────────────────────────────────────────────

_SECRET = frozenset("key keys token tokens secret secrets pass passwd password passwords passphrase credential credentials auth authorization bearer "
                    "cookie cookies jwt dsn webhook pin otp pat salt signature".split())
_SECRET_PART = re.compile(r"passw|passphrase|secret|credential|api_?key|(?:access|auth|bot|client|private|session)_?(?:key|token|string)", re.I)
_PERSON = frozenset("id ids chat chats user users username nickname channel channels room rooms guild guilds group groups thread threads topic topics owner "
                    "owners admin admins phone phones email emails mail handle handles contact contacts recipient recipients sender senders people person "
                    "family human deliver delivery origin account accounts address name names allowlist".split())
# What the owner wrote, or hands to a program: only how much of it there is
_CONTENT = frozenset("env environment headers args command commands cmd query params cookies body prompt prompts personality personalities "
                     "instructions description hint hints allowlist".split())
_PLAIN = frozenset("record_key model_id voice_id".split())                  # named like a key or an id, and neither
_SIZE = frozenset("bytes tokens chars size max min limit length window budget ms seconds secs timeout threshold port ttl interval count percent".split())
_KNOWN_KEY = re.compile(r"(?<![A-Za-z0-9])(?:sk|pk|rk|gh[a-z]|github_pat|xox[a-z]|hf|gsk|ctk|glpat|nvapi|tvly|pplx|AIza|AKIA|eyJ)[-_]?(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{8,}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_./-]{0,47}")
_WORD = re.compile(r"[A-Za-z0-9*_][A-Za-z0-9._:/,+*%-]{0,79}")
_TIMES = re.compile(r"[0-9*/,:.%+ -]{1,40}")                              # 0 3 * * 1-5, 23:00 - 07:30
_VARIABLE = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_VARIABLE_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_ADDRESS = re.compile(r"([a-z][a-z0-9+.-]{1,11})://(?:[^/?#\s]*@)?([A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(:\d{1,5})?(.*)", re.S | re.I)
_LOCAL = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?")
_FOLDER = re.compile(r"(?:~|\.{1,2}|\$\w+|\$\{\w+\}|[A-Za-z]:)?[\\/]")
_DATE = re.compile(r"(?<!\d)20\d\d[01]\d[0-3]\d(?!\d)")                    # claude-haiku-4-5-20251001


def _words(name: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", name)]


def _random(text: str) -> bool:
    """Looks like a key, an id or a phone number and not like a word somebody chose."""
    if _KNOWN_KEY.search(text):
        return True
    plain = _DATE.sub("", text)
    if re.search(r"\d{6}", plain) or (sum(c.isdigit() for c in plain) > 8 and not re.search("[A-Za-z:]", plain)):
        return True
    for chunk in re.split(r"[^A-Za-z0-9]+", plain):
        turns = len(re.findall(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", chunk))
        cases = len(re.findall(r"[a-z][A-Z]|[A-Z][a-z]", chunk))
        if len(chunk) > 23 or (len(chunk) > 9 and (turns > 2 or cases > 4)):
            return True
    return False


def _name(name) -> str:
    """The name of a setting. In a map of chats or of people it is an id or a person."""
    text = str(name)
    return text if _NAME.fullmatch(text) and not _random(text) else _("‹hidden›")


def address(text: str) -> str:
    """The scheme and the host of an address. What is before and after them may be a login, a folder or a key."""
    found = _ADDRESS.fullmatch(text.strip())
    if not found:
        return text.strip().split("://", 1)[0] + "://…"
    scheme, host, port, rest = found.groups()
    return f"{scheme}://{_('‹hidden›') if _random(host) else host}{port or ''}" + ("/…" if rest.strip("/") else "")


def _text(text: str) -> tuple[str, bool]:
    """(what to show for a text, whether something was left out)."""
    if re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", text):
        shown = address(text)
        return shown, shown != text.rstrip("/")
    if _FOLDER.match(text):
        return _("a folder or a file"), True        # its last part may be the name of a person as well as the first
    if _LOCAL.fullmatch(text) or (_TIMES.fullmatch(text) and not _random(text)):
        return text, False
    if _WORD.fullmatch(text):
        return (_("‹hidden›"), True) if _random(text) else (text, False)
    return pl(len(text), _("text, {n} character|text, {n} characters")), True


def _value(names: list[str], value, open_to_all: bool) -> tuple[str, bool]:
    """(what to show for a value that is not a map to go into, whether something was left out)."""
    if value is None or value == [] or value == {} or (isinstance(value, str) and not value.strip()):
        return _("empty"), False
    if isinstance(value, bool):
        return (_("yes") if value else _("no")), False
    own = next((n for n in reversed(names) if not n.isdigit()), "")
    # the section itself is not counted: `secrets.bitwarden.enabled` is no secret. A model or a provider may have a name.
    counted = [n for n in names[1:] or names if n not in _PLAIN and not (n == "name" and GROUP_OF.get(names[0]) == "model")]
    said = {w for n in counted for w in _words(n)}
    secret = bool(said & _SECRET) or any(_SECRET_PART.search(n) for n in counted)
    if isinstance(value, str) and re.fullmatch(r"\d{1,15}", value.strip()):
        value = int(value)
    if isinstance(value, (int, float)):
        size = bool(set(_words(own)) & _SIZE)
        if not size and (secret or said & _PERSON or abs(value) >= (100 if open_to_all else 1_000_000) or value < -1000):
            return _("‹hidden›"), True
        return f"{value:g}" if isinstance(value, float) else str(value), False
    if isinstance(value, (list, tuple, dict)):
        if not isinstance(value, dict) and not secret and not said & (_PERSON | _CONTENT) and len(value) <= 8:
            shown = [_value(names, one, open_to_all) for one in value if not isinstance(one, (list, tuple, dict))]
            if len(shown) == len(value) and not any(left_out for _shown, left_out in shown):
                return ", ".join(text for text, _left_out in shown), False
        return pl(len(value), _("{n} entry|{n} entries")), True
    text = str(value).strip()
    if text in WORDS or _VARIABLE.fullmatch(text) or (own.endswith("_env") and _VARIABLE_NAME.fullmatch(text) and not _random(text)):
        return text, False                          # of a variable this is the name, not what is in it
    if open_to_all or secret or said & _PERSON:
        return _("‹hidden›"), True
    if said & _CONTENT:
        return pl(len(text), _("text, {n} character|text, {n} characters")), True
    return _text(text)


def rows(data) -> list[tuple[str, str, str, bool]]:
    """(group, setting, value, whether something of it was left out) of every setting, in the order of the groups."""
    out: list[tuple[str, str, str, bool]] = []

    def go(group: str, names: list[str], shown: list[str], value, depth: int) -> None:
        if len(out) >= MOST:
            return
        open_to_all = names not in NAMES_OF_PLUGINS and (group in OPEN or names[0] in OPEN_SECTIONS)
        inside = set(_words(names[-1])) if len(names) > 1 or names[0] in _CONTENT else set()
        closed = bool(inside & (_SECRET | _PERSON | _CONTENT)) or depth >= DEEPEST
        if isinstance(value, dict) and value and not closed:
            # platforms.telegram and mcp_servers.notes are names of things, telegram.extra.<whoever it is> need not be
            things = not open_to_all or (names[0] in ("platforms", "mcp_servers", "plugins") and len(names) == 1) or names == ["plugins", "entries"]
            for key, one in value.items():
                known = things or not isinstance(one, dict) or str(key) in FRAMES
                go(group, names + [str(key)], shown + [_name(key) if known else _("‹hidden›")], one, depth + 1)
        elif isinstance(value, (list, tuple)) and not closed and any(isinstance(one, dict) for one in value):
            for number, one in enumerate(value, 1):
                go(group, names + [str(number)], shown + [str(number)], one, depth + 1)
        else:
            text, left_out = _value(names, value, open_to_all)
            out.append((group, ".".join(shown), text, left_out or shown != names))

    sections = sorted(data.items(), key=lambda kv: list(GROUPS).index(GROUP_OF.get(str(kv[0]), "")) if str(kv[0]) in GROUP_OF else len(GROUPS)) \
        if isinstance(data, dict) else []
    for section, value in sections:
        go(GROUP_OF.get(str(section), "other"), [str(section)], [_name(section)], value, 0)
    return out


# ── the page ──────────────────────────────────────────────────────────

def _titles() -> dict:
    return {
        "model": (_("Model and reserves"), _("who answers, who steps in, and which model does the side work")),
        "agent": (_("How the agent works"), _("its tools, the limits of one answer, cron jobs and the time zone")),
        "memory": (_("Memory and long conversations"), _("what is remembered, when a long chat is compressed, skills")),
        "safety": (_("Safety"), _("what the agent has to ask about, and what is kept out of chats and logs")),
        "tools": (_("Terminal, web and other tools"), _("where commands run, how the agent searches and reads pages")),
        "voice": (_("Voice"), _("speech to text and back")),
        "look": (_("Display"), _("how answers look in the app and in the terminal")),
        "chats": (_("Messengers"), _("where the agent can be written to; names and ids are not shown")),
        "plugins": (_("Plugins and MCP servers"), _("what is added to Hermes; the texts in it are not shown")),
        "system": (_("Under the hood"), _("database, logs, updates")),
        "other": (_("Other sections"), _("this page does not know them, so their texts are not shown")),
    }


JS = """(function(){
  var q = document.getElementById("cfq"), empty = document.getElementById("cfempty");
  var secs = [].slice.call(document.querySelectorAll("#v-cfg .cfsec"));
  q.addEventListener("input", function(){
    var needle = q.value.trim().toLowerCase(), any = false;
    secs.forEach(function(s){
      var shown = false;
      [].slice.call(s.querySelectorAll("tr.cfrow")).forEach(function(r){
        var ok = r.textContent.toLowerCase().indexOf(needle) >= 0;
        r.style.display = ok ? "" : "none"; shown = shown || ok;
      });
      s.style.display = shown ? "" : "none"; any = any || shown;
    });
    empty.style.display = any ? "none" : "block";
  });
})();"""


def _section(body: str) -> str:
    return f'<section class="view" id="v-cfg">{body}</section>'


def unreadable(cfg: Config) -> str:
    return _section(view_head(cfg, _("Configuration"), _("Config"), _("What is set in config.yaml of this agent."))
                    + f'<div class="card"><h3>{_("config.yaml could not be read")}</h3>'
                      f'<p style="margin:0">{_("Hermes itself may read it: hermes config check says whether it is in order.")}</p></div>')


def view(cfg: Config) -> str:
    path = home() / "config.yaml"
    try:
        data = read_yaml(path.read_bytes().decode("utf-8-sig", "replace")) if path.is_file() else None
        if not isinstance(data, (dict, type(None))):
            raise ValueError("not a mapping")
        found = rows(data)
    except Exception as error:  # noqa: BLE001 — two libraries with errors of their own; the message quotes the file, the log is not private
        print(f"[section] config-map: config.yaml not read ({type(error).__name__})", file=sys.stderr)
        return unreadable(cfg)
    lead = _("What is set in config.yaml of this agent. What is not here runs on the defaults of Hermes.")
    if not found:
        return _section(view_head(cfg, _("Configuration"), _("Config"), lead) + f'<div class="card"><p style="margin:0">{_("Nothing is set yet.")}</p></div>')
    left_out = sum(1 for row in found if row[3])
    meta = pl(len(found), _("<b>{n}</b> setting|<b>{n}</b> settings"))
    if left_out:
        meta += " · " + pl(left_out, _("<b>{n}</b> shown without its content|<b>{n}</b> shown without their content"))
    if len(found) >= MOST:
        meta += " · " + _("only the first {n} are shown").format(n=MOST)
    lead += " " + _("Keys, ids, people, folders and texts are left out: it is only said that they are there.")
    body = ""
    for group, (title, note) in _titles().items():
        lines = "".join(f'<tr class="cfrow"><td><code class="cfk">{esc(name)}</code></td><td class="cfv{" out" if out else ""}">{esc(text)}</td></tr>'
                        for own, name, text, out in found if own == group)
        if lines:
            body += (f'<div class="sec cfsec"><div class="sec-h"><h2>{esc(title)}</h2><span class="ln"></span><span class="note">{esc(note)}</span></div>'
                     f'<div class="tw"><table class="cfset"><thead><tr><th>{_("Setting")}</th><th>{_("Value")}</th></tr></thead><tbody>{lines}</tbody></table></div></div>')
    search = (f'<div class="controls cfctl"><input id="cfq" type="search" placeholder="{esc(_("Search by setting or value…"))}" aria-label="{esc(_("Search by setting or value…"))}"></div>'
              f'<div id="cfempty" class="cfempty" style="display:none">{_("Nothing found.")}</div>')
    return _section(view_head(cfg, _("Configuration"), _("Config"), esc(lead), meta) + search + body + script_tag(JS))
