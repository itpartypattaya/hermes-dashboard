"""connectors.html — the capability map: what this agent can do, by the rules of Hermes itself.

A setting is not repeated but judged the way the core judges it (v1.1.1): plugins are off until listed, an MCP server is on
until switched off, a channel is described in four places, a set of tools can be taken away as a whole. Six states:

    ok       it did its work in the last 30 days: a tool answered, a model replied, somebody wrote through the channel
    on       switched on, by config.yaml or by default; a key it needs is named
    off      switched off, and by which setting
    lack     it is there, but cannot work without what is named
    none     the settings name it, and it is not installed
    unknown  a key decides, and the files with the keys (.env, auth.json) are not opened; or the version of Hermes does

"Off" is stronger than any use: what was switched off today did work yesterday.
Curated: dashboard.json connectors.descriptions / connectors.extra_cards.

config.yaml is read with PyYAML or ruamel.yaml when available, otherwise through the Hermes
venv python (paths.venv_python) — the system python usually has no yaml.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .common import esc, fmt_age, home, parse_ts, primary, read_text_safe, recorded_id, rows, recall, usage_from
from .config import Config, current
from .i18n import _, pl, set_lang
from .read_yaml import read_yaml
from . import gen_memory, gen_memory_work, gen_settings_file, gen_tool_failures, render, skill_files, sysinfo

DAY = 86400
STATES = ("ok", "on", "part", "off", "lack", "none", "unknown")
# the words of dashboard.json in older versions; a card of the owner is a statement, not a proof
OWNERS_WORD = {"ok": "on", "avail": "off", "no": "none"}

PROV_NAME = {"openai-codex": "Codex", "openai": "OpenAI", "gemini": "Gemini", "nous": "Nous",
             "groq": "Groq", "anthropic": "Claude", "openrouter": "OpenRouter", "edge": "Edge TTS"}
SVC_TITLE = {"gmail": "Gmail", "drive": "Google Drive", "docs": "Google Docs", "sheets": "Google Sheets", "calendar": "Google Calendar",
             "slides": "Google Slides", "forms": "Google Forms", "tasks": "Google Tasks", "contacts": "Google Contacts", "chat": "Google Chat",
             "notion": "Notion"}
# how the tools of that server are called, where it is not by the name of the service
SVC_TOOLS = {"docs": "_docs?(_|$)", "sheets": "sheet", "calendar": "calendar|event|freebusy", "slides": "presentation|slide",
             "forms": "_forms?(_|$)", "tasks": "_tasks?(_|$)", "contacts": "contact", "chat": "space|chat"}

# ── what the core has built in; contract/ compares these tables with the newest release ──
# plugins/platforms/*/plugin.yaml, `requires_env`, and the four channels of gateway/config.py that are no plugins
CHANNELS = {
    "telegram": ("Telegram", "TELEGRAM_BOT_TOKEN"), "discord": ("Discord", "DISCORD_BOT_TOKEN"),
    "slack": ("Slack", "SLACK_BOT_TOKEN + SLACK_APP_TOKEN"), "whatsapp": ("WhatsApp", "WHATSAPP_ENABLED"),
    "whatsapp_cloud": ("WhatsApp Business", "WHATSAPP_CLOUD_PHONE_NUMBER_ID + WHATSAPP_CLOUD_ACCESS_TOKEN"),
    "line": ("LINE", "LINE_CHANNEL_ACCESS_TOKEN + LINE_CHANNEL_SECRET"), "signal": ("Signal", "SIGNAL_HTTP_URL + SIGNAL_ACCOUNT"),
    "matrix": ("Matrix", "MATRIX_HOMESERVER + MATRIX_ACCESS_TOKEN"), "mattermost": ("Mattermost", "MATTERMOST_URL + MATTERMOST_TOKEN"),
    "email": ("Email", "EMAIL_ADDRESS + EMAIL_PASSWORD + EMAIL_SMTP_HOST"),
    "sms": ("SMS", "TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN + TWILIO_PHONE_NUMBER"),
    "teams": ("Microsoft Teams", "TEAMS_CLIENT_ID + TEAMS_CLIENT_SECRET + TEAMS_TENANT_ID"),
    "google_chat": ("Google Chat", "GOOGLE_CHAT_SERVICE_ACCOUNT_JSON"), "bluebubbles": ("iMessage (BlueBubbles)", "BLUEBUBBLES_SERVER_URL + BLUEBUBBLES_PASSWORD"),
    "photon": ("iMessage (Photon)", "PHOTON_PROJECT_ID + PHOTON_PROJECT_SECRET"), "irc": ("IRC", "IRC_SERVER + IRC_CHANNEL + IRC_NICKNAME"),
    "ntfy": ("ntfy", "NTFY_TOPIC"), "simplex": ("SimpleX", "SIMPLEX_WS_URL"), "buzz": ("Buzz", "BUZZ_RELAY_URL + BUZZ_PRIVATE_KEY"),
    "raft": ("Raft", "RAFT_PROFILE"), "a2a": ("A2A", ""),
    "api_server": ("API", "API_SERVER_KEY"), "webhook": ("Webhook", "WEBHOOK_ENABLED"),
    "msgraph_webhook": ("Microsoft Graph", "MSGRAPH_WEBHOOK_CLIENT_STATE"), "relay": ("Relay", "GATEWAY_RELAY_URL"),
}
# hermes_cli/left_core_migration/rows.py: channels that are plugins now, {channel: (name, plugin)}
LEFT_CHANNELS = {"feishu": ("Feishu", "feishu"), "dingtalk": ("DingTalk", "dingtalk"), "wecom": ("WeCom", "wecom"),
                 "wecom_callback": ("WeCom callback", "wecom"), "weixin": ("Weixin", "weixin"), "qqbot": ("QQ", "qqbot"),
                 "yuanbao": ("Yuanbao", "yuanbao"), "homeassistant": ("Home Assistant", "homeassistant")}
# the same table: other plugins under the names they had inside the core
LEFT_PLUGINS = {"observability/langfuse": "langfuse", "google_meet": "google-meet", "teams_pipeline": "teams-pipeline",
                "model-providers/google": "google"}
# plugins/ of the core; a provider of these kinds works without being listed, the first two wait for plugins.enabled
BUNDLED = frozenset((
    "disk-cleanup", "security-guidance", "browser/browser_use", "browser/browserbase", "browser/firecrawl", "dashboard_auth/basic",
    "dashboard_auth/drain", "dashboard_auth/nous", "dashboard_auth/self_hosted", "dashboard_auth/session_token", "delegation/default",
    "image_gen/deepinfra", "image_gen/fal", "image_gen/krea", "image_gen/meta-ai", "image_gen/openai", "image_gen/openai-codex",
    "image_gen/openrouter", "image_gen/xai", "video_gen/deepinfra", "video_gen/fal", "video_gen/openrouter", "video_gen/xai",
    "web/brave_free", "web/ddgs", "web/exa", "web/firecrawl", "web/keenable", "web/openai_native", "web/parallel", "web/perplexity",
    "web/searxng", "web/tavily", "web/xai"))
# the keys of the services; one that works without a key is not here
STT_KEYS = {"groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY", "mistral": "MISTRAL_API_KEY", "xai": "XAI_API_KEY",
            "elevenlabs": "ELEVENLABS_API_KEY", "deepinfra": "DEEPINFRA_API_KEY", "gemini": "GEMINI_API_KEY"}
TTS_KEYS = {**{k: v for k, v in STT_KEYS.items() if k != "groq"}, "minimax": "MINIMAX_API_KEY"}
WEB_KEYS = {"tavily": "TAVILY_API_KEY", "perplexity": "PERPLEXITY_API_KEY", "searxng": "SEARXNG_URL", "brave-free": "BRAVE_SEARCH_API_KEY",
            "xai": "XAI_API_KEY"}
FREE_WEB = {"exa": "EXA_API_KEY", "parallel": "PARALLEL_API_KEY", "firecrawl": "FIRECRAWL_API_KEY", "keenable": "KEENABLE_API_KEY"}
_CLOUD_BROWSERS = {"browserbase": ("Browserbase", "BROWSERBASE_API_KEY"), "browser-use": ("Browser Use", "BROWSER_USE_API_KEY"),
                   "browser_use": ("Browser Use", "BROWSER_USE_API_KEY"), "firecrawl": ("Firecrawl", "FIRECRAWL_API_KEY")}


# ── config.yaml, in any shape a person can leave it ───────────────────

def load_yaml_config() -> dict | None:
    """None = the file is there and could not be read: then nothing is known, not even the defaults."""
    p = home() / "config.yaml"
    if not p.is_file():
        return {}
    try:
        return _dict(read_yaml(p.read_text(encoding="utf-8-sig", errors="replace")))
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001
        # the message quotes the line, which may hold a key; the log is not private
        sys.stderr.write(f"[connectors] config.yaml did not parse ({type(e).__name__}), see: hermes config check\n")
        return None
    py = current().venv_python
    if py and os.path.isfile(py):
        try:
            r = subprocess.run([py, str(Path(__file__).parent / "read_yaml.py"), str(p)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            if r.returncode == 0:
                return _dict(json.loads(r.stdout or "{}"))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    sys.stderr.write("[connectors] config.yaml could not be read: no YAML library, no venv python, or a broken file; the capability map is minimal\n")
    return None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _section(y: dict, *path: str) -> dict:
    for key in path:
        y = _dict(y.get(key))
    return y


def _flag(value, default: bool) -> bool:
    """tools/mcp/models.py `_parse_boolish`, utils/booleans.py: yes and no as a person writes them."""
    if isinstance(value, str):
        return {**dict.fromkeys(("1", "true", "yes", "on"), True), **dict.fromkeys(("0", "false", "no", "off"), False)}.get(value.strip().lower(), default)
    return bool(value) if isinstance(value, (bool, int, float)) else default


def _names(value) -> list[str]:
    """agent/skill_utils.py `parse_config_string_list`: a list, a list written as text, or one name."""
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = ast.literal_eval(value.strip())
        except (ValueError, SyntaxError):
            return []
    return [value.strip()] if isinstance(value, str) else [str(v).strip() for v in value if v is not None] if isinstance(value, list) else []


# ── what was used in the last 30 days ─────────────────────────────────

def used(cfg: Config) -> dict:
    return recall(("used",), _used, cfg)        # once for all languages: it reads all messages of the month


def _used() -> dict:
    """{"tools" | "sources" | "models": {name: when last}}. Of a tool the last five answers are looked at: a tool whose
    sign-in ran out is called every day and answers nothing but errors. An old result that Hermes has cut down to one line
    ("[web_search] …") does not say how the call ended. A message is that of a person, not of the agent."""
    since = time.time() - 30 * DAY
    out: dict = {"tools": {}, "sources": {}, "models": {}}
    for r in rows("SELECT m.tool_name, m.timestamp, m.content FROM messages m JOIN (SELECT id, row_number() OVER "
                  "(PARTITION BY tool_name ORDER BY timestamp DESC) n FROM messages WHERE role = 'tool' AND coalesce(tool_name, '') <> '' "
                  "AND timestamp >= ?) t ON t.id = m.id WHERE t.n <= 5 ORDER BY m.timestamp DESC", (since,)):
        if (r["tool_name"] not in out["tools"] and not re.match(r"\[\w+\] ", str(r["content"] or ""))
                and not gen_tool_failures.how_it_failed(r["tool_name"], r["content"])):
            out["tools"][r["tool_name"]] = r["timestamp"]
    for r in rows("SELECT s.source, max(m.timestamp) last FROM messages m JOIN sessions s ON s.id = m.session_id "
                  "WHERE m.role = 'user' AND m.timestamp >= ? GROUP BY s.source", (since,)):
        out["sources"][str(r["source"])] = r["last"]
    for r in rows(f"SELECT billing_provider p, model, max(last_seen) last FROM {usage_from()} WHERE last_seen >= ? AND output_tokens > 0 "
                  "GROUP BY billing_provider, model", (since,)):
        out["models"][(str(r["p"] or ""), _short_model(r["model"]).lower())] = r["last"]
    return out


def _last(tools: dict, match) -> float:
    return max((at for name, at in tools.items() if match(name)), default=0)


def _card(nm: str, sv: str, state: tuple[str, str], ds: str, last: float = 0, key: str = "") -> dict:
    """`state` is (status, why); a use only proves what is switched on. `key` is named where it matters."""
    status, why = state
    ago = fmt_age(time.time() - last) if last else ""
    if last and status in ("on", "unknown"):
        status, why = "ok", ago
    elif last and status == "none":             # removed since, or a Hermes of the time when it was a part of the core
        status, why = "unknown", _("the version of Hermes")
        ds += " " + _("It was used {ago}, but its plugin is not here. An older Hermes has it inside, a newer one needs the plugin.").format(ago=ago)
    return {"nm": nm, "sv": sv, "status": status, "ds": ds, "why": why or (key if status in ("on", "unknown") else "")}


ON = ("on", "")
# tools/toolsets.py: bundles, and what of the cards here is in them; any other hermes-* has everything
_ALL_BUT_VOICE = {"web", "browser", "vision", "memory", "skills"}
BUNDLES = {"safe": {"web", "vision"}, "debugging": {"web"}, "coding": _ALL_BUT_VOICE, "hermes-acp": _ALL_BUT_VOICE,
           "hermes-api-server": _ALL_BUT_VOICE, "hermes-webhook": {"web", "vision"}}


def _saved(y: dict) -> dict:
    """{channel: the sets of tools it keeps}: platform_toolsets, written by `hermes tools`."""
    return {str(channel): _names(kept) for channel, kept in _section(y, "platform_toolsets").items()
            if isinstance(kept, list) or isinstance(kept, str) and kept.strip().startswith("[")}


def _missing_in(channels) -> str:
    names = sorted("CLI" if c == "cli" else _channel_name(c) for c in channels)
    return " " + _("Not available in: {where}.").format(where=", ".join(names)) if names else ""


def _held(y: dict, *sets: str) -> tuple[str, str]:
    """(the setting that takes these tools away everywhere, a note about the channels that go without them). A list of one
    channel never means everywhere: scheduled jobs and channels nobody named go by the lists of their own."""
    def has(kept: list[str]) -> bool:
        return bool(set(kept).union(*(BUNDLES.get(k, ()) for k in kept)) & {*sets, "all", "*"}
                    or any(k.startswith("hermes") and k not in BUNDLES for k in kept))
    off = _names(_section(y, "agent").get("disabled_toolsets"))
    if set(off).union(*(BUNDLES[k] for k in off if k in ("safe", "debugging"))) & {*sets, "all", "*"}:     # of the others only the extras go
        return "agent.disabled_toolsets", ""
    return "", _missing_in(c for c, kept in _saved(y).items() if not has(kept))


def _allowlist() -> list[str]:
    """Folders the owner keeps in git: `!/skills/<name>/` in .gitignore."""
    if not current().get("connectors.skills_from_gitignore", True):
        return []
    return re.findall(r"(?m)^[ \t]*!/skills/([^/\n]+)/[ \t]*$", read_text_safe(home() / ".gitignore"))


def _stock() -> set[str]:
    """What Hermes brought along: its own list."""
    return {line.partition(":")[0].strip() for line in read_text_safe(home() / "skills" / ".bundled_manifest").splitlines()} - {""}


def our_skill_names() -> list[str]:
    """Folders of skills/ with skills of the agent's own: the owner's list, else what Hermes did not bring along."""
    return _allowlist() or sorted({s["rel"].partition("/")[0] for s in own_skills()})


def own_skills() -> list[dict]:
    """The skills of skill_files.found() that did not come with Hermes. The owner's list in .gitignore names folders."""
    stock = _stock()
    listed = set(_allowlist())
    return [s for s in skill_files.found() if (s["rel"].partition("/")[0] in listed if listed else not {s["name"], s["path"].name} & stock)]


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0][:220]


def _desc(cfg: Config, key: str, lang: str, default: str) -> str:
    d = (cfg.get("connectors.descriptions", {}) or {}).get(key)
    return cfg.text(d, lang) if d else default


# ── data connectors ───────────────────────────────────────────────────

def _server(name: str, srv: dict, y: dict) -> tuple[str, str]:
    """tools/mcp/models.py `mcp_server_enabled`: on unless switched off. A server is `command` or `url`."""
    if not _flag(srv.get("enabled"), True):
        return "off", f"mcp_servers.{name}.enabled"
    if _flag(srv.get("disabled"), False):
        return "off", f"mcp_servers.{name}.disabled"
    if {name, f"mcp-{name}"} & set(_names(_section(y, "agent").get("disabled_toolsets"))):
        return "off", "agent.disabled_toolsets"
    command = str(srv.get("command") or "")
    if not command and not srv.get("url"):
        return "lack", _("a command or an address (url)")
    if os.path.isabs(command) and not os.path.exists(command) and not shutil.which(command):
        name = _program(command)
        return "lack", _("the program {f}").format(f=name) if name else _("the program it starts")
    return ON


def _program(command: str) -> str:
    """The name of the program; "" where arguments are written along with it: they may hold a key."""
    if re.search(r"\s", command) and not os.path.isfile(command):
        return ""
    name = re.split(r"[\\/]", command)[-1]
    return name if re.fullmatch(r"[\w.+ -]{1,60}", name) else ""


def _calls_of(servers: list[str], tools: dict) -> dict:
    """{server: {tool of that server: when}}. The core names them mcp__<server>__<tool>, older ones mcp_<server>_<tool>; there `my` is
    also the beginning of `my_notes`, so the longest name wins."""
    plain = {name: re.sub(r"\W", "_", name) for name in servers}
    out: dict = {name: {} for name in servers}
    for tool, at in tools.items():
        fits = [n for n, p in plain.items() if tool.startswith((f"mcp__{p}__", f"mcp_{p}_"))]
        if fits:
            name = max(fits, key=len)
            out[name][re.sub(f"^mcp__?{plain[name]}__?", "", tool)] = at
    return out


def _without_server(name: str, servers: dict, y: dict) -> str:
    """tools/toolsets.py `_merge_mcp_servers`: a channel goes without with `no_mcp`, an empty list, or a list of other servers."""
    out = []
    for channel, kept in _saved(y).items():
        named = {k[4:] if k.startswith("mcp-") and k not in servers else k for k in kept} & set(servers)
        if not kept or "no_mcp" in kept or named and name not in named:
            out.append(channel)
    return _missing_in(out)


def build_connectors(cfg: Config, y: dict, lang: str) -> list[dict]:
    cards = []
    mcp = {str(name): _dict(srv) for name, srv in _section(y, "mcp_servers").items()}     # `off:` is a name for a server too
    calls = _calls_of(list(mcp), used(cfg)["tools"])
    for name, srv in mcp.items():
        state, args, note = _server(name, srv, y), _names(srv.get("args")), _without_server(name, mcp, y)
        if name.replace("_", "-") == "google-workspace" or any("workspace-mcp" in a for a in [str(srv.get("command") or ""), *args]):
            cards += _google(cfg, name, args, state, calls[name], lang, note)
            continue
        url = str(srv.get("url") or "")
        which = _program(str(srv["command"])) if srv.get("command") else gen_settings_file.address(url) if "://" in url else ""
        cards.append(_card(SVC_TITLE.get(name.replace("google-", ""), name), "MCP", state,
                           _desc(cfg, name, lang, _("MCP server ({c}).").format(c=which[:60]) if which else _("MCP server.")) + note, max(calls[name].values(), default=0)))
    return cards


def _google(cfg: Config, name: str, args: list[str], state: tuple[str, str], calls: dict, lang: str, note: str) -> list[dict]:
    """One server, a card for every service: `gmail:send` names a level, `--tools gmail drive` only the services."""
    services = {m[1]: m[2] for m in (re.match(r"([a-z]+):([a-z_]+)$", a) for a in args) if m and m[1] in SVC_TITLE}
    if "--tools" in args:
        for a in args[args.index("--tools") + 1:]:
            if a.startswith("-"):
                break
            services.setdefault(a, "")
    plain = name.replace("_", "-") == "google-workspace"
    sv = "Google Workspace · MCP" if plain else f"{name} · MCP"
    if not services:
        return [_card("Google Workspace", "MCP" if plain else sv, state, _desc(cfg, name, lang, _("Google Workspace service via MCP.")) + note, max(calls.values(), default=0))]
    cards = []
    for svc, level in services.items():
        ds = _desc(cfg, svc, lang, _("Google Workspace service via MCP."))
        if level.startswith("read") or "--read-only" in args:
            ds += " " + _("Read-only.")
        like = SVC_TOOLS.get(svc) or re.escape(svc)
        cards.append(_card(SVC_TITLE.get(svc, svc), sv, state, ds + note, _last(calls, lambda t: re.search(like, t))))  # noqa: B023
    return cards


# ── plugins ───────────────────────────────────────────────────────────

_MANIFESTS = ("plugin.yaml", "plugin.yml", "plugin.json")
# hermes_cli/plugin_identity.py: folders of other agents and copies an installation has not finished
_FOREIGN = frozenset((".claude-plugin", ".codex-plugin", ".cursor-plugin", ".devin-plugin", ".kimi-plugin"))


EXCLUSIVE = ("register_memory_provider", "MemoryProvider", "register_cron_scheduler", "CronScheduler", "register_secret_store",
             "SecretStoreProvider", "register_computer_use_provider", "ComputerUseProvider")


def _plugin(folder: Path, prefix: str, manifest: Path) -> dict:
    text, name, broken = read_text_safe(manifest).lstrip("\ufeff"), folder.name, ""
    if manifest.suffix == ".json":
        try:
            said = _dict(json.loads(text))
        except ValueError:
            said = {}
        ds, kind, tools = str(said.get("description") or ""), str(said.get("kind") or ""), _names(said.get("provides_tools"))
        if isinstance(said.get("name"), str) and said["name"]:
            name = said["name"]
        else:
            broken = manifest.name
    else:
        said = {k: v.split(" #")[0].strip().strip("\"'") for k, v in re.findall(r"(?m)^(name|kind):[ \t]*(\S.*)$", text)}
        name, kind = said.get("name") or name, said.get("kind", "")
        ds, tools = skill_files.about(text), skill_files.yaml_list(text, "provides_tools")
    if not kind:                                # hermes_cli/plugins_manifest.py `_detect_kind_from_source`
        code = read_text_safe(folder / "__init__.py")
        if any(word in code for word in EXCLUSIVE):
            kind = "exclusive"
        elif "register_provider" in code and "ProviderProfile" in code:
            kind = "model-provider"
    return {"key": f"{prefix}/{folder.name}" if prefix else name, "name": name, "folder": folder, "kind": kind,
            "ds": _first_sentence(ds), "tools": tools, "broken": broken}


def _installed(root: Path | None = None, prefix: str = "") -> list[dict]:
    """hermes_cli/plugins_discovery.py `scan_directory`: plugins/<dir> under the name of its manifest, or
    plugins/<category>/<dir> under its path. A folder with no manifest inside is nothing."""
    out = []
    try:
        folders = sorted(d for d in (root or home() / "plugins").iterdir() if d.is_dir())
    except OSError:
        return []
    for d in folders:
        if (d.name.startswith("__") and d.name.endswith("__")) or d.name in _FOREIGN or d.name.startswith((".install-", ".update-")):
            continue
        manifest = next((d / n for n in _MANIFESTS if (d / n).is_file()), None)
        if manifest:
            out.append(_plugin(d, prefix, manifest))
        elif not prefix:
            out += _installed(d, d.name)
    return out


def _identities(plugins: list[dict]) -> list[set]:
    """What each plugin may be called in plugins.enabled: its key, the name in its manifest unless that is the key of
    another one, and the names it had inside the core."""
    keys = {p["key"] for p in plugins}
    old = {**LEFT_PLUGINS, **{f"platforms/{c}": p for c, (_n, p) in LEFT_CHANNELS.items()}, **{f"{p}-platform": p for _n, p in LEFT_CHANNELS.values()}}
    return [{p["key"]} | ({p["name"]} - (keys - {p["key"]})) | {was for was, now in old.items() if now == p["key"]} for p in plugins]


def _lists(y: dict) -> tuple[set, set]:
    """plugins.enabled and plugins.disabled; only a real list counts."""
    lists = _section(y, "plugins")
    return tuple({e for e in lists[k] if isinstance(e, str) and e.strip()} if isinstance(lists.get(k), list) else set() for k in ("enabled", "disabled"))


def _plugin_state(p: dict, names: set, y: dict) -> tuple[str, str]:
    """hermes_cli/plugins_discovery.py `gate_manifest`: off until listed, and plugins.disabled is stronger."""
    enabled, disabled = _lists(y)
    if p["broken"]:
        return "lack", _("a readable {f}").format(f=p["broken"])
    if names & disabled:
        return "off", "plugins.disabled"
    if p["kind"] == "exclusive":                # a memory and the like: one of a kind, chosen as <section>.provider
        chosen = any(_dict(section).get("provider") == p["folder"].name for section in y.values())
        return ON if chosen else ("off", _("not chosen as `provider`"))
    if p["kind"] == "model-provider" or names & enabled:
        return ON
    return "off", _("not listed in {k}").format(k="plugins.enabled")


def _bundled_names(key: str) -> set[str]:
    """The path and the name in its manifest: web/brave_free is web-brave-free, image_gen/fal is fal."""
    category, _sep, name = key.rpartition("/")
    name = "meta-ai-image-gen" if name == "meta-ai" else name.replace("_", "-")
    return {key, f"{category}-{name}" if category in ("web", "browser") else name}


def _bundled_channel(entry: str) -> str:
    name = entry[10:] if entry.startswith("platforms/") else entry[:-9] if entry.endswith("-platform") else ""
    return name if name in CHANNELS else ""


def build_plugins(cfg: Config, y: dict, lang: str) -> list[dict]:
    cards, tools = [], used(cfg)["tools"]
    plugins = _installed()
    identities = _identities(plugins)
    for p, names in zip(plugins, identities):
        state, last = _plugin_state(p, names, y), _last(tools, lambda t: t in p["tools"])  # noqa: B023
        if p["folder"].name == _memory_provider(y) and state == ON:
            state, last = _provider_state(y), _memory_used(p["folder"].name, tools)
        cards.append(_card(p["key"], _("memory plugin") if p["kind"] == "exclusive" else _("plugin"), state,
                           _desc(cfg, f"plugin:{p['key']}", lang, p["ds"] or _("Custom plugin in plugins/.")), last))
    enabled, disabled = _lists(y)
    left, bundled = (enabled | disabled) - set().union(*identities), {}
    for key in sorted(BUNDLED - {p["key"] for p in plugins}):
        said = _bundled_names(key) & left
        if said:
            bundled[key] = said
            cards.append(_card(key, _("plugin"), ("off", "plugins.disabled") if said & disabled else ON, _desc(cfg, f"plugin:{key}", lang, _("Comes with Hermes."))))
    for entry in sorted(left - disabled - set().union(*bundled.values())):
        if not _bundled_channel(entry):         # those are among the channels
            cards.append(_card(entry, _("plugin"), ("none", "plugins/"), _("The settings switch it on, but there is no such plugin here. One installed with pip is not seen by this page.")))
    return cards


# ── channels ──────────────────────────────────────────────────────────

def _channel_name(key: str) -> str:
    return (CHANNELS.get(key) or LEFT_CHANNELS.get(key) or (key,))[0]


def _channel_state(name: str, block: dict, place: str, y: dict, plugins: list[tuple[dict, set]]) -> tuple[str, str]:
    said = _flag(block["enabled"], False) if "enabled" in block else None
    if name in CHANNELS:
        if {f"platforms/{name}", f"{name}-platform"} & _lists(y)[1]:
            return "off", "plugins.disabled"
    else:                                       # the adapter is a plugin: without it the core drops the block
        wanted = LEFT_CHANNELS[name][1] if name in LEFT_CHANNELS else name
        state = next((_plugin_state(p, names, y) for p, names in plugins if {wanted, f"{wanted}-platform", f"platforms/{wanted}"} & names), None)
        if state is None:
            return "none", _("the plugin {name}").format(name=wanted)
        if state != ON:
            return state
    return ON if said else ("off", place) if said is False else ("unknown", "")


def _channels(y: dict) -> dict:
    """{channel: {"state", "token"}} for every one the settings name. gateway/config_loader.py, the later is stronger:
    gateway.platforms.<name>, platforms.<name>, gateway.<name>, and of <name> at the top only `enabled`."""
    plugins = _installed()
    plugins = list(zip(plugins, _identities(plugins)))
    own = {p["key"].rpartition("/")[2] for p, _names_ in plugins if p["kind"] == "platform"}
    known = {*CHANNELS, *LEFT_CHANNELS, *own}
    blocks: dict = {}
    places: dict = {}
    gateway = _section(y, "gateway")
    for path, section in (("gateway.platforms.", _section(gateway, "platforms")), ("platforms.", _section(y, "platforms")), ("gateway.", gateway), ("", y)):
        for key, block in section.items():
            name = re.sub("-platform$", "", str(key).strip().lower())
            if isinstance(block, dict) and name != "local" and (path.endswith("platforms.") or name in known):
                blocks[name] = {**blocks.get(name, {}), **block}
                if "enabled" in block:
                    places[name] = f"{path}{key}.enabled"
    return {name: {"state": _channel_state(name, block, places.get(name, ""), y, plugins), "token": bool(block.get("token") or block.get("api_key"))} for name, block in blocks.items()}


def build_channels(cfg: Config, y: dict, lang: str) -> list[dict]:
    named, sources = _channels(y), used(cfg)["sources"]
    disabled = _lists(y)[1]
    parked = {name for name in CHANNELS if {f"platforms/{name}", f"{name}-platform"} & disabled}
    for name in sorted({*sources, *parked}):    # a key alone switches a channel on: the messages show it
        if name not in named and (name in CHANNELS or name in LEFT_CHANNELS):
            named[name] = {"state": ("off", "plugins.disabled") if name in parked else ("unknown", ""), "token": False}
    cards = []
    for name, c in named.items():
        key = "" if c["token"] else CHANNELS.get(name, ("", ""))[1]
        if name in ("webhook", "whatsapp") and c["state"] == ON:
            key = ""                            # the variable is the switch, not a key
        ds = _("The adapter comes with Hermes.") if name in CHANNELS else _("The adapter is a plugin.")
        cards.append(_card(_channel_name(name), _("channel"), c["state"], _desc(cfg, f"channel:{name}", lang, ds), sources.get(name, 0),
                           key or (_("the settings of the channel") if c["state"][0] == "unknown" else "")))
    rest = [CHANNELS[n][0] for n in CHANNELS if n not in named]
    if rest:
        cards.append(_card(pl(len(rest), _("{n} more channel|{n} more channels")), _("come with Hermes"), ("unknown", _("the key of the channel")),
                           _("The settings do not name them: {names}. Each one switches itself on as soon as Hermes gets its key.").format(names=", ".join(rest))))
    return cards


# ── engine ────────────────────────────────────────────────────────────

def _word(value) -> str:
    """A setting that holds a name. Anything else, such as an address somebody pasted there, may have a key in it."""
    value = str(value or "").strip()
    return value if re.fullmatch(r"[\w.:+@ -]{0,60}", value) else "…"


def _short_model(m) -> str:
    return "…" if "://" in str(m) else _word(str(m or "").split("/")[-1])


def _model_used(cfg: Config, provider: str, model: str) -> float:
    ident = recorded_id(provider) if provider and provider != "auto" else ""
    return max((at for (p, m), at in used(cfg)["models"].items() if m == model.lower() and (not ident or p in (ident, provider))), default=0)


def _memory_provider(y: dict) -> str:
    name = str(_section(y, "memory").get("provider") or "").strip()
    return "" if name.lower() in gen_memory.BUILT_IN else name


def _provider_state(y: dict) -> tuple[str, str]:
    """plugins/memory/__init__.py: every memory but the notes is a plugin; plugins.disabled parks it, and without the
    tools `memory` its own tools are held back (agent/memory_manager_tools.py)."""
    name = _memory_provider(y)
    folder = home() / "plugins" / name
    if not (folder / "__init__.py").is_file() or not re.search("register_memory_provider|MemoryProvider", "".join(read_text_safe(f) for f in sorted(folder.glob("*.py")))):
        return "none", f"plugins/{name}"
    plugins = _installed()
    if any(names & _lists(y)[1] for p, names in zip(plugins, _identities(plugins)) if p["folder"] == folder) or name in _lists(y)[1]:
        return "off", "plugins.disabled"
    held = _held(y, "memory")[0]
    return ("off", held) if held else ON


def _memory_used(name: str, tools: dict) -> float:
    if name == "holographic":
        return _last(tools, lambda t: t in ("fact_store", "fact_feedback"))
    return _last(tools, lambda t: t.startswith(gen_memory_work.TOOL_PREFIX.get(name, (re.sub(r"\W", "_", name) + "_",))))


def build_engine(cfg: Config, y: dict, lang: str) -> list[dict]:
    cards, tools = [], used(cfg)["tools"]

    def add(ident: str, *args, **more) -> None:
        cards.append({"id": ident, **_card(*args, **more)})

    def named(provider: str, what: str) -> str:
        return f"{'' if provider == 'auto' and what else PROV_NAME.get(provider, provider)} {what}".strip()

    m = y.get("model")
    m = _dict(m) or {"default": m if isinstance(m, str) else ""}
    prov, mdl = _word(m.get("provider")), _short_model(m.get("default") or m.get("model") or m.get("name"))
    add("primary", named(prov, mdl) if mdl else _("Main model"), f"{prov} · {_('primary')}" if prov else _("primary"),
        ON if mdl else ("lack", _("the name of the model")),
        _desc(cfg, "engine:primary", lang, _("The model for dialogue, analysis, memory and analytical cron.")), _model_used(cfg, prov, mdl) if mdl else 0)
    chain = [e for key in ("fallback_providers", "fallback_model") for e in
             (y.get(key) if isinstance(y.get(key), list) else [y.get(key)]) if isinstance(e, dict)]
    for i, fb in enumerate(chain, 1):
        p, md = _word(fb.get("provider")), _short_model(fb.get("model") or fb.get("default"))
        add(f"reserve{i}", named(p, md) or _("reserve {n}").format(n=i), f"{p} · " + _("reserve {n}").format(n=i),
            ON if p and md else ("lack", _("a provider and a model")),
            _("Reserve #{i} in the switch-over chain when the previous model fails.").format(i=i), _model_used(cfg, p, md) if md else 0)

    v = _section(y, "auxiliary", "vision")
    vp = _word(v.get("provider") or "auto")
    native = vp == prov
    held, note = _held(y, "vision", "vision_tools")
    add("vision", _("Vision / OCR") if vp == "auto" else named(vp, _short_model(v.get("model"))),
        _("Vision / OCR") + (" · " + (_("native, in the subscription") if primary(cfg)["billing"] == "subscription" else _("the main model")) if native else " · auto" if vp == "auto" else ""),
        ("off", held) if held else ON,
        _desc(cfg, "engine:vision", lang, _("Recognition of photos, video and documents; the primary model analyses the result.")) + note, tools.get("vision_analyze", 0))

    stt = _section(y, "stt")
    sp = _word(stt.get("provider"))
    own = _section(stt, sp)
    add("stt", named(sp, _short_model(own.get("model") or own.get("model_id"))) if sp else _("Speech recognition"), "STT · " + (_("voice") if sp else "auto"),
        ON if _flag(stt.get("enabled"), True) else ("off", "stt.enabled"),
        _desc(cfg, "engine:stt", lang, _("Speech recognition of voice messages addressed to the agent.")
              + ("" if sp else " " + _("Nothing is chosen, so Hermes takes Nous when you are signed in there, else Whisper on this machine."))), key=STT_KEYS.get(sp, ""))

    tts = _section(y, "tts")
    tp = _word(tts.get("provider") or "edge")
    held, note = _held(y, "tts", "tts_tools")
    add("tts", named(tp, _word(_section(tts, tp).get("voice") or _section(tts, tp).get("voice_id"))), "TTS", ("off", held) if held else ON,
        _desc(cfg, "engine:tts", lang, _("Voice replies.")) + note, tools.get("text_to_speech", 0), key=TTS_KEYS.get(tp, ""))

    memory, ext = _section(y, "memory"), _memory_provider(y)
    nightly = " " + _("At night dreaming goes over them.") if gen_memory.has_dreaming() else ""
    notes = [f for f, flag in (("MEMORY.md", "memory_enabled"), ("USER.md", "user_profile_enabled")) if _flag(memory.get(flag), True)]
    held, note = _held(y, "memory")
    add("memory", _("Memory"), " · ".join(notes or ("MEMORY.md", "USER.md")), ON if notes else ("off", "memory.memory_enabled, memory.user_profile_enabled"),
        _desc(cfg, "engine:memory", lang, _("Short notes in MEMORY.md and USER.md; the agent has them in every conversation.") + ("" if ext else nightly))
        + (" " + _("It cannot write new ones: the tools `memory` are taken away.") if held else note), tools.get("memory", 0) if notes and not held else 0)
    if ext:
        add("provider", _("Memory") + f" · {gen_memory.provider_name(ext)}", "SQLite" if ext == "holographic" else _("memory plugin"), _provider_state(y),
            _desc(cfg, "engine:memory:" + ext, lang, _("Separate facts, recalled before an answer.") + nightly) + note, _memory_used(ext, tools))
    return cards


# ── search and the browser ────────────────────────────────────────────

def build_web(cfg: Config, y: dict, lang: str) -> list[dict]:
    """Both are there by default (hermes_cli/config_defaults.py): the search goes to free services, the browser is local."""
    cards, tools = [], used(cfg)["tools"]
    web, browser = _section(y, "web"), _section(y, "browser")
    shared = web.get("backend")
    search, pages = _word(web.get("search_backend") or shared), _word(web.get("extract_backend") or shared)
    free = _flag(web.get("keyless_fallback"), True)
    held, note = _held(y, "web", "web_tools", "search")
    state, key = ON, WEB_KEYS.get(search.replace("_", "-"), "" if free else FREE_WEB.get(search, ""))
    if held:
        state = "off", held
    elif not search and not free:               # tools/web_tools.py: then the first service with a key is taken
        state, key = ("unknown", ""), " / ".join([*FREE_WEB.values(), *WEB_KEYS.values()])
    cards.append(_card(_("Web search"), (search or "auto") + (" · " + _("pages: {name}").format(name=pages) if pages and pages != search else ""), state,
                       _desc(cfg, "web:search", lang, _("web_search / web_extract: internet search and page reading.")) + note,
                       max(tools.get("web_search", 0), tools.get("web_extract", 0)), key))

    held, note = _held(y, "browser")
    state = ("off", held) if held else ON
    last = _last(tools, lambda t: t.startswith("browser_"))
    own, cloud = bool(browser.get("cdp_url")), _word(browser.get("cloud_provider")).lower()
    if own:                                     # Hermes goes there before any cloud
        cards.append(_card(_("Your own Chrome"), "browser.cdp_url", state,
                           _desc(cfg, "web:cdp", lang, _("The agent works in a browser you gave it: it opens pages, clicks, types and takes screenshots.")) + note, last))
    if cloud and cloud not in ("local", "auto", "none"):
        title, key = _CLOUD_BROWSERS.get(cloud, (cloud, ""))
        cards.append(_card(title, _("cloud browser"), ("off", "browser.cdp_url") if own else state,
                           _("It is chosen in the settings, but the agent uses your own Chrome.") if own else
                           _desc(cfg, f"web:{cloud}", lang, _("Real Chromium in the cloud driven by the agent (navigate/click/type/screenshot → vision).")) + note, last, key))
    elif not own:
        cards.append(_card(_("Browser"), _word(browser.get("engine") or "auto"), state, _desc(cfg, "web:browser", lang, _("Browser tool of Hermes.")) + note, last))
    return cards


# ── skills ────────────────────────────────────────────────────────────

def _skill_used(name: str, usage: dict, since: float) -> float:
    rec = _dict(usage.get(name))
    last = max((t for t in (parse_ts(rec.get(k)) for k in ("last_used_at", "last_viewed_at")) if t), default=0)
    return last if last >= since else 0


def build_skills(cfg: Config, y: dict, lang: str) -> tuple[list[dict], list[dict]]:
    """(cards of the agent's own, one or two cards about those of Hermes). agent/skill_utils.py: on until skills.disabled names it."""
    conf = _section(y, "skills")
    disabled = set(_names(conf.get("disabled"))) - {skill_files.ESSENTIAL}
    held, note = _held(y, "skills", "skills_tools")
    try:
        usage = _dict(json.loads(read_text_safe(home() / "skills" / ".usage.json", "{}").lstrip("\ufeff")))
    except ValueError:
        usage = {}
    found, own = skill_files.found(), {s["rel"] for s in own_skills()}

    def state(s: dict) -> tuple[str, str]:
        return ("off", "skills.disabled") if {s["name"], s["path"].name} & disabled else ("off", held) if held else ON

    def where_off(s: dict) -> str:
        channels = [str(c) for c, names in _section(conf, "platform_disabled").items() if {s["name"], s["path"].name} & set(_names(names))]
        return _missing_in(channels)

    mine = [s for s in found if s["rel"] in own]
    # agent/skill_utils.py `get_skill_search_roots`: these folders come after skills/, and the first of a name counts
    for entry in filter(None, _names(conf.get("create_dir")) + _names(conf.get("external_dirs"))):
        names = {s["name"] for s in found + mine}
        mine += [s for s in skill_files.found(home() / os.path.expanduser(os.path.expandvars(entry))) if s["name"] not in names]
    cards = [_card(s["name"], _("custom skill"), state(s),
                   _desc(cfg, f"skill:{s['name']}", lang, _first_sentence(skill_files.about(s["head"])) or _("Custom skill of this agent.")) + where_off(s),
                   _skill_used(s["name"], usage, time.time() - 30 * DAY)) for s in mine]
    empty = [n for n in _allowlist() if (home() / "skills" / n).is_dir() and not any(s["rel"].partition("/")[0] == n for s in found)]
    cards += [_card(n, _("custom skill"), ("lack", "SKILL.md"), _("A folder without this file is not a skill for Hermes.")) for n in empty]
    stock = []
    for status in ("on", "off"):
        part = [s for s in found if s["rel"] not in own and state(s)[0] == status]
        if part:
            names = sorted({s["rel"].partition("/")[0] if status == "on" else s["name"] for s in part})
            stock.append(_card(pl(len(part), _("{n} skill of Hermes|{n} skills of Hermes")), _("came with the installation"), state(part[0]), " · ".join(names) + "." + note))
    return sorted(cards, key=lambda c: c["nm"]), stock


def words() -> dict:
    """{state: (class of the badge, its word, what the line under the text is about)}"""
    return {"ok": ("p-ok", _("WORKS"), _("last used")), "on": ("p-avail", _("ON"), _("needs")), "part": ("p-part", _("PARTLY"), ""),
            "off": ("p-off", _("OFF"), _("setting")), "lack": ("p-no", _("INCOMPLETE"), _("missing")),
            "none": ("p-no", _("NOT INSTALLED"), _("not found")), "unknown": ("p-part", _("CANNOT TELL"), _("depends on"))}


def card_html(c: dict) -> str:
    cls, word, about = words()[c["status"]]
    how = f'<div class="how"><b>{esc(about)}:</b> {esc(c["why"])}</div>' if c.get("why") else ""
    how += f'<div class="how"><b>{_("how")}:</b> {esc(c["how"])}</div>' if c.get("how") else ""
    tags = ('<div class="meta2">' + "".join(f'<span class="mtag">{esc(t)}</span>' for t in c["tags"]) + "</div>") if c.get("tags") else ""
    return (f'<div class="ccard" data-status="{c["status"]}"><div class="top"><div>'
            f'<div class="nm">{esc(c["nm"])}</div><div class="sv">{esc(c.get("sv", ""))}</div></div>'
            f'<span class="pill {cls}">{word}</span></div>'
            f'<div class="ds">{esc(c.get("ds", ""))}</div>{how}{tags}</div>')


def section_html(title: str, sub: str, cards: list[dict]) -> str:
    if not cards:
        return ""
    return (f'<div class="sec filterable"><div class="sec-h"><h2>{esc(title)}</h2><span class="ln"></span>'
            f'<span class="note">{esc(sub)}</span></div><div class="grid g3">{"".join(card_html(c) for c in cards)}</div></div>')


def kpi(n, label, state=""):
    count = f' data-count="{state}"' if state else ""
    return f'<div class="kpi"><div class="l">{esc(label)}</div><div class="v"{count}>{n}</div></div>'


def _extra(cfg: Config, section: str, lang: str) -> list[dict]:
    out = []
    for c in cfg.get("connectors.extra_cards", []) or []:
        if c.get("section") != section:
            continue
        d = dict(c)
        said = str(c.get("status") or "")
        d["status"] = OWNERS_WORD.get(said, said if said in STATES else "off")
        d["ds"] = cfg.text(c.get("ds", ""), lang)
        d["sv"] = cfg.text(c.get("sv", ""), lang)
        d["nm"] = cfg.text(c.get("nm", ""), lang)
        if c.get("how"):
            d["how"] = cfg.text(c.get("how"), lang)
        out.append(d)
    return out


def build_page(cfg: Config, lang: str, host: dict) -> str:
    y = load_yaml_config()
    readable, y = y is not None, y or {}

    def auto(cards: list[dict]) -> list[dict]:
        return cards if readable else [c for c in cards if c["status"] == "ok"]
    conn = auto(build_connectors(cfg, y, lang)) + _extra(cfg, "connectors", lang)
    plugins = auto(build_plugins(cfg, y, lang)) + _extra(cfg, "plugins", lang)
    channels = auto(build_channels(cfg, y, lang)) + _extra(cfg, "channels", lang)
    engine = auto(build_engine(cfg, y, lang)) + _extra(cfg, "engine", lang)
    web = auto(build_web(cfg, y, lang)) + _extra(cfg, "web", lang)
    skills, stock = map(auto, build_skills(cfg, y, lang))
    candidates = _extra(cfg, "candidates", lang)
    counted = {state: 0 for state in STATES}
    for c in conn + plugins + channels + engine + web + skills + stock + candidates:
        counted[c["status"]] += 1
    asof = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    name = cfg.get("agent.name", "Hermes")
    o = [render.head(cfg, f'{name} — {_("capability map")}', lang, base="connectors"),
         render.rail(cfg, lang, "", host["dot"], host["gwt"], host["sync"], host["sha"], host["commit"], current_page="connectors"),
         '<main class="work"><div class="pad">',
         render.view_head(cfg, "connectors.html · " + _("generated from the config"), _("Capability map"),
                          _("What the agent can do, by the rules of Hermes itself: what has worked in the last 30 days, what is only switched on, what is off, and what is missing. Read anew from config.yaml, the folders and the calls every time the page is built; files with keys are not opened."),
                          f'{_("snapshot")} <b>{asof}</b>'),
         '<div class="sec"><div class="kpis">',
         kpi(counted["ok"], _("worked in 30 days"), "ok"),
         kpi(counted["on"], _("switched on"), "on"),
         kpi(counted["off"], _("off by a setting"), "off"),
         kpi(counted["lack"] + counted["none"], _("incomplete or not installed"), "lack"),
         kpi(counted["unknown"], _("cannot be told from here"), "unknown"),
         kpi(sum(c["status"] != "lack" for c in skills), _("custom skills")),
         '</div></div>',
         "" if readable else f'<div class="sec"><div class="algo">{esc(_("config.yaml could not be read, so the map only shows what was used. `hermes config check` names the broken line; without PyYAML or ruamel.yaml set paths.venv_python in dashboard.json."))}</div></div>',
         f'<div class="controls"><input id="q" placeholder="{esc(_("Search by name / service / description…"))}">'
         f'<button class="fbtn on" data-f="all">{_("all")}</button>'
         + "".join(f'<button class="fbtn" data-f="{state}">{words()[state][1]}</button>' for state in STATES if counted[state]) + '</div>',
         section_html(_("Data connectors"), _("external services via MCP"), conn),
         section_html(_("Plugins and bridges"), _("installed in plugins/ or named in the settings"), plugins),
         section_html(_("Channels"), _("messengers and entry points"), channels),
         section_html(_("Engine · AI · memory"), _("models, voice and memory"), engine),
         section_html(_("Web access"), _("search / page reading / browser"), web),
         section_html(_("Custom skills"), _("skills of this agent"), skills),
         section_html(_("Skills of Hermes"), _("came with the installation"), stock),
         section_html(_("What is missing — candidates"), _("curated in dashboard.json"), candidates),
         f'<div class="empty" id="empty">{_("Nothing matches the current filter.")}</div>',
         f'<footer><span>{_("Private dashboard")} · {_("the map is generated from the real config")}</span>'
         f'<span>{esc(cfg.get("agent.config_repo_label", "")) or "hermes-agent-dashboard"}</span></footer>',
         '</div></main>', render.bottom_tabs(cfg, lang, "", current_page="connectors"),
         render.script(host.get("built") if cfg.data else None, 0, host), render.script_tag(render.CONNECTORS_JS), "</body></html>"]
    return "\n".join(o)


if __name__ == "__main__":
    cfg = current()
    lang = os.environ.get("HERMES_DASHBOARD_LANG", cfg.default_lang)
    set_lang(lang)
    host = {"dot": "var(--ok)", "gwt": "", "sync": sysinfo.last_sync(), "sha": "", "commit": ""}
    sys.stdout.write(build_page(cfg, lang, host))
