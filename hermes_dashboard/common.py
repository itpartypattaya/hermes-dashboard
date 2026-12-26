"""Shared layer for all generators: paths, session classification (SQL fragments
built from dashboard.json), formatting, HTML bricks, config.yaml access.

Session classification (fragments for `WHERE` on `sessions`):
  active()   — the model was actually called (api_call_count > 0). Telegram groups
               create a session per observed thread with zero model calls; counting
               those as "agent sessions" inflates activity by a quarter.
  paid()     — session on a usage-billed provider (dashboard.json providers.paid;
               a provider id may be narrowed by model_like/exclude_models when the
               same id carries a free tier). Model checks are POSITIVE ("model is
               gemini-*"): older cron fallbacks switched provider but kept the primary
               model name, and "gemini + gpt-x" must not count as paid.
  fallback() — paid AND source in providers.fallback_sources: a *forced* fallback.
               CLI runs on a paid key are deliberate, not an incident.

What dashboard.json leaves empty is taken from config.yaml and from what Hermes recorded:
primary() and reserves() are the one place that knows both. dashboard.json wins.
"""
from __future__ import annotations

import contextlib
import functools
import ipaddress
import math
import os
import re
import sqlite3
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .config import ADMIN_KEYS, Config, current
from .i18n import _, lang, number


def read_text_safe(path: Path, default: str = "") -> str:
    """Read a file the agent wrote, surviving whatever is actually in it.

    `read_text(encoding="utf-8")` raises UnicodeDecodeError on a single bad
    byte — and UnicodeDecodeError is a ValueError, so every `except OSError`
    around these reads let it through. A killed writer leaves a truncated
    multibyte sequence in exactly the files we read (memories, logs, config),
    and the result was a build that produced no pages at all.

    A replacement character in one label is a far better outcome than a
    dashboard frozen on yesterday, so decoding is lenient; a missing or
    unreadable file still returns `default`.
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return default


def atomic_write(target: Path, data, mode: int = 0o644) -> None:
    """Publish a file in one step, safely against a concurrent writer.

    Every writer here can run twice at once — cron and a manual rebuild, the
    build and the settings server. A temp name derived from the target (the old
    `<name>.tmp`) means both writers use the same path: one loses its rename,
    or a reader sees bytes from both. The temp name is therefore unique per
    call, and lands in the target's own directory so the rename stays on one
    filesystem (a cross-device rename is not atomic).

    `data` may be str or bytes. The rename retries briefly because Windows
    refuses to replace a file while a reader holds it; POSIX does not care.
    """
    binary = isinstance(data, (bytes, bytearray))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix="." + target.name + ".",
                                    suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        if binary:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        else:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(data)
        os.chmod(tmp, mode)
        for attempt in range(10):
            try:
                tmp.replace(target)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def home() -> Path:
    return current().home


def db_path() -> Path:
    return current().home / "state.db"


def jobs_path() -> Path:
    return current().home / "cron" / "jobs.json"


def cache_dir() -> Path:
    return current().cache


def tz() -> timezone:
    """The configured UTC offset, or UTC if it is unusable.

    validate() rejects a bad offset when the form saves it, but dashboard.json
    is a file the README tells people to edit by hand, so the read path has to
    survive what the write path never let through. datetime rejects |offset|
    >= 24h; anything non-numeric never reaches datetime at all.
    """
    raw = current().get("timezone.offset_hours", 0)
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        hours = 0
    if not -23 <= hours <= 23:           # NaN is not either
        hours = 0
    return timezone(timedelta(minutes=round(hours * 60)))


def stated_zone(data: dict) -> dict:
    """`timezone` of dashboard.json; people also write just the name."""
    zone = data.get("timezone")
    return zone if isinstance(zone, dict) else {"name": zone} if zone and isinstance(zone, str) else {}


def fill_zone(cfg: Config) -> Config:
    """The zone where dashboard.json gives no offset: the one it names, else that of Hermes, else that of the machine.
    An offset written by hand stays as it is, also where the clocks have changed since."""
    given = stated_zone(cfg.given)
    if "offset_hours" not in given:
        from .embedded import _zone         # it starts from this module
        cfg.raw["timezone"] = {**_zone(str(given.get("name") or yaml_get("timezone"))), **({"label": given["label"]} if given.get("label") else {})}
    return cfg


def lost_zone(cfg: Config) -> str:
    """The name of the zone that was asked for and not found: fill_zone() has taken that of the machine. "" = all is well."""
    given = stated_zone(cfg.given)
    asked = str(given.get("name") or yaml_get("timezone"))
    return asked if "offset_hours" not in given and asked != cfg.get("timezone.name") else ""


# The history usage_history.record() writes; connect_ro() opens it beside state.db as `kept`.
USAGE_FILE = "dashboard-usage.db"


def today() -> date:
    """The owner's calendar day, the one local_day() puts a row into."""
    return datetime.now(tz()).date()


def local_day(col: str = "started_at") -> str:
    """SQL for the calendar day of `col` in the *configured* timezone.

    SQLite's 'localtime' means the timezone of the machine, which on most VPS
    images is UTC while timezone.offset_hours is the owner's own zone. With the
    two disagreeing, everything before the offset hour landed in the previous
    day on the daily chart while the event feed — formatted through tz() —
    showed the right one: two answers to "which day" on the same page.
    """
    return "date(" + col + " + " + str(int(tz().utcoffset(None).total_seconds())) + ", 'unixepoch')"


def tz_label() -> str:
    return str(current().get("timezone.label", "UTC"))


# ── SQL classification ───────────────────────────────────────────────

def _q(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


# Public name for the same thing: every SQL literal built from config goes
# through it, so no caller has to remember to double an apostrophe.
sql_str = _q


def unlisted(cfg: Config | None = None) -> str:
    """Answers of neither the main model's provider nor a reserve."""
    return "coalesce((" + " OR ".join((primary_cond(cfg), paid(cfg), free_cond(cfg))) + "), 0) = 0"


def active() -> str:
    return "coalesce(api_call_count,0) > 0"


# ── which providers this installation has ────────────────────────────

def _stamp() -> tuple:
    """Changes with config.yaml and with every write to state.db (its change counter; in WAL mode the -wal file)."""
    out = []
    for name, start, size in (("config.yaml", 0, -1), ("state.db", 24, 4)):
        try:
            with (home() / name).open("rb") as fh:
                fh.seek(start)
                out.append(fh.read(size))
        except OSError:
            out.append(None)
    for p in (db_path(), db_path().with_name("state.db-wal")):
        try:
            st = p.stat()
            out.append((st.st_mtime_ns, st.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def recall(key: tuple, work, cfg: Config | None = None):
    """`work()`, kept under `key` while the agent's files stay as they are. Every card of every language asks who the
    main model is and what it used, and on a large state.db each answer is a scan of the whole usage."""
    cfg = cfg or current()
    now = (_stamp(), _bill_file(cfg))
    if cfg.memo.get("stamp") != now:
        cfg.memo = {"stamp": now}
    if key not in cfg.memo:
        answer = work()
        cfg.memo[key] = answer          # by name: the work itself may have started the memory anew
    return cfg.memo[key]


def until_changed(fn):
    @functools.wraps(fn)
    def ask(cfg: Config | None = None):
        cfg = cfg or current()
        return recall((fn.__name__, lang()), lambda: fn(cfg), cfg)
    return ask


# Names config.yaml accepts and state.db never holds: Hermes records its own id (hermes_cli/auth.py, v1.1.1).
_ALIASES = {"google": "gemini", "google-gemini": "gemini", "google-ai-studio": "gemini", "claude": "anthropic",
            "claude-code": "anthropic", "chatgpt": "openai-codex", "chatgpt-codex": "openai-codex", "x-ai": "xai",
            "x.ai": "xai", "grok": "xai", "glm": "zai", "z-ai": "zai", "z.ai": "zai", "zhipu": "zai", "kimi": "kimi-coding",
            "moonshot": "kimi-coding", "kimi-for-coding": "kimi-coding", "kimi-cn": "kimi-coding-cn", "moonshot-cn": "kimi-coding-cn",
            "step": "stepfun", "stepfun-coding-plan": "stepfun", "mini-max": "minimax", "minimax-china": "minimax-cn",
            "minimax_cn": "minimax-cn", "minimax-portal": "minimax-oauth", "minimax-global": "minimax-oauth",
            "minimax_oauth": "minimax-oauth", "dashscope": "alibaba", "aliyun": "alibaba", "alibaba-cloud": "alibaba",
            "qwen-dashscope": "alibaba", "dashscope-cn": "alibaba-cn", "alibaba-cloud-cn": "alibaba-cn",
            "alibaba_coding": "alibaba-coding-plan", "alibaba-coding": "alibaba-coding-plan",
            "alibaba_coding_plan": "alibaba-coding-plan", "dashscope-coding": "alibaba-coding-plan",
            "alibaba-coding-cn": "alibaba-coding-plan-cn", "dashscope-coding-cn": "alibaba-coding-plan-cn",
            "dashscope-token-plan": "alibaba-token-plan", "dashscope-token-plan-cn": "alibaba-token-plan-cn",
            "qwen": "qwen-oauth", "qwen-portal": "qwen-oauth", "qwen-cli": "qwen-oauth", "mimo": "xiaomi", "xiaomi-mimo": "xiaomi",
            "tencent": "tencent-tokenhub", "tokenhub": "tencent-tokenhub", "tencent-cloud": "tencent-tokenhub",
            "tencentmaas": "tencent-tokenhub", "tokenplan": "tencent-tokenplan", "tencent-lkeap": "tencent-tokenplan",
            "deep-seek": "deepseek", "deepseek-chat": "deepseek",
            "hf": "huggingface", "aws": "bedrock", "aws-bedrock": "bedrock",
            "amazon-bedrock": "bedrock", "opencode": "opencode-zen", "zen": "opencode-zen", "lm-studio": "lmstudio",
            "lm_studio": "lmstudio", "local": "custom", "ollama": "custom", "vllm": "custom", "llamacpp": "custom",
            "llama.cpp": "custom", "llama-cpp": "custom", "openai": "custom"}
_PROVIDER_NAMES = {"openai-codex": "Codex", "openai-api": "OpenAI", "openai": "OpenAI", "anthropic": "Anthropic",
                   "openrouter": "OpenRouter", "gemini": "Gemini", "xai": "xAI", "xai-oauth": "xAI", "zai": "Z.AI",
                   "deepseek": "DeepSeek", "kimi-coding": "Kimi", "kimi-coding-cn": "Kimi (China)", "minimax": "MiniMax",
                   "minimax-cn": "MiniMax (China)", "minimax-oauth": "MiniMax", "alibaba": "Qwen Cloud", "alibaba-cn": "Qwen Cloud (China)",
                   "alibaba-coding-plan": "Qwen Coding Plan", "alibaba-coding-plan-cn": "Qwen Coding Plan (China)",
                   "alibaba-token-plan": "Qwen Token Plan", "alibaba-token-plan-cn": "Qwen Token Plan (China)", "qwen-oauth": "Qwen",
                   "stepfun": "StepFun", "xiaomi": "Xiaomi MiMo", "tencent-tokenhub": "Tencent TokenHub",
                   "tencent-tokenplan": "Tencent TokenPlan", "nous": "Nous Portal",
                   "bedrock": "AWS Bedrock", "vertex": "Google Vertex AI", "lmstudio": "LM Studio", "ollama": "Ollama",
                   "ollama-cloud": "Ollama Cloud", "vllm": "vLLM", "huggingface": "Hugging Face"}
# Started by a person at the machine, by a program or by another session: a model other than the main one
# was chosen there, nobody was switched to it. Everything else is a messenger or a scheduled job.
OWN_SOURCES = ("cli", "oneshot", "tui", "desktop", "gui", "acp", "local", "api", "api_server", "webhook", "tool", "subagent",
               "batch", "curator", "kanban")


# Addresses that serve a prepaid plan and nothing else: the same provider bills by tokens at another one. The core
# sees no difference in money (hermes_cli/auth_zai_kimi.py, plugins/model-providers); LIKE patterns of SQL.
PLAN_URLS = ("https://api.z.ai/api/coding/%", "https://open.bigmodel.cn/api/coding/%", "https://api.kimi.com/coding%",
             "https://api.stepfun.%/step_plan/%", "https://coding%.dashscope.aliyuncs.com/%", "https://token-plan%.aliyuncs.com/%",
             "https://api.lkeap.cloud.tencent.com/plan/%", "https://%.volces.com/api/plan%")


def amount(raw) -> float:
    """A price or a budget written by hand; what is not a positive number is none (the build log names it, Config.validate)."""
    try:
        n = float(raw or 0)
    except (TypeError, ValueError):
        return 0
    return n if 0 < n < math.inf else 0


def _host(url) -> str:
    """Lower case, without the port; "" for an address with a typo."""
    try:
        return urlsplit(str(url or "")).hostname or ""
    except ValueError:
        return ""


def _at_host(col: str, host: str) -> str:
    """SQL twin of _host(col) == host."""
    host = host.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "(" + " OR ".join(f"{col} LIKE {_q('%://' + host + end)} ESCAPE '\\'" for end in ("", "/%", ":%")) + ")"


def on_plan(url) -> bool:
    return any(re.fullmatch(re.escape(p).replace("%", ".*"), str(url or ""), re.I) for p in PLAN_URLS)


def prices(cfg: Config | None = None) -> list[dict]:
    """providers.prices in dollars: {"id", "plan": a subscription, "usd_month", "in_per_m", "out_per_m"}.

    An amount in yuan needs providers.cny_per_usd; without it "usd_month" is None and the tariff is 0, i.e. not known.
    """
    cfg = cfg or current()
    out = []
    # the tariff may stand in `paid`, next to the label and the rank
    tariffs = {p.get("id") for p in cfg.get("providers.paid") if amount(p.get("in_per_m")) or amount(p.get("out_per_m"))}
    for p in cfg.get("providers.prices"):
        if not p.get("id") or p.get("free"):        # a free key is not a price, see _on_free_key()
            continue
        rate = {"USD": 1, "CNY": amount(cfg.get("providers.cny_per_usd"))}.get(p.get("currency") or "USD", 0)
        month, i, o = (amount(p.get(k)) for k in ("per_month", "in_per_m", "out_per_m"))
        out.append({"id": _priced_id(p), "plan": month > 0, "usd_month": month / rate if rate > 0 else None,
                    "in_per_m": i / rate if rate > 0 else 0, "out_per_m": o / rate if rate > 0 else 0, "both": month > 0 and bool(i or o or p["id"] in tariffs)})
    return out


def _priced_id(p: dict) -> str:
    """An endpoint of one's own is named by its host, and people paste the whole address."""
    name = str(p["id"]).strip()
    return _host(name if "://" in name else "//" + name) or name


def _free_keys(cfg: Config | None = None) -> list[tuple]:
    """[(provider or host, model or "")]: providers.prices with "free", the keys nobody is billed for. Hermes prices a
    call by its model and cannot tell."""
    return [(_priced_id(p), str(p.get("model") or "")) for p in (cfg or current()).get("providers.prices") if p.get("id") and p.get("free")]


def on_free_key(pid: str, model: str, url: str = "", cfg: Config | None = None) -> bool:
    names = (pid, _host(url)) if pid == "custom" else (pid,)
    return any(i in names and (not m or _model_key(model) in _model_keys([m])) for i, m in _free_keys(cfg))


def _free_key_cond(cfg: Config | None = None, t: str = "", url: str = "base_url") -> str:
    """SQL twin of on_free_key(), "" when no key is free. `t`: prefix of the columns, `url`: the one with the address."""
    conds = []
    for pid, model in _free_keys(cfg):
        who = f"coalesce({t}billing_provider,'') = {_q(pid)}"
        if url:
            who = f"({who} OR coalesce({t}billing_provider,'') = 'custom' AND {_at_host(f'coalesce({url},{chr(39) * 2})', pid)})"
        conds.append(f"({who} AND {_models_cond([model], t + 'model')})" if model else who)
    return "(" + " OR ".join(conds) + ")" if conds else ""


def _billed(cond: str, cfg: Config | None = None) -> str:
    """`cond` without the calls on a free key: they are nobody's money, and no tariff is about them."""
    free = _free_key_cond(cfg)
    return f"({cond} AND NOT {free})" if free else cond


def price_of(pid: str, url: str = "", cfg: Config | None = None, model: str = "") -> dict | None:
    """What the owner has said about the price of this provider; an endpoint of his own is named by its host.
    `model`: whose price it is, for a tariff does not concern the model on a free key."""
    if model and on_free_key(pid, model, url, cfg):
        return None
    names = (pid, _host(url)) if pid == "custom" else (pid,)
    return next((p for p in prices(cfg) if p["id"] in names), None)


def _plan_cond(t: str, has_url: bool) -> str:
    """SQL: this call was covered by a subscription the core does not know about."""
    conds = [f"{t}.billing_base_url LIKE {_q(p)}" for p in PLAN_URLS] if has_url else []
    for p in prices():
        # with a tariff next to the monthly price the address tells which of the two a call belongs to
        if p["plan"] and not p["both"]:
            conds.append(f"{t}.billing_provider = {_q(p['id'])}")
            if has_url:
                conds.append(f"{t}.billing_provider = 'custom' AND {_at_host(t + '.billing_base_url', p['id'])}")
    return "".join(f" OR {c}" for c in conds)


def own_server(url) -> int:
    """1 for a model served from this machine or its own network, where nobody bills per token."""
    host = _host(url)
    if not host or not str(url).lower().startswith(("http://", "https://")):
        return 0
    try:
        return int(not ipaddress.ip_address(host).is_global)
    except ValueError:
        return int("." not in host or host.endswith((".local", ".localhost", ".lan", ".internal")))


def _endpoint(name: str) -> str:
    """base_url of a provider the owner described himself in config.yaml, "" when it is not one of those."""
    name = name.partition(":")[2] if name.lower().startswith("custom:") else name
    return yaml_get(f"providers.{name}.base_url") or next(
        (m.get("base_url", "") for m in yaml_maps("custom_providers") if m.get("name", "").lower() == name.lower()), "")


def recorded_id(name: str) -> str:
    """sessions.billing_provider for a provider named in config.yaml: all own endpoints are "custom" there."""
    low = name.strip().lower()
    if low.startswith("custom:"):
        return "custom"
    if _endpoint(name) and not scalar("SELECT 1 FROM sessions WHERE billing_provider = ? LIMIT 1", (low,)):
        return "custom"
    return _ALIASES.get(low, low)


def provider_name(name: str, url: str = "") -> str:
    """A provider by its name in config.yaml or its id in state.db, as people call it. `url`: the address that
    answered, for Hermes writes every endpoint the owner described himself as "custom"."""
    low = name.strip().lower()
    if low == "custom":
        return _("Own server") if own_server(url) else _host(url) or _("Own address")
    return _PROVIDER_NAMES.get(low) or _PROVIDER_NAMES.get(_ALIASES.get(low, "")) or name.partition(":")[2] or name


def _model_key(model) -> str:
    """config.yaml says claude-opus-4.6, the call and the record say claude-opus-4-6."""
    return str(model or "").lower().replace(".", "-")


def _model_keys(models) -> list:
    """Each model as written and without the vendor Hermes cuts off for a direct API."""
    return sorted({k for m in models for k in (_model_key(m), _model_key(m).rpartition("/")[2])})


def _models_cond(models, col: str = "model") -> str:
    return f"replace(lower(coalesce({col},'')),'.','-') IN (" + ",".join(_q(k) for k in _model_keys(models)) + ")"


def _config_provider() -> str:
    name = yaml_get("model.provider") or yaml_get("model.default.provider")
    return "" if name.lower() == "auto" else name


@until_changed
def primary_id(cfg: Config | None = None) -> str:
    """billing_provider of the main model, "" when neither settings file nor the records name it."""
    stated = str((cfg or current()).get("providers.primary.id") or "")
    if stated:
        return stated
    if _config_provider():
        return recorded_id(_config_provider())
    # "auto": Hermes chose by the keys it found; the records say who really answers with this model
    model = primary_model()
    return str(scalar(f"SELECT billing_provider FROM {usage_from(helpers=False)} WHERE {_models_cond([model])} AND {active()} "
                      "ORDER BY last_seen DESC LIMIT 1", default="") if model else "")


@until_changed
def primary(cfg: Config | None = None) -> dict:
    """providers.primary with what dashboard.json does not say filled in.

    billing: subscription | usage | free | local (a server of one's own) | "" = nothing says how it is paid.
    """
    cfg = cfg or current()
    stated = cfg.get("providers.primary", {})
    pid = primary_id(cfg)
    name = "" if stated.get("id") else _config_provider()
    url = yaml_get("model.base_url") or _endpoint(_config_provider())
    billing = str(stated.get("billing") or _recorded_billing(cfg, pid, url))
    price, own = price_of(pid, url, cfg) or {}, {k: amount(stated.get(k)) for k in (
        "subscription_usd_month", "weekly_input_budget", "ref_in_per_m", "ref_out_per_m")}
    # budgets.env (the build loads it) fills a zero, so that an alert cron and the page share one number; it is about Codex
    env = {k: amount(os.environ.get(name)) if pid == "openai-codex" else 0 for k, name in (
        ("subscription_usd_month", "CODEX_SUB_USD_MO"), ("weekly_input_budget", "CODEX_WEEKLY_INPUT_BUDGET"))}
    own["weekly_input_budget"] = own["weekly_input_budget"] or env["weekly_input_budget"]
    if billing == "subscription":
        own["subscription_usd_month"] = own["subscription_usd_month"] or price.get("usd_month") or env["subscription_usd_month"]
    elif not (own["ref_in_per_m"] or own["ref_out_per_m"]):
        own.update(ref_in_per_m=price.get("in_per_m", 0), ref_out_per_m=price.get("out_per_m", 0))
    bill = str(stated.get("cost_cache") or _found_bill(cfg, pid))
    if bill and any(e["id"] == pid for e in reserves(cfg)[0]):
        bill = ""       # see reserves()
    return {**stated, **own, "id": pid, "label": str(stated.get("label") or provider_name(name or pid, url) or _("Main model")),
            "billing": billing, "billing_stated": bool(stated.get("billing")), "url": url,
            "cost_cache": bill}


def _found_bill(cfg: Config, pid: str) -> str:
    """The real bill where nobody named a file with it. A list of reserves in dashboard.json names its own."""
    return _bill_file(cfg) if pid == "anthropic" and not reserves_stated(cfg) else ""


def _bill_file(cfg: Config) -> str:
    """Where the only collector of bills (Anthropic) writes, when it has something to collect from: a key, an uploaded
    export, or the file itself."""
    bill, elsewhere = cfg.cache / "anthropic_cost.json", os.environ.get("HERMES_DASHBOARD_ANTHROPIC_COST_CSV") or ""
    return str(bill) if (bill.is_file() or any(cfg.cache.glob("*cost*.csv")) or any(map(os.environ.get, ADMIN_KEYS))
                         or os.path.isfile(elsewhere)) else ""


def bills(cfg: Config | None = None) -> list[str]:
    """The files with real bills the pages read."""
    cfg = cfg or current()
    return list(dict.fromkeys(str(e["cost_cache"]) for e in [primary(cfg)] + reserves(cfg)[0] if e.get("cost_cache")))


def _recorded_billing(cfg: Config, pid: str, url: str) -> str:
    if pid == "openai-codex":
        return "subscription"       # the core books every call of this route so (agent/usage_pricing.py)
    if not pid:
        return ""
    if on_free_key(pid, primary_model(), url, cfg):
        return "free"
    price = price_of(pid, url, cfg)
    tariff = (amount(cfg.get("providers.primary.ref_in_per_m")) or amount(cfg.get("providers.primary.ref_out_per_m"))
              or price and (price["in_per_m"] or price["out_per_m"]))
    found = rows(f"SELECT count(*) n, sum(cost_usd > 0 AND NOT included) paid, sum(included) included, sum(own_server(base_url)) own, "
                 f"sum(cost_usd = 0 AND NOT included) zero FROM {usage_from()} WHERE {primary_cond(cfg)} AND {active()} "
                 "AND started_at >= strftime('%s','now','-30 days')")
    r = dict(found[0]) if found else {"n": 0}
    if not r["n"]:
        if on_plan(url) or price and price["plan"]:
            return "subscription"
        if tariff:
            return "usage"
        if own_server(url) or (pid == "lmstudio" and not url):
            return "local"
        return "free" if primary_model().endswith(":free") else ""
    if r["paid"] or tariff and r["included"] < r["n"]:
        return "usage"
    return next((kind for kind, key in (("subscription", "included"), ("local", "own"), ("free", "zero")) if r[key] == r["n"]), "")


def _seen_on_plan(pid: str) -> bool:
    """Hermes finds the address of a coding plan by itself and writes it only into its records."""
    return bool(scalar(f"SELECT count(*) = sum(included) FROM {usage_from()} WHERE billing_provider = ? AND {active()} "
                       "AND started_at >= strftime('%s','now','-30 days')", (pid,), 0))


def reserves_stated(cfg: Config | None = None) -> bool:
    cfg = cfg or current()
    return any(p.get("id") for key in ("paid", "free") for p in cfg.get(f"providers.{key}"))


def chain_steps(cfg: Config, text: str | None = None) -> list[dict]:
    """The reserves config.yaml names, one by one: {"id", "name", "host", "url", "model", "billing", "price"}. `text`: an older copy of it."""
    main, out = primary_id(cfg), []
    for m in yaml_maps("fallback_providers", text) + yaml_maps("fallback_model", text):
        name, model = m.get("provider", ""), m.get("model", "")
        if not name or not model:                       # the core drops such an entry too
            continue
        pid = recorded_id(name)
        url = m.get("base_url") or _endpoint(name)
        host = _host(url) if pid == "custom" else ""
        if (pid, host) == (main, _main_host(main)) and _model_key(model) in _model_keys([primary_model()]):
            continue
        price = price_of(pid, url, cfg)
        billing = ("subscription" if pid == "openai-codex" or on_plan(url) or price and price["plan"] and not price["both"]
                   or not url and _seen_on_plan(pid) else "free" if model.endswith(":free") or on_free_key(pid, model, url, cfg) else
                   "local" if own_server(url) else "usage")
        out.append({"id": pid, "name": name, "host": host, "url": url, "model": model, "billing": billing, "price": price})
    return out


@until_changed
def former_reserves(cfg: Config | None = None) -> list[dict]:
    """Models that were in the chain and are not now, in the shape of reserves() with "windows": [(since, until)], the time each
    was one. usage_history notes the chain at every build: Hermes itself keeps no such dates. A list in dashboard.json stands as it is."""
    cfg = cfg or current()
    if reserves_stated(cfg):
        return []
    now = {(s["id"], s["host"], s["model"]) for s in chain_steps(cfg)}
    out: dict = {}
    for r in kept_rows("kept_reserves", "SELECT * FROM kept.kept_reserves WHERE until IS NOT NULL ORDER BY until"):
        key = (r["provider"], r["host"], r["model"])
        if key in now:
            continue
        name = provider_name(r["name"], "https://" + r["host"] if r["host"] else "")
        label, price = name + " " + r["model"].rpartition("/")[2], price_of(r["provider"], "https://" + r["host"], cfg) or {}
        e = out.setdefault(key, {"id": r["provider"], "billing": r["billing"], "models": [r["model"]], "host": r["host"], "provider": name, "label": label,
                                 "steps": [{"rank": 99, "model": r["model"], "label": label}], "windows": [],
                                 **({k: price[k] for k in ("in_per_m", "out_per_m")} if price and r["billing"] == "usage" else {})})
        e["windows"].append((float(r["since"]), float(r["until"])))
    return list(out.values())


def chain_known_since(cfg: Config | None = None) -> float | None:
    """When the chain was noted for the first time; None where it is of no interest or there is no note yet."""
    found = [] if reserves_stated(cfg) else kept_rows("kept_meta", "SELECT value FROM kept.kept_meta WHERE key = 'chain since'")
    return float(found[0]["value"]) if found else None


@until_changed
def reserves(cfg: Config | None = None) -> tuple[list, list]:
    """(paid, free): the entries of dashboard.json, or else the fallback chain of config.yaml in the same shape.

    An entry made from config.yaml has "billing" (usage, subscription, free or local) and stands for every
    model of its provider; "steps" are the entries of config.yaml it is made of, {"rank", "model", "label"}, each a
    reserve of its own on the page; "models" narrows it where the provider serves the main model or another entry too,
    "host" where that other one is a different endpoint of one's own: the records call them all "custom".
    """
    cfg = cfg or current()
    if reserves_stated(cfg):
        return [{**p, "in_per_m": amount(p.get("in_per_m")), "out_per_m": amount(p.get("out_per_m"))}
                for p in cfg.get("providers.paid") if p.get("id")], [f for f in cfg.get("providers.free") if f.get("id")]
    main, entries, steps = primary_id(cfg), {}, 0
    main_host = _main_host(main)
    for step in chain_steps(cfg):
        pid, host, billing, model, price = (step[k] for k in ("id", "host", "billing", "model", "price"))
        e = entries.setdefault((pid, host, billing), {"id": pid, "billing": billing, "name": step["name"], "url": step["url"], "steps": [],
                                                 **({k: price[k] for k in ("in_per_m", "out_per_m")} if price and billing == "usage" else {})})
        if model not in [step["model"] for step in e["steps"]]:
            steps += 1
            e["steps"].append({"rank": steps, "model": model})
    routes = [(main, main_host)] + [key[:2] for key in entries]
    for (pid, host, _billing), e in entries.items():
        e["provider"] = provider_name(e.pop("name"), e.pop("url"))
        for step in e["steps"]:
            step["label"] = e["provider"] + " " + step["model"].rpartition("/")[2]
        models = [step["model"] for step in e["steps"]]
        e["label"], e["rank"] = e["provider"] + " " + ", ".join(m.rpartition("/")[2] for m in models), e["steps"][0]["rank"]
        if host and [r[0] for r in routes].count(pid) > 1:
            e["host"] = host
        # what is free is this model, not everything the provider serves
        if routes.count((pid, host)) > 1 or e["billing"] == "free":
            e["models"] = models
        # an invoice is about the whole account: next to an estimate of a part of it the same calls would count twice
        if e["billing"] == "usage" and pid != main:
            e["cost_cache"] = _found_bill(cfg, pid)
    return ([e for e in entries.values() if e["billing"] == "usage"], [e for e in entries.values() if e["billing"] != "usage"])


def _main_host(pid: str) -> str:
    """The main model's endpoint of one's own; "" for a provider that has an id, and where config.yaml has no address."""
    return _host(yaml_get("model.base_url") or _endpoint(_config_provider())) if pid == "custom" else ""


def primary_cond(cfg: Config | None = None) -> str:
    """WHERE fragment for the main model's provider, without the reserve models it serves as well."""
    cfg = cfg or current()
    pid = primary_id(cfg)
    if not pid:
        return "(0)"
    shared = [provider_cond(e) for part in (*reserves(cfg), former_reserves(cfg)) for e in part if e["id"] == pid and (e.get("models") or e.get("host"))]
    host = _main_host(pid)
    own = f"billing_provider={_q(pid)}" + (f" AND {_at_host('base_url', host)}" if host else "")
    if on_free_key(pid, primary_model(), yaml_get("model.base_url") or _endpoint(_config_provider()), cfg):
        own += f" AND {_free_key_cond(cfg)}"        # another model of this provider is paid for
    else:
        own = _billed(own, cfg)
    return "(" + " AND NOT ".join([own] + shared) + ")"


def provider_cond(p: dict) -> str:
    """WHERE fragment for one entry of reserves() or former_reserves()."""
    parts = [f"billing_provider={_q(p['id'])}"]
    if p.get("models"):
        parts.append(_models_cond(p["models"]))
    if p.get("host"):
        parts.append(_at_host("base_url", p["host"]))
    if p.get("model_like"):
        parts.append(f"coalesce(model,'') LIKE {_q(p['model_like'])}")
    for m in p.get("exclude_models") or []:
        parts.append(f"coalesce(model,'') <> {_q(m)}")
    if p.get("windows"):
        parts.append("(" + " OR ".join(f"started_at >= {a!r} AND started_at < {b!r}" for a, b in p["windows"]) + ")")
        # the reserve of today may stand for every model of its provider
        parts += [f"coalesce({provider_cond(e)}, 0) = 0" for part in reserves() for e in part if e["id"] == p["id"]]
    return "(" + " AND ".join(parts) + ")" if p.get("billing") == "free" else _billed("(" + " AND ".join(parts) + ")")


def paid(cfg: Config | None = None) -> str:
    cfg = cfg or current()
    conds = [provider_cond(p) for p in reserves(cfg)[0] + [e for e in former_reserves(cfg) if e["billing"] == "usage"] if p.get("id")]
    return "(" + " OR ".join(conds) + ")" if conds else "(0)"


def free_cond(cfg: Config | None = None) -> str:
    cfg = cfg or current()
    conds = []
    for f in reserves(cfg)[1] + [e for e in former_reserves(cfg) if e["billing"] != "usage"]:
        if not f.get("id"):
            continue
        c = provider_cond({**{k: f.get(k) for k in ("id", "models", "host", "windows")}, "billing": f.get("billing") or "free"})
        if f.get("model"):
            c = f"({c} AND coalesce(model,'')={_q(f['model'])})"
        conds.append(c)
    return "(" + " OR ".join(conds) + ")" if conds else "(0)"


def src_in(cfg: Config | None = None) -> str:
    """The sources where a paid answer means the main model was down: providers.fallback_sources, quoted once, here.
    Not listed = every messenger and scheduled job, whatever the installation has."""
    cfg = cfg or current()
    srcs = cfg.get("providers.fallback_sources") or []
    named = f"IN ({','.join(_q(s) for s in srcs)})" if srcs else f"NOT IN ({','.join(_q(s) for s in OWN_SOURCES)})"
    return f"(coalesce(source,'') {named}{_not_a_choice()})"


def _not_a_choice() -> str:
    """SQL: leaves out the jobs whose model the owner has chosen, one by one or for all of them in `cron.model_provider`.
    Hermes does not lend the reserve chain to a job with a model of its own (cron/scheduler.py, _job_fallback_chain)."""
    jobs = (read_json(jobs_path()) or {}).get("jobs") or []
    ids = [str(j.get("id")) for j in jobs if any(j.get(k) for k in ("provider", "model", "base_url"))]
    chosen = []
    for job in ids:
        start = f"cron_{job}_"
        chosen.append(f"substr(id, 1, {len(start)}) = {_q(start)}")
    if ids and scalar("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_admissions'"):
        # since Hermes 0.22.1 the session is local-<hash>, and only its admission names the job
        chosen.append("id IN (SELECT target_session_id FROM session_admissions WHERE principal_id = 'cron-owner' AND "
                      "substr(request_id, 6, instr(substr(request_id, 6), ':') - 1) IN (" + ",".join(map(_q, ids)) + "))")
    if yaml_get("cron.model_provider"):
        chosen.append(f"billing_provider = {_q(recorded_id(yaml_get('cron.model_provider')))}")
    return f" AND NOT (source = 'cron' AND ({' OR '.join(chosen)}))" if chosen else ""


def forced_fallback_of(cond: str, cfg: Config | None = None) -> str:
    """Forced-fallback rows *within* an already-narrowed condition.

    fallback() answers the same question for all paid providers at once; the
    per-provider card needs it for one. Sharing this keeps the activity rule
    and the quoting in one place — the hand-rolled version had neither.
    """
    return "(" + cond + " AND " + active() + " AND " + src_in(cfg) + ")"


def switched(cfg: Config | None = None) -> str:
    """Answers that say the main model was down. dashboard.json exempts its free keys; the chain of config.yaml
    is taken as a whole, for there any reserve answers only when the main model does not."""
    return paid(cfg) if reserves_stated(cfg) else f"({paid(cfg)} OR {free_cond(cfg)})"


def fallback(cfg: Config | None = None) -> str:
    """A *forced* fallback: paid, actually called, from an interactive source."""
    return forced_fallback_of(switched(cfg), cfg)


def deliberate_paid(cfg: Config | None = None) -> str:
    """Paid work that nobody was forced into — a run started outside the
    interactive sources. Complementary to fallback(), not its NOT()."""
    return "(" + paid(cfg) + " AND " + active() + " AND NOT " + src_in(cfg) + ")"


def _of_entry(entry: dict, model: str, url: str) -> bool:
    return ((not entry.get("models") or _model_key(model) in _model_keys(entry["models"]))
            and (not entry.get("host") or _host(url) == entry["host"]))


def is_free_row(prov: str, model: str = "", cfg: Config | None = None, url: str = "") -> bool:
    """Python twin of free_cond(): an entry without `model` covers every model.

    The cron billing tiers used a set of (id, model) pairs instead, so a free
    provider declared without a model matched only a job whose model was
    literally absent — and every real job landed in the paid tier.
    """
    for f in reserves(cfg)[1]:
        if prov != f.get("id") or not _of_entry(f, model, url):
            continue
        if f.get("model") and (model or "") != f.get("model"):
            continue
        return True
    return False


def primary_model() -> str:
    """Name of the model the agent thinks with, by one rule.

    The routing chain read `model.default` while the cost card read
    `model.default or $MODEL_MAIN`, so with only the env var set the two views
    named different models on the same page.
    """
    # the spellings the core reads (hermes_cli/runtime_provider.py, _get_model_config)
    return next(filter(None, map(yaml_get, ("model.default", "model.default.model", "model.model", "model"))),
                "") or os.environ.get("MODEL_MAIN", "")


def is_paid_row(prov: str, model: str, cfg: Config | None = None, url: str = "") -> bool:
    """Python twin of paid() for single rows (banner, chain state).

    Must reach the same verdict as the SQL, or the routing banner and the cost
    card contradict each other on the same page. Two traps live here:

    * SQLite `LIKE` is case-insensitive for ASCII, while `fnmatch.fnmatch`
      folds case only where the *filesystem* does — so this used to agree on
      Windows and disagree on Linux, which is where it actually runs.
      `fnmatchcase` on lowered strings makes the rule explicit instead of
      platform-dependent.
    * `<>` in SQL is case-sensitive, so exclude_models stays an exact match.
    """
    import fnmatch
    cfg = cfg or current()
    model = model or ""
    if on_free_key(prov, model, url, cfg):
        return False
    for p in reserves(cfg)[0]:
        if prov != p.get("id") or not _of_entry(p, model, url):
            continue
        ml = p.get("model_like")
        if ml and not fnmatch.fnmatchcase(model.lower(), str(ml).replace("%", "*").lower()):
            continue
        if model in (p.get("exclude_models") or []):   # SQL <> is case-sensitive
            continue
        return True
    return False


def _step_label(entry: dict, model: str) -> str:
    """The reserve that has this very model, where one provider serves several."""
    return next((step["label"] for step in entry.get("steps", []) if _model_key(model) in _model_keys([step["model"]])),
                str(entry.get("label") or ""))


def paid_label(prov: str, model: str = "", cfg: Config | None = None, url: str = "") -> str:
    """Label of the paid provider this row belongs to.

    Matches on model as well as id, like paid() and is_paid_row(): one id can
    carry both a paid slot and a free key, and matching on the id alone put the
    paid provider's label on a free session.
    """
    cfg = cfg or current()
    paid_entries, free_entries = reserves(cfg)
    for p in paid_entries:
        if prov == p.get("id") and _of_entry(p, model, url) and is_paid_row(prov, model, cfg, url):
            return _step_label(p, model) or prov
    for p in free_entries:
        if prov == p.get("id") and _of_entry(p, model, url) and (not p.get("model") or p.get("model") == model):
            return _step_label(p, model) or prov
    return next((p["label"] for p in former_reserves(cfg) if prov == p["id"] and _of_entry(p, model, url)), model or prov)


# ── DB helpers ────────────────────────────────────────────────────────

def connect_ro():
    p = db_path()
    if not p.is_file():
        return None
    try:
        db = sqlite3.connect(p.absolute().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error:               # no permission: for the page the same as no file
        return None
    db.row_factory = sqlite3.Row
    db.create_function("own_server", 1, own_server)
    kept = cache_dir() / USAGE_FILE
    if kept.is_file():
        try:
            db.execute("ATTACH ? AS kept", (kept.absolute().as_uri() + "?mode=ro",))
            db.execute("SELECT 1 FROM kept.sqlite_master").fetchone()
        except sqlite3.Error:           # damaged: the page shows what Hermes has, and record() says in the log what is wrong
            with contextlib.suppress(sqlite3.Error):
                db.execute("DETACH kept")
    return db


def kept_columns(db, table: str) -> set:
    """Columns of a table of the history, empty where there is none."""
    if "kept" not in {r[1] for r in db.execute("PRAGMA database_list")}:
        return set()
    return {r[1] for r in db.execute(f"PRAGMA kept.table_info({table})")}


def kept_rows(table: str, sql: str) -> list:
    """Rows of the history, none where it does not have this table."""
    db = connect_ro()
    if db is None:
        return []
    with contextlib.closing(db):
        try:
            return db.execute(sql).fetchall() if kept_columns(db, table) else []
        except sqlite3.Error:
            return []


# a conversation Hermes still has is read from state.db alone
_GONE = "NOT IN (SELECT id FROM main.sessions)"


def sessions_from() -> str:
    """FROM source: `sessions` with the conversations Hermes has deleted since. `base_url` is named as in usage_from()."""
    db = connect_ro()
    if db is None:
        return "sessions"
    try:
        live, kept = {r[1] for r in db.execute("PRAGMA main.table_info(sessions)")}, kept_columns(db, "kept_sessions")
    except sqlite3.Error:               # as in usage_from()
        return "sessions"
    finally:
        db.close()
    wanted = ("id", "source", "model", "message_count", "tool_call_count", "input_tokens", "output_tokens", "api_call_count",
              "billing_provider", "chat_id", "chat_type", "display_name")
    names = ", ".join([c for c in wanted if c in live] + ["CAST(started_at AS REAL) started_at"])      # see when() in usage_from()
    url = "coalesce(billing_base_url,'') base_url"
    out = f"SELECT {names}, {url if 'billing_base_url' in live else chr(39) * 2 + ' base_url'} FROM main.sessions"
    return f"({out}" + (f" UNION ALL SELECT {names}, {url} FROM kept.kept_sessions WHERE id {_GONE}" if kept else "") + ")"


def scalar(sql: str, args=(), default=None):
    db = connect_ro()
    if db is None:
        return default
    try:
        with db:
            row = db.execute(sql, args).fetchone()
        return row[0] if row and row[0] is not None else default
    except sqlite3.Error:
        return default
    finally:
        db.close()


def rows(sql: str, args=()) -> list:
    db = connect_ro()
    if db is None:
        return []
    try:
        with db:
            return db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    finally:
        db.close()


def usage_from(helpers: bool = True) -> str:
    """FROM source with one row per conversation × model × provider that served it.

    `sessions` names one provider per conversation: the one of its first call. A chat
    that starts on the subscription and falls over to a paid model half way therefore
    looks free from its first call to its last. Hermes books every call by the provider
    that answered it in `session_model_usage`, and its own analytics read that table;
    so do we. A conversation it has no rows for (an older state.db) is taken from
    `sessions`, so both kinds add up. A conversation Hermes has deleted is taken from the history of the dashboard.

    Columns keep the names of `sessions`, so paid(), fallback() and the rest apply as
    they are. Hermes adds every later call to the same row, so the row has two times:
    `started_at`, when the conversation first used this provider — tokens and money are
    counted there — and `last_seen`, which says whether it was used lately.
    `task` names a side call (titles, pictures, review), `helper` marks it, and `helpers=False` leaves them
    out: they cost money, but a picture sent to a paid provider by configuration is not
    a fallback. `cost_usd` is what the core priced the row at, NULL when it has no price; `included`
    marks a row covered by a subscription: by the core's word, by the address or by providers.prices; `base_url` is the address that answered.
    """
    db = connect_ro()
    if db is None:
        return "sessions"
    try:
        s_cols = {r[1] for r in db.execute("PRAGMA main.table_info(sessions)")}
        u_cols = {r[1] for r in db.execute("PRAGMA main.table_info(session_model_usage)")}
        k_cols, ku_cols = kept_columns(db, "kept_sessions"), kept_columns(db, "kept_usage")
    except sqlite3.Error:               # cut short or locked: the query itself will fail where it is caught
        return "sessions"
    finally:
        db.close()

    def columns(t: str, cols: set) -> str:
        counts = [f"coalesce({t}.{c},0) {c}" if c in cols else f"0 {c}" for c in
                  ("api_call_count", "input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens")]
        # NULL = the core has no price for this row, which is not the same as $0
        free = _free_key_cond(None, t + ".", t + ".billing_base_url" if "billing_base_url" in cols else "")
        prices = [f"WHEN {free} THEN 0"] if free else []
        prices += [f"WHEN coalesce({t}.actual_cost_usd,0) > 0 THEN {t}.actual_cost_usd"] if "actual_cost_usd" in cols else []
        if {"cost_status", "estimated_cost_usd"} <= cols:
            # "actual": the price a provider plugin reported itself, stored in the same column
            prices += [f"WHEN {t}.cost_status IN ('estimated','actual') THEN coalesce({t}.estimated_cost_usd,0)",
                       # no status: the price of a helper call (record_auxiliary_usage); "unknown": the status is that of
                       # the last call, the money is of all of them
                       f"WHEN {t}.estimated_cost_usd > 0 THEN {t}.estimated_cost_usd"]
        included = f"{t}.billing_provider = 'openai-codex'" + (f" OR {t}.cost_status = 'included'" if "cost_status" in cols else "")
        included += _plan_cond(t, "billing_base_url" in cols)
        return ", ".join(counts + [f"CASE {' '.join(prices)} END cost_usd" if prices else "NULL cost_usd",
                                   f"coalesce({included}, 0) included",
                                   f"coalesce({t}.billing_base_url,'') base_url" if "billing_base_url" in cols else "'' base_url",
                                   # endpoints of one's own share the id "custom": this column tells them apart
                                   f"CASE WHEN {t}.billing_provider = 'custom' THEN coalesce({t}.billing_base_url,'') ELSE '' END endpoint"
                                   if "billing_base_url" in cols else "'' endpoint"])

    def when(expr: str, name: str) -> str:
        # strftime('%s') is TEXT. A plain column converts it before comparing; an expression
        # does not, and to SQLite any number is less than any text: every row would drop out.
        return f"CAST({expr} AS REAL) {name}"

    def booked(sessions: str, usage: str, s_cols: set, u_cols: set, only: str) -> str:
        old = (f"SELECT s.id, s.source, {when('s.started_at', 'started_at')}, {when('s.started_at', 'last_seen')}, "
               f"s.billing_provider, s.model, 0 helper, '' task, "
               f"{columns('s', s_cols)} FROM {sessions} s WHERE {only}")
        if not u_cols:
            return old
        task = "coalesce(u.task, '')" if "task" in u_cols else "''"
        new = (f"SELECT s.id, s.source, {when('coalesce(u.first_seen, s.started_at)', 'started_at')}, "
               f"{when('coalesce(u.last_seen, u.first_seen, s.started_at)', 'last_seen')}, u.billing_provider, u.model, "
               f"{task} <> '' helper, {task} task, "
               f"{columns('u', u_cols)} FROM {usage} u JOIN {sessions} s ON s.id = u.session_id WHERE {only}"
               + ("" if helpers else f" AND {task} = ''"))
        # These two are also in the counters of `sessions`; the other helpers are only in the table.
        return (f"{new} UNION ALL {old} AND NOT EXISTS (SELECT 1 FROM {usage} u "
                f"WHERE u.session_id = s.id AND {task} IN ('', 'voice_chat'))")

    out = booked("main.sessions", "main.session_model_usage", s_cols, u_cols, "1")
    if k_cols:
        out += " UNION ALL " + booked("kept.kept_sessions", "kept.kept_usage", k_cols, ku_cols, f"s.id {_GONE}")
    return f"({out})"


# ── age of what is shown ──────────────────────────────────────────────

def parse_ts(value) -> float | None:
    """Epoch of an ISO timestamp, or None. Python before 3.11 does not read a trailing Z."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def cost_age_days(cost: dict | None) -> int | None:
    """How many days ago the billing data ends — counted now.

    The collector also writes an age, but only when it runs: once it stops, that
    number stops with it, and money from two months ago stays "1 day old" for ever.
    """
    cost = cost or {}
    try:
        return (datetime.now(timezone.utc).date() - date.fromisoformat(str(cost.get("data_through")))).days
    except ValueError:
        age = cost.get("data_age_days")
        return int(age) if isinstance(age, (int, float)) else None


def duration(seconds: float) -> str:
    """'40 min', '17 h', '2 d 6 h'."""
    hours = int(seconds // 3600)
    if hours < 1:
        return _("{m} min").format(m=int(seconds // 60))
    if hours < 48:
        return _("{h} h").format(h=hours)
    return _("{d} d {h} h").format(d=hours // 24, h=hours % 24)


def fmt_age(seconds: float) -> str:
    """'5 min ago'."""
    return _("{t} ago").format(t=duration(max(0.0, seconds)))


# ── formatting ────────────────────────────────────────────────────────

ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}


def esc(s) -> str:
    """HTML-escape any value. Only None is empty.

    `str(s or "")` used to turn 0, 0.0 and False into a blank — so a bar or a
    tile whose value was legitimately zero rendered as nothing at all, which is
    exactly the "absent vs zero" confusion this dashboard refuses to make
    everywhere else.
    """
    return "".join(ESC.get(c, c) for c in ("" if s is None else str(s)))


def fmt_tok(n) -> str:
    n = int(n or 0)
    if n >= 1_000_000:
        return number(f"{n/1_000_000:.1f}M")
    if n >= 1_000:
        return f"{n/1_000:.0f}K"
    return str(n)


def fmt_usd(x: float) -> str:
    return f"${x:.0f}" if x >= 100 else number(f"${x:.2f}")


def num(n) -> str:
    return number(f"{int(n):,}")


# ── HTML bricks ───────────────────────────────────────────────────────

def metrics(pairs) -> str:
    cells = "".join(
        f'<div class="um"><div class="uml">{esc(l)}</div><div class="umv">{esc(v)}</div></div>'
        for l, v in pairs
    )
    return f'<div class="umrow">{cells}</div>'


def simple_bar(label: str, value, vmax, color: str, value_txt: str | None = None) -> str:
    w = max(2, int(value * 100 / vmax)) if vmax else 2
    return (
        f'<div class="bar"><span class="blab">{esc(label)}</span>'
        f'<span class="btrack"><span class="bfill" style="width:{w}%;background:{color}"></span></span>'
        f'<span class="bval">{esc(value_txt if value_txt is not None else value)}</span></div>'
    )


def kpi(cls: str, label: str, value: str, sub: str, size: int = 19) -> str:
    return (f'<div class="kpi {cls}"><div class="l">{esc(label)}</div>'
            f'<div class="v" style="font-size:{size}px">{value}</div>'
            f'<div class="x">{esc(sub)}</div></div>')


def sec(title: str, note: str, body: str, sec_id: str = "") -> str:
    idattr = f' id="{sec_id}"' if sec_id else ""
    return (f'<div class="sec"{idattr}><div class="sec-h"><h2>{esc(title)}</h2>'
            f'<span class="ln"></span><span class="note">{esc(note)}</span></div>{body}</div>')


def ubar(label: str, cur: int, limit: int, sub: str) -> str:
    pct = (cur / limit * 100) if limit else 0
    w = max(2.0, min(100.0, pct))
    color = "var(--no)" if pct >= 100 else ("var(--part)" if pct >= 85 else "var(--ok)")
    return (
        f'<div class="ubar"><div class="ubh"><span>{esc(label)}</span>'
        f'<b>{fmt_tok(cur)} / {fmt_tok(limit)}</b></div>'
        f'<div class="ubt"><span class="ubf" style="width:{w:.0f}%;background:{color}"></span></div>'
        f'<div class="ubp">{pct:.0f}% {esc(sub)}</div></div>'
    )


def eff_bar(label: str, pct: float, sub: str, color: str) -> str:
    w = max(2.0, min(100.0, pct))
    return (
        f'<div class="ubar"><div class="ubh"><span>{esc(label)}</span><b>{pct:.0f}%</b></div>'
        f'<div class="ubt"><span class="ubf" style="width:{w:.0f}%;background:{color}"></span></div>'
        f'<div class="ubp">{esc(sub)}</div></div>'
    )


def remain_color(remaining: float) -> str:
    if remaining <= 10:
        return "var(--no)"
    if remaining <= 25:
        return "var(--part)"
    return "var(--ok)"


# ── config.yaml without PyYAML ───────────────────────────────────────

def yaml_get(path: str, default: str = "") -> str:
    """Scalar at dotted path from config.yaml by naive indentation walk.

    Enough for flat provider keys (stt.provider, auxiliary.vision.model); the
    system python has no PyYAML and generators must stay stdlib-only.
    """
    lines = read_text_safe(home() / "config.yaml").splitlines()
    if not lines:
        return default
    keys, depth = path.split("."), 0
    want: int | None = 0        # the column of the keys on this level; None = the first line below the parent shows it
    parent = -1
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= parent:
            return default
        want = indent if want is None else want
        if indent != want:
            continue
        key, sep, val = line.strip().partition(":")
        if not sep or key != keys[depth]:
            continue
        val = val.split(" #", 1)[0].strip().strip("'\"")
        if depth == len(keys) - 1:
            return val or default
        depth, parent, want = depth + 1, indent, None
    return default


_YAML_PAIR = re.compile(r"""\s*(["']?)([\w.-]+)\1\s*:\s*("[^"]*"|'[^']*'|[^,{}\[\]]*)""")


def _yaml_flat(text: str) -> dict:
    """`a: b` or `{a: b, c: d}` of plain values."""
    return {m[2]: re.sub(r"\s+#.*", "", m[3]).strip().strip("'\"") for m in _YAML_PAIR.finditer(text)}


def yaml_maps(key: str, text: str | None = None) -> list[dict]:
    """The mappings under a top-level key of config.yaml (or of `text`, a copy of it): a list of them or a lone one, in block or flow style.

    Values are plain strings; what is nested inside an entry is skipped. Hermes itself writes the list
    without an indent, people write it with one.
    """
    out: list[dict] = []
    inside, level = False, None         # level: the column of the entry's own keys
    lines = iter((read_text_safe(home() / "config.yaml") if text is None else text).splitlines())
    for line in lines:
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0 and not (inside and body.startswith("-")):
            name, _colon, rest = body.partition(":")
            inside, level = name.strip("'\"") == key, None
            rest = rest.split(" #", 1)[0].strip()
            if inside and rest:
                while rest.count("[") > rest.count("]"):        # the brackets may close some lines below
                    more = next(lines, None)
                    if more is None:
                        break
                    rest += " " + more.split(" #", 1)[0]
                return [_yaml_flat(m) for m in re.findall(r"\{[^{}]*\}", rest)]
            continue
        if not inside:
            continue
        item = body.startswith("-") and (level is None or indent < level)
        if item:
            body = body[1:].lstrip()
            body = "" if body.startswith("#") else body
            level = len(line.rstrip()) - len(body) if body else None
            out.append({})
        elif level is None:
            level = indent
            out.append({})
        elif indent != level or body.startswith("-"):       # a value of its own inside the entry
            continue
        out[-1].update(_yaml_flat(body if body.startswith("{") else body.partition(" #")[0]))
    return [m for m in out if m]


def read_json(path: Path):
    try:
        import json
        return json.loads(read_text_safe(path, "null"))
    except (OSError, ValueError):
        return None


def label_for(value: str, table: dict, fallback: str = "") -> str:
    return _(str(table.get(value, fallback or value)))
