"""Settings page — the one part of the dashboard that is not static.

A static page cannot edit its own configuration, accept a billing export or
trigger a rebuild, so this is a tiny local server that renders **inside the same
design system** (same style.css, sidebar and tabs as the dashboard) and offers
one form field per setting instead of a raw JSON blob.

    python -m hermes_dashboard.settings [--config dashboard.json] [--host 127.0.0.1] [--port 8648]

What it can do: edit dashboard.json field by field (schema in settings_schema.py),
edit budgets.env key by key (comments preserved), upload a billing export CSV into
cache/, rebuild now, show the last build log.

Security model:
  • binds to 127.0.0.1 only; expose it through the same reverse-proxy location
    that already protects the dashboard with basic-auth (examples/nginx.conf);
  • every POST needs the CSRF token minted at start-up and a same-host Origin;
  • only paths declared in the schema are written — an unknown form field is
    ignored, so a stray name cannot inject a key into dashboard.json — and only
    those whose value has changed;
  • it never chooses what runs: "rebuild" spawns one fixed command, budgets.env
    (which cron wrappers `source`) takes only plain numbers from here, and the
    paths of what the build executes or opens (SERVER_ONLY) are read-only;
  • dashboard.json is validated and backed up before it is replaced;
  • uploads are capped (5 MB) and must look like a cost CSV.
"""
from __future__ import annotations

import argparse
import email.parser
import functools
import hashlib
import hmac
import html as html_lib
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from . import common, gen_banner, gen_chats, gen_usage, render
from .common import atomic_write, cost_age_days, esc, read_json
from .config import DEFAULTS, LANG_CHARS, Config, child_environment, load_config, set_current
from .gen_cron import read_jobs
from .i18n import _, available, canonical, date_fmt, name as lang_name, punctuate, set_lang
from .settings_schema import BUDGET_HELP, PAY_WAYS, SCHEMA

MAX_UPLOAD = 5 * 1024 * 1024
LOCK_WAIT_S = 5
from .collectors.anthropic_cost import CSV_SUFFIX as CSV_NAME   # one convention, one place
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENV_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


# Settings that decide which program the build starts, which file it opens and where
# it writes. The dashboard password is handed out to look at numbers; with these
# editable from the browser it was also a shell on the server.
SERVER_ONLY = ("paths.hermes_home", "paths.out_dir", "paths.venv_python", "paths.hermes_cli", "paths.node", "paths.budgets_env",
               "paths.history_csv", "paths.config_descriptions", "memory_map.plugin_dir", "memory_map.python",
               "memory_map.store", "config_map.truth_ref", "security.log_files", "providers.primary.quota_cache")
NUMBER_RE = re.compile(r"-?[0-9]+(\.[0-9]+)?")
# A number is enough to break the shell that sources budgets.env when it lands in one of these.
RESERVED_RE = re.compile(r"PATH|HOME|IFS|ENV|SHELL|HERMES_HOME|(LD_|BASH|PYTHON).*")


# ── dotted-path helpers ─────────────────────────────────────────────────

def dig(data: dict, path: str, default=None):
    node = data
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def put(data: dict, path: str, value) -> None:
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        nxt = node.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            node[part] = nxt
        node = nxt
    node[parts[-1]] = value


def _num(s: str, kind: str):
    s = (s or "").strip().replace(" ", "").replace(",", ".")
    if s == "":
        return 0 if kind == "int" else 0.0
    try:
        value = float(s)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"«{s}» is not a number")
    return int(value) if kind == "int" else value


def _csv_list(s: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,\n]", s or "") if p.strip()]


# ── reading the form back into a config dict ────────────────────────────

FIELDS = [f for section in SCHEMA for card in section["cards"] for f in card["fields"]]
AMOUNTS = {"tokens": ("in_per_m", "out_per_m"), "plan": ("per_month",), "both": ("per_month", "in_per_m", "out_per_m"), "free": ()}


def apply_form(data: dict, fields: dict[str, str]) -> list[str]:
    """Write into `data` what the form changed in the fields of the schema. Returns problems.

    A value that is the one the page has shown is not written: the file would fill up with today's defaults, and what
    the dashboard finds out by itself would be frozen in it.
    """
    errs: list[str] = []
    shown = Config(data)
    for f in FIELDS:
        path = f["path"]
        if path in SERVER_ONLY:
            continue
        try:
            if f["kind"] == "zone":
                _apply_zone(data, fields)
                continue
            was = shown.get(path)
            new = _read_field(f, fields, was, shown.languages)
        except ValueError as e:
            errs.append(f"{path}: {e}")
            continue
        if new is not None and new != was:
            put(data, path, new)
    if fields.get("_reserves_auto") == "1":
        _reserves_from_hermes(data)
    return errs


def _read_field(f: dict, fields: dict[str, str], was, langs: list[str]):
    """The value the form gives to this field, None when it has none."""
    path, kind = f["path"], f["kind"]
    raw = fields.get(path)
    if kind in ("text", "select", "language"):
        return None if raw is None else was if _same(raw, was) else raw.strip()
    if kind in ("number", "int"):
        return None if raw is None else was if _same(raw, was) else _num(raw, kind)
    if kind == "date":
        # an impossible one is named by Config.validate(), for the file as well as for the form
        return None if raw is None else raw.strip()
    if kind == "bool":
        return None if raw is None else raw in ("1", "on", "true")
    if kind == "csv":
        return None if raw is None else _csv_list(raw)
    if kind in ("i18n", "i18n_lines"):
        got = {l: fields[f"{path}.{l}"].replace("\r\n", "\n").strip() for l in langs if f"{path}.{l}" in fields}
        if kind == "i18n_lines":
            got = {l: [x.strip() for x in v.splitlines() if x.strip()] for l, v in got.items()}
        return _with_texts(was, got, langs) if got else None
    if kind == "languages":
        if f"{path}.__present" not in fields:
            return None
        known = available()
        now = {canonical(l) for l in was or []}
        on = {l for l in known if fields.get(f"{path}.{l}") == "1"}
        # one without a translation here is not on the page: validate() names it
        return was if on == now & set(known) else [l for l in known if l in on] + sorted(now - set(known))
    rows = _rows(fields, f"{path}.{'__k' if kind in ('map', 'chats') else 'id' if kind == 'prices' else f['item'][0]['key']}")
    if rows is None:
        return None
    if fields.get(f"{path}.__was", _mark(was)) != _mark(was):
        raise ValueError(_("this list has been changed in the file while the page was open. Open the page again and repeat the change."))
    if kind in ("map", "chats"):
        out = {}
        for i in rows:
            k, v = (fields.get(f"{path}.{part}.{i}", "").strip() for part in ("__k", "__v"))
            if k and (v or kind == "map"):
                out[k] = v
        return out
    # a row keeps the number it had in the list the form was drawn from, and with it what the form does not show
    stored = was if isinstance(was, list) else []
    read = _read_price if kind == "prices" else _read_row
    out = []
    for i in rows:
        old = stored[i] if i < len(stored) else {}
        item = read(f, fields, i, old if isinstance(old, dict) else {}, langs)
        if item or old and item == old:
            out.append(item)
    return out


def _mark(value) -> str:
    """Tells one state of a list from another: its rows are known to the form by their numbers."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


def _same(raw: str, value) -> bool:
    """The control still says what it was drawn with."""
    return raw.strip() == _drawn(value).strip()


def _drawn(value) -> str:
    return "" if value is None else ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _texts(value, langs: list[str]) -> dict:
    """A caption by language; one written as a plain string is for all of them and stands in the first field."""
    return dict(value) if isinstance(value, dict) else {langs[0]: value} if value else {}


def _with_texts(was, got: dict, langs: list[str]):
    # the form has only the languages being built; the texts in the others stay as they were
    before = {k: v for k, v in _texts(was, langs).items() if v}
    after = {k: v for k, v in {**before, **got}.items() if v}
    return was if after == before else after


def _read_row(f: dict, fields: dict[str, str], i: int, old: dict, langs: list[str]) -> dict:
    item = {k: v for k, v in old.items() if k not in {sub["key"] for sub in f["item"]}}
    for sub in f["item"]:
        key, kind = sub["key"], sub["kind"]
        name = f"{f['path']}.{key}.{i}"
        if kind == "i18n":
            value = _with_texts(old.get(key), {l: fields[f"{name}.{l}"].strip() for l in langs if f"{name}.{l}" in fields}, langs)
        else:
            raw = fields.get(name, "")
            if key in old and _same(raw, old[key]):
                item[key] = old[key]
                continue
            value = _num(raw, kind) if kind in ("number", "int") and raw.strip() else _csv_list(raw) if kind == "csv" else raw.strip()
        if value or value == 0 and kind in ("number", "int"):
            item[key] = value
    primary = next((sub["key"] for sub in f["item"] if sub.get("primary")), f["item"][0]["key"])
    return item if item.get(primary) or item == old else {}


def pay_way(p: dict) -> str:
    month, tokens = common.amount(p.get("per_month")), common.amount(p.get("in_per_m")) or common.amount(p.get("out_per_m"))
    return "free" if p.get("free") else "both" if month and tokens else "plan" if month else "tokens"


def _read_price(f: dict, fields: dict[str, str], i: int, old: dict, _langs) -> dict:
    """One row of providers.prices: only the amounts of the way it is paid are kept."""
    def said(key: str) -> str:
        return fields.get(f"{f['path']}.{key}.{i}", "").strip()
    how = said("how") if said("how") in AMOUNTS else "tokens"
    as_it_was = how == pay_way(old)
    item = {k: v for k, v in old.items() if k not in ("id", "model", "free", "currency", "per_month", "in_per_m", "out_per_m")}
    for key in ("id", "model", "per_month", "in_per_m", "out_per_m"):
        raw = said(key)
        if key in old and _same(raw, old[key]) and (as_it_was or key == "id"):
            item[key] = old[key]
        elif raw and (key == "id" or key == "model" and how == "free"):
            item[key] = raw
        elif raw and key in AMOUNTS[how]:
            item[key] = _num(raw, "number")
    if how == "free":
        item["free"] = True
    elif as_it_was and "free" in old:
        item["free"] = old["free"]
    currency = said("currency") or "USD"
    if currency == (old.get("currency") or "USD"):
        item.update({"currency": old["currency"]} if "currency" in old else {})
    elif currency != "USD":
        item["currency"] = currency
    answered = how == "free" or any(item.get(k) for k in AMOUNTS[how])
    return item if item.get("id") and (answered or old) else {}


def _apply_zone(data: dict, fields: dict[str, str]) -> None:
    """"=" is what the file says now, "" the zone of Hermes, anything else a name; the offset is counted from it at every build."""
    name = fields.get("timezone.name", "=")
    now = common.stated_zone(data)
    others = {k: v for k, v in now.items() if k not in ("name", "offset_hours", "label")}
    if name == "=" or name == (now.get("name") if "offset_hours" not in now else None):
        return
    if name and name not in zones():
        raise ValueError(f"«{name}» is not a time zone")
    data.pop("timezone", None)
    if name or others:
        data["timezone"] = {**others, **({"name": name} if name else {})}


def _reserves_from_hermes(data: dict) -> None:
    """Drops the list written by hand. What Hermes cannot know of it, which keys are free, moves to the prices."""
    shown = Config(data)
    prices = list(shown.get("providers.prices"))
    told = {(p.get("id"), p.get("model") or "") for p in prices if p.get("free")}
    for p in shown.get("providers.free"):
        if p.get("id") and (p["id"], p.get("model") or "") not in told:
            prices.append({"id": p["id"], **({"model": p["model"]} if p.get("model") else {}), "free": True})
    for key in ("paid", "free"):
        data.get("providers", {}).pop(key, None)
    if prices:
        put(data, "providers.prices", prices)


def _rows(fields: dict[str, str], prefix: str) -> list[int] | None:
    """Row indices present in the form for a repeatable block (None = block absent)."""
    idx = set()
    pref = prefix + "."
    for name in fields:
        if not name.startswith(pref):
            continue
        tail = name[len(pref):].split(".")[0]
        if tail.isdigit():
            idx.add(int(tail))
    return sorted(idx) if idx else ([] if (prefix + ".__present") in fields else None)


# ── budgets.env ─────────────────────────────────────────────────────────

def parse_env(text: str) -> list[dict]:
    """Ordered lines: {'kind': 'kv'|'raw', ...}. Comments and blanks are preserved."""
    out = []
    for line in text.splitlines():
        m = ENV_LINE_RE.match(line)
        if m:
            rest = m.group(2)
            val, _sep, comment = rest.partition("#")
            out.append({"kind": "kv", "key": m.group(1), "value": val.strip(),
                        "comment": ("#" + comment) if _sep else ""})
        else:
            out.append({"kind": "raw", "text": line})
    return out


def render_env(lines: list[dict], values: dict[str, str], extra: list[tuple[str, str]]) -> str:
    out = []
    seen = set()
    for ln in lines:
        if ln["kind"] == "raw":
            out.append(ln["text"])
            continue
        key = ln["key"]
        seen.add(key)
        val = values.get(key, ln["value"])
        pad = "   " if ln["comment"] else ""
        out.append(f"{key}={val}{pad}{ln['comment']}".rstrip())
    for key, val in extra:
        if key and key not in seen:
            out.append(f"{key}={val}")
    return "\n".join(out).rstrip("\n") + "\n"


# ── server state ────────────────────────────────────────────────────────

class State:
    def __init__(self, cfg: Config):
        self._use(cfg)
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.build_log = ""
        self.build_running = self.build_again = self.build_failed = False
        self.messages: list[tuple[str, str]] = []

    def _use(self, cfg: Config) -> None:
        self.cfg = cfg
        set_current(cfg)
        common.fill_zone(cfg)

    def sync(self) -> None:
        """The file is also edited on the server: the page shows what it says now."""
        given = self._on_disk(self.cfg_path())
        if given and given != self.cfg.given:
            self._use(Config(given, self.cfg.path))

    def flash(self, kind: str, text: str) -> None:
        self.messages.append((kind, text))

    def pop_flash(self) -> list[tuple[str, str]]:
        m, self.messages = self.messages, []
        return m

    # paths
    def cfg_path(self) -> Path:
        return self.cfg.path or (self.cfg.home / "dashboard" / "dashboard.json")

    def budgets_path(self) -> Path:
        return self.cfg.path_in_home(self.cfg.get("paths.budgets_env", "dashboard/budgets.env"))

    def csv_path(self) -> Path:
        # The documented override belongs to the collector — honour the same
        # name here, or the upload lands where nothing reads it.
        for var in ("HERMES_DASHBOARD_ANTHROPIC_COST_CSV", "HERMES_DASHBOARD_COST_CSV"):
            override = os.environ.get(var)
            if override:
                return Path(override)
        for p in self.cfg.get("providers.paid", []):
            cache = p.get("cost_cache")
            if cache:
                # the id is typed in the browser: a file name can be made of it, a path cannot
                name = re.sub(r"[^A-Za-z0-9._-]", "_", str(p.get("id", "provider")))
                return self.cfg.home / "cache" / (name + "_" + CSV_NAME)
        return self.cfg.home / "cache" / CSV_NAME

    # actions
    def save_settings(self, fields: dict[str, str]) -> str | None:
        p = self.cfg_path()
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except ValueError as e:
            return f"the current dashboard.json is not valid JSON ({e}) — fix it on disk first"
        if not isinstance(data, dict):
            data = {}
        before = json.dumps(data)
        errs = apply_form(data, fields)
        if errs:
            return "; ".join(errs[:4])
        if json.dumps(data) == before:
            return None
        errs = Config(data).validate()
        if errs:
            return "; ".join(errs)
        return self._write_config(p, data)

    def save_config_raw(self, text: str) -> str | None:
        try:
            data = json.loads(text)
        except ValueError as e:
            return f"JSON: {e}"
        if not isinstance(data, dict):
            return "dashboard.json must be a JSON object"
        errs = Config(data).validate()
        if errs:
            return "; ".join(errs)
        return self._write_config(self.cfg_path(), data)

    def _write_config(self, p: Path, data: dict) -> str | None:
        locked = [k for k in SERVER_ONLY if dig(data, k) != dig(self._on_disk(p), k)]
        if locked:
            return _("{keys}: changed only in the file on the server, not from the browser").format(
                keys=", ".join(locked))
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_file():
            p.with_suffix(".json.bak").write_bytes(p.read_bytes())
        _atomic(p, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        self._use(load_config(str(p)))
        return None

    @staticmethod
    def _on_disk(p: Path) -> dict:
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def save_budgets(self, fields: dict[str, str]) -> str | None:
        p = self.budgets_path()
        text = p.read_text(encoding="utf-8") if p.is_file() else ""
        lines = parse_env(text)
        values = {}
        for ln in lines:
            if ln["kind"] != "kv":
                continue
            name = "budget." + ln["key"]
            if name in fields:
                v = fields[name].strip()
                if v and v != ln["value"] and not NUMBER_RE.fullmatch(v):
                    return _("{key}: only a number can be saved from here; edit the file on the server for "
                             "anything else").format(key=ln["key"])
                values[ln["key"]] = v
        extra = []
        nk, nv = fields.get("budget.__newkey", "").strip(), fields.get("budget.__newval", "").strip()
        if nk:
            if not KEY_RE.match(nk) or RESERVED_RE.fullmatch(nk):
                return f"«{nk}» is not a valid variable name (A–Z, digits, underscore)"
            if not NUMBER_RE.fullmatch(nv):
                return _("{key}: only a number can be saved from here; edit the file on the server for "
                         "anything else").format(key=nk)
            extra.append((nk, nv))
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.is_file():
            p.with_suffix(".env.bak").write_bytes(p.read_bytes())
        _atomic(p, render_env(lines, values, extra))
        return None

    def save_csv(self, data: bytes, filename: str) -> str | None:
        if len(data) > MAX_UPLOAD:
            return f"file too large (> {MAX_UPLOAD // 1024 // 1024} MB)"
        head = data[:4096].decode("utf-8", "ignore").lower()
        if "cost" not in head or "," not in head:
            return "this does not look like a cost export CSV (no «cost» column in the header)"
        atomic_write(self.csv_path(), data)
        return None

    def rebuild(self) -> None:
        if self.build_running:
            self.build_again = True         # it may have read the settings before the last save
            return
        self.build_running = True

        def run():
            cmd = [sys.executable, "-m", "hermes_dashboard.build", "--config", str(self.cfg_path())]
            env = child_environment(self.cfg.home, {"PYTHONPATH": str(Path(__file__).parent.parent)})
            tries = 0
            while True:
                self.build_again = False
                try:
                    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
                    self.build_failed = r.returncode != 0
                    self.build_log = f"$ {' '.join(cmd)}\nrc={r.returncode}\n" + (r.stdout + r.stderr)[-6000:]
                    locked = "another build holds" in r.stderr
                except (OSError, subprocess.SubprocessError) as e:
                    self.build_failed, self.build_log, locked = True, f"build failed to start: {e}", False
                # the build of cron is at work, with the settings from before the save
                if locked and tries < 20:
                    tries += 1
                    time.sleep(LOCK_WAIT_S)
                    continue
                self.build_failed = self.build_failed or locked     # the pages are still the old ones
                with self.lock:                 # a save holds it too: it finds a build that will look once more, or none
                    if not self.build_again:
                        self.build_running = False
                        return

        threading.Thread(target=run, daemon=True).start()


def _atomic(p: Path, text: str) -> None:
    atomic_write(p, text)


def _age_txt(p: Path) -> str:
    if not p.is_file():
        return _("no file yet")
    d = (time.time() - p.stat().st_mtime) / 86400
    return _("today") if d < 1 else _("{d} days old").format(d=f"{d:.0f}")


# ── form widgets ────────────────────────────────────────────────────────
# Every control names its form by an attribute: the rare settings stand between other forms, and forms do not nest.

FORM = ' form="cfg"'


def _ident(name: str) -> str:
    return "f-" + re.sub(r"[^\w-]", "-", name)


def _input(name: str, value, kind: str = "text", placeholder: str = "", form: str = FORM, label: str = "", options: str = "") -> str:
    t = "number" if kind in ("number", "int") else "date" if kind == "date" else "text"
    step = ' step="any"' if kind == "number" else ' step="1"' if kind == "int" else ""
    # none of the numbers here means anything at zero but "not set"
    shown = "" if t == "number" and value in (0, None) else _drawn(value)
    return (f'<input type="{t}"{step}{form} id="{_ident(name)}" name="{esc(name)}" value="{esc(shown)}"'
            + (f' placeholder="{esc(placeholder)}"' if placeholder else "") + (f' aria-label="{esc(label)}"' if label else "")
            + (f' list="{options}"' if options else "") + ">")


def _textarea(name: str, value: str, rows: int = 3) -> str:
    return f'<textarea{FORM} id="{_ident(name)}" name="{esc(name)}" rows="{rows}">\n{esc(value)}</textarea>'


def _select(name: str, value, options, label: str = "") -> str:
    opts = "".join(
        f'<option value="{esc(v)}"{" selected" if str(value) == str(v) else ""}>{esc(t)}</option>'
        for v, t in options)
    return (f'<select{FORM} id="{_ident(name)}" name="{esc(name)}"' + (f' aria-label="{esc(label)}"' if label else "") + f'>{opts}</select>')


def _switch(name: str, on: bool, label: str, hint: str, locked: bool = False) -> str:
    control = (f'<input type="checkbox"{FORM} id="{_ident(name)}" name="{esc(name)}" value="1"{" checked" if on else ""}'
               f'{" disabled" if locked else ""}>')
    return (("" if locked else f'<input type="hidden"{FORM} name="{esc(name)}" value="0">')
            + f'<label class="st-switch"><b>{esc(label)}</b>{control}' + (f'<span class="fhint">{hint}</span>' if hint else "") + "</label>")


def _fld(f: dict, control: str, ident: str = "", unit: str = "", hint: str = "", tag: str = "label") -> str:
    """One setting. `data-f` is what the script watches; without a single control to name, the label is a heading."""
    label = esc(_(f["label"]))
    head = f'<label for="{ident}">{label}</label>' if ident else f'<div class="lb">{label}</div>'
    cls = "fld" + (" narrow" if f.get("narrow") or f["kind"] in ("number", "int", "date") else "") + (f' {f["cls"]}' if f.get("cls") else "")
    return (f'<div class="{cls}" data-f="{esc(f["path"])}" data-n="{label}">{head}<div class="fctl">{control}'
            + (f'<span class="funit">{esc(_(unit))}</span>' if unit else "") + '</div><div class="was" hidden></div>'
            + (f'<div class="fhint">{hint}</div>' if hint else "") + "</div>")


def _sub_control(name: str, sub: dict, value, langs: list[str]) -> str:
    kind, label = sub["kind"], _(sub["label"])
    if kind == "i18n":
        cur = _texts(value, langs)
        return "".join('<span class="minilang">' + esc(lang_name(l)) + "</span>"
                       + _input(name + "." + l, cur.get(l, ""), label=f"{label}, {lang_name(l)}") for l in langs)
    if kind == "select":
        return _select(name, value, sub["options"], label)
    # a number of a list is shown as it stands: zero there is somebody's word
    return _input(name, _drawn(value) if value == 0 else value, kind, sub.get("placeholder", ""), label=label, options=sub.get("list", ""))


def _orow(cells: str) -> str:
    title = esc(_("Remove row"))
    return f'<div class="orow">{cells}<button type="button" class="rowdel" title="{title}" aria-label="{title}">\u00d7</button></div>'


def _rc(label: str) -> str:
    """Opens a cell. A phone has no heads above the columns, there the cell shows `label` itself (style.css)."""
    return '<div class="rc" data-label="' + esc(label) + '">'


def _rowset(path: str, present_key: str, body: str, tmpl: str, next_i: int, add_label: str, head: str = "", grid: str = "") -> str:
    return (f'<div class="rowset" data-path="{esc(path)}" data-next="{next_i}"' + (f' style="--cols:{esc(grid)}"' if grid else "") + ">"
            + f'<input type="hidden"{FORM} name="{esc(path)}.{esc(present_key)}.__present" value="1">'
            + (f'<div class="orow ohead">{head}</div>' if head else "") + f'<div class="obody">{body}</div><template>{tmpl}</template>'
            + f'<button type="button" class="addrow">+ {esc(_(add_label))}</button></div>')


def _objects(f: dict, cur, langs: list[str]) -> str:
    path, item = f["path"], f["item"]

    def row(i, obj) -> str:
        return _orow("".join(_rc(_(sub["label"])) + _sub_control(f'{path}.{sub["key"]}.{i}', sub, obj.get(sub["key"]), langs) + "</div>"
                             for sub in item))
    values = cur if isinstance(cur, list) else []
    return _rowset(path, item[0]["key"], "".join(row(i, o) for i, o in enumerate(values) if isinstance(o, dict)), row("__I__", {}),
                   len(values), f.get("add_label", "Add row"), "".join(f'<span>{esc(_(sub["label"]))}</span>' for sub in item) + "<span></span>",
                   " ".join(sub.get("width", "1fr") for sub in item))


def _map(f: dict, cur) -> str:
    path, names = f["path"], (_(f["key_label"]), _(f["val_label"]))

    def row(i, k, v) -> str:
        return _orow("".join(_rc(n) + _input(f"{path}.{part}.{i}", x, label=n) + "</div>" for part, n, x in zip(("__k", "__v"), names, (k, v))))
    items = list(cur.items()) if isinstance(cur, dict) else []
    return _rowset(path, "__k", "".join(row(i, *kv) for i, kv in enumerate(items)), row("__I__", "", ""), len(items),
                   f["add_label"], "".join(f"<span>{esc(n)}</span>" for n in names) + "<span></span>", "1fr 1.4fr")


def _prices(f: dict, cur, unpriced: list[dict]) -> str:
    """What was answered, then a ready row for every provider somebody has to answer about."""
    path = f["path"]

    def row(i, p: dict, note: str = "") -> str:
        def cell(key: str, label: str, cls: str, kind: str = "number") -> str:
            return f'<div class="pc {cls}"><span>{esc(label)}</span>{_input(f"{path}.{key}.{i}", p.get(key), kind, label=label)}</div>'
        return _orow('<div class="prow">' + cell("id", _("Provider"), "p-id", "text")
                     + f'<div class="pc p-how"><span>{esc(_("How you pay"))}</span>'
                     + _select(f"{path}.how.{i}", pay_way(p), [(v, _(t)) for v, t in PAY_WAYS], _("How you pay")) + "</div>"
                     + cell("per_month", _("A month"), "p-month") + cell("in_per_m", _("1M in"), "p-tok") + cell("out_per_m", _("1M out"), "p-tok")
                     + f'<div class="pc p-cur"><span>{esc(_("Currency"))}</span>'
                     + _select(f"{path}.currency.{i}", p.get("currency") or "USD", [("USD", "$"), ("CNY", "¥")], _("Currency")) + "</div>"
                     + cell("model", _("Only this model"), "p-model", "text") + (f'<div class="fhint">{note}</div>' if note else "") + "</div>")
    stored = cur if isinstance(cur, list) else []
    body = "".join(row(i, p) for i, p in enumerate(stored))
    body += "".join(row(i, {"id": u["id"]}, _not_in_money(u["calls"])) for i, u in enumerate(unpriced, len(stored)))
    return _rowset(path, "id", body, row("__I__", {}), len(stored) + len(unpriced), f["add_label"])


def _not_in_money(calls: int) -> str:
    return esc(_("Requests over 30 days that are not in the money: {n}.").format(n=common.num(calls)))


def _chats(f: dict, cur) -> str:
    """The chats of the last month are named already; the ones named by hand before stay in the list."""
    names = dict(cur) if isinstance(cur, dict) else {}
    try:
        seen = [r for r in gen_chats.chats() or [] if r["cid"]]
    except sqlite3.Error:
        seen = []
    rows = [(r["cid"], r["dn"] or r["cid"], (_("DM") + " · " if r["ctype"] == "dm" else "") + _("requests: {n}").format(n=common.num(r["calls"])))
            for r in seen]
    rows += [(cid, cid, _("silent for 30 days")) for cid in names if cid not in {r[0] for r in rows}]
    if not rows:
        return f'<div class="fhint">{esc(_("Nobody wrote to the agent through a messenger in the last 30 days."))}</div>'
    path = f["path"]
    return f'<input type="hidden"{FORM} name="{esc(path)}.__k.__present" value="1">' + "".join(
        f'<div class="st-chat"><input type="hidden"{FORM} name="{esc(path)}.__k.{i}" value="{esc(cid)}">'
        f'<span>{esc(title)}<small>{esc(sub)}</small></span>'
        + _input(f"{path}.__v.{i}", names.get(cid, ""), placeholder=_("as in the messenger"), label=_("Your name for {c}").format(c=title)) + "</div>"
        for i, (cid, title, sub) in enumerate(rows))


# ── the time zone ───────────────────────────────────────────────────────

@functools.lru_cache(maxsize=1)
def zones() -> list[str]:
    """Names to choose from; empty where the system has no zone data (Windows without the tzdata package)."""
    import zoneinfo
    old = ("Etc/", "US/", "Brazil/", "Canada/", "Chile/", "Mexico/", "SystemV/", "posix/", "right/")
    return sorted(z for z in zoneinfo.available_timezones() if z == "UTC" or "/" in z and not z.startswith(old))


def _zone_text(cfg: Config) -> str:
    zone, by_hand = cfg["timezone"], "offset_hours" in (common.stated_zone(cfg.given))
    offset = f"UTC{common.tz().utcoffset(None).total_seconds() / 3600:+g}".replace("UTC+0", "UTC") if by_hand else zone["label"]
    return ", ".join(dict.fromkeys(filter(None, (str(zone.get("name") or ""), offset))))


def _zone_field(cfg: Config, f: dict) -> str:
    given = common.stated_zone(cfg.given)
    hermes = str(common.yaml_get("timezone"))
    first = _("As in Hermes ({z})").format(z=hermes) if hermes else _("As on this server")
    options = [("", first)]
    value = given.get("name") or ""
    if "offset_hours" in given or value and value not in zones():
        options.append(("=", _zone_text(cfg)))
        value = "="
    return _fld(f, _select("timezone.name", value, options + [(z, z) for z in zones()]), _ident("timezone.name"), hint=esc(_(f["help"])))


def render_field(cfg: Config, f: dict, langs: list[str], unpriced: list[dict]) -> str:
    path, kind = f["path"], f["kind"]
    cur = cfg.get(path)
    # a help text is words, not markup: it names index.<lang>.html and <b>
    hint, ident = esc(_(f.get("help", ""))), _ident(path)
    if kind == "bool":
        locked = bool(f.get("needs")) and not cfg.get(f["needs"])
        if locked:
            hint = esc(_("Needs {key}: changed only in the file on the server.").format(key=f["needs"]))
        return (f'<div class="fld" data-f="{esc(path)}" data-n="{esc(_(f["label"]))}">'
                + _switch(path, bool(cur) and not locked, _(f["label"]), hint, locked) + "</div>")
    if kind == "zone":
        return _zone_field(cfg, f)
    if kind == "select":
        options = [(v, _(t)) for v, t in f["options"]]
        return _fld(f, _select(path, cur, options), ident, hint=hint)
    if kind == "language":
        return _fld(f, _select(path, cfg.default_lang, [(l, lang_name(l)) for l in available()]), ident, hint=hint)
    if kind == "languages":
        boxes = "".join(f'<label class="st-box1"><input type="checkbox"{FORM} name="{esc(path)}.{l}" value="1"'
                        f'{" checked" if l in {canonical(x) for x in cur or []} else ""}>{esc(lang_name(l))}</label>' for l in available())
        return _fld(f, f'<input type="hidden"{FORM} name="{esc(path)}.__present" value="1">' + boxes)
    if kind in ("i18n", "i18n_lines"):
        texts, ctl = _texts(cur, langs), ""
        for l in langs:
            name, v = path + "." + l, texts.get(l) or ""
            box = (_textarea(name, "\n".join([v] if isinstance(v, str) else v), 4) if kind == "i18n_lines" else
                   _textarea(name, v, 3) if f.get("textarea") else _input(name, v, label=f'{_(f["label"])}, {lang_name(l)}'))
            ctl += '<div class="langrow"><span class="minilang">' + esc(lang_name(l)) + "</span>" + box + "</div>"
        return _fld(f, ctl, hint=hint or (esc(_("One item per line.")) if kind == "i18n_lines" else ""))
    composite = {"objects": lambda: _objects(f, cur, langs), "map": lambda: _map(f, cur), "chats": lambda: _chats(f, cur),
                 "prices": lambda: _prices(f, cur, unpriced)}
    if kind in composite:
        mark = f'<input type="hidden"{FORM} name="{esc(path)}.__was" value="{_mark(cur)}">'
        return _fld(f, mark + composite[kind](), hint=hint)
    return _fld(f, _input(path, cur, kind, f.get("placeholder", ""), options=f.get("list", "")), ident, f.get("unit", ""), hint)


# ── what each line says while it is closed ──────────────────────────────

def _is_mine(cfg: Config, data: dict, path: str) -> bool:
    """Set by the owner and different from the default: an older page wrote the defaults down with every save."""
    said = dig(data, path)
    # the zone of the config is filled in from Hermes, so here the file itself is asked
    return said is not None and (said if path == "timezone" else cfg.get(path)) not in (dig(DEFAULTS, path), {})


def summaries(cfg: Config, unpriced: list[dict], known: bool) -> dict:
    """{id of a card: (its value in words, where it comes from or "", whether an answer is missing)}."""
    prim, chats = common.primary(cfg), cfg.get("chats.names")
    chats = chats if isinstance(chats, dict) else {}
    words = {"subscription": _("subscription"), "usage": _("usage"), "free": "$0", "local": _("own server")}.get(prim["billing"], _("price unknown"))
    if prim["billing"] == "subscription" and prim["subscription_usd_month"]:
        words += f' ${prim["subscription_usd_month"]:g}/' + _("mo")
    tabs = [_(f["label"]) for f in FIELDS if f["path"].startswith("views.") and f["path"] != "views.web_fonts" and cfg.get(f["path"])
            and (not f.get("needs") or cfg.get(f["needs"]))]
    chain = sorted((step["rank"], step["label"]) for part in common.reserves(cfg) for e in part for step in e.get("steps", []))
    stated = common.reserves_stated(cfg)
    names = [gen_banner._names(e)[0] for part in common.reserves(cfg) for e in part] if stated else [label for _rank, label in chain]
    no_price = ", ".join(u["name"] for u in unpriced)
    return {
        "pay": (f'{prim["label"]} · {words}', _("from Hermes"), any(i[0] == "pay" for i in needs(cfg, unpriced))),
        "prices": (_("{p}: no price").format(p=no_price) if unpriced else
                   ", ".join(dict.fromkeys(common.provider_name(str(p.get("id") or "")) for p in cfg.get("providers.prices"))) or (_("Hermes knows them all") if known else _("no data")),
                   _("from Hermes"), bool(unpriced)),
        "name": (f'{cfg.get("agent.glyph")} {cfg.get("agent.name")}', "", False),
        "lang": (", ".join(lang_name(l) for l in cfg.languages), "", False),
        "zone": (_zone_text(cfg), _("from Hermes") if common.yaml_get("timezone") else _("from the server"), False),
        "chats": (", ".join(map(str, chats.values())) or _("as in the messenger"), _("from the messenger"), False),
        "tabs": (", ".join(tabs) or "—", "", False),
        "fonts": ("Google" if cfg.get("views.web_fonts") else _("of your system"), "", False),
        "reserves": (", ".join(names) or _("none"), _("from Hermes"), False),
    }


def needs(cfg: Config, unpriced: list[dict]) -> list[tuple]:
    """[(card, what is wrong, why it matters, button)]: only what the dashboard cannot find out by itself."""
    out, prim = [], common.primary(cfg)
    if prim["id"] and not prim["billing"]:
        out.append(("pay", _("It is not known how {p} is paid for.").format(p=prim["label"]), _("Hermes does not record it."), _("Answer")))
    if prim["billing"] == "subscription" and not prim["subscription_usd_month"]:
        out.append(("pay", _("The price of the {p} subscription is not set.").format(p=prim["label"]),
                    _("It is missing in the total of 30 days."), _("Set the price")))
    if unpriced:
        out.append(("prices", _("Hermes does not know the price of {p}.").format(p=", ".join(u["name"] for u in unpriced)),
                    html_lib.unescape(_not_in_money(sum(u["calls"] for u in unpriced))), _("Set the price")))
    if common.reserves_stated(cfg) and _chain_in_hermes():
        out.append(("reserves", _("The list of reserve models is written by hand."),
                    _("The dashboard can read it from Hermes, then it will not grow old."), _("Take from Hermes")))
    return out


def _chain_in_hermes() -> bool:
    return any(m.get("provider") and m.get("model") for m in common.yaml_maps("fallback_providers") + common.yaml_maps("fallback_model"))


# ── page ────────────────────────────────────────────────────────────────

def _csrf(state: State, lang: str, action: str) -> str:
    # Keep every request-derived value in the HTML attribute context escaped;
    # the language should already be allowlisted, but this is defense in depth.
    return (f'<input type="hidden" name="_csrf" value="{esc(state.token)}">'
            f'<input type="hidden" name="action" value="{esc(action)}">'
            f'<input type="hidden" name="lang" value="{esc(lang)}">')


def _line(ident: str, title: str, value: str, source: str, cls: str, body: str) -> str:
    return (f'<details id="r-{ident}"><summary><b>{esc(title)}</b><span class="val">{esc(value)}</span>'
            f'<span class="src{cls}" data-changed="{esc(_("changed"))}">{esc(source)}</span></summary><div class="st-in">{body}</div></details>')


def _files(state: State, lang: str, cfg: Config, raw_text: str) -> str:
    """The rare things that are files and not settings; each is a form of its own."""
    e = esc
    csvp = state.csv_path()
    found = [read_json(cfg.path_in_home(b)) for b in common.bills(cfg)]
    bill = next((b for b in found if b), None)
    age = cost_age_days(bill)
    if not bill:
        said = _("no data")
    elif age is not None and age <= cfg.number("providers.cost_fresh_days", 6, int):
        said = _("real $") + " · " + _("data through {d} · {n} days old").format(d=bill.get("data_through", "—"), n=age)
    else:
        said = _("export ends {d} — too old to use").format(d=bill.get("data_through", "—"))
    upload = (f'<p class="fhint">{e(_("Only where the bill does not come by itself: with an admin key of Anthropic in the environment of the build it does. While the newest day of the export is fresh, the page shows real money, then an estimate again."))}</p>'
              + '<form method="post" enctype="multipart/form-data">' + _csrf(state, lang, "upload_csv")
              + f'<div class="fld"><label for="csv">{e(_("CSV file"))}</label><div class="fctl"><input type="file" id="csv" name="csv" accept=".csv,text/csv" required></div>'
              + f'<div class="fhint">{e(_("Saved as"))} <code>{e(csvp.name)}</code> · {e(_age_txt(csvp))}</div></div>'
              + f'<button class="b2">{e(_("Upload"))}</button></form>')

    bp = state.budgets_path()
    rows = ""
    for ln in parse_env(bp.read_text(encoding="utf-8") if bp.is_file() else ""):
        if ln["kind"] == "kv":
            unit, help_txt = BUDGET_HELP.get(ln["key"], ("", ""))
            hint = e(_(help_txt)) if help_txt else e(ln["comment"].lstrip("# ").strip())
            rows += (f'<div class="fld narrow"><label for="{_ident("budget." + ln["key"])}">{e(ln["key"])}</label><div class="fctl">'
                     + _input("budget." + ln["key"], ln["value"], form="") + (f'<span class="funit">{e(_(unit))}</span>' if unit else "")
                     + f'</div><div class="fhint">{hint}</div></div>')
    budgets = (f'<p class="fhint">{e(_("Numbers your own alert jobs read together with the dashboard. They are reference points, not limits: nothing here throttles the agent. Only the values are rewritten; comments and unknown keys stay."))}</p>'
               + '<form method="post">' + _csrf(state, lang, "save_budgets") + rows
               + f'<div class="fld"><div class="lb">{e(_("Add a variable"))}</div><div class="fctl">'
               + _input("budget.__newkey", "", "text", "NEW_KEY", "", _("Name")) + _input("budget.__newval", "", "text", "0", "", _("Value"))
               + f'</div><div class="fhint">{e(_("Appended to the end of the file: a name of A–Z, digits and underscores, and a number."))}</div></div>'
               + f'<button class="b2">{e(_("Save budget file"))}</button></form>')

    raw = (f'<p class="fhint">{e(_("All settings at once, also those that are not on this page. Checked before it is saved; the previous version stays in dashboard.json.bak. Paths and programs are changed only in the file on the server."))}</p>'
           + '<form method="post">' + _csrf(state, lang, "save_config_raw")
           + f'<textarea class="mono" name="text" rows="18" aria-label="dashboard.json">\n{e(raw_text)}</textarea>'
           + f'<button class="b2">{e(_("Save raw JSON"))}</button></form>')
    log = f'<pre class="logbox" id="log">{e(state.build_log or _("no build yet"))}</pre>'
    return (_line("bill", _("Bill of the provider"), said, "", "", upload)
            + _line("budgets", _("Budget file"), "budgets.env", "", "", budgets)
            + _line("raw", _("Raw file"), state.cfg_path().name, "", "", raw)
            + _line("log", _("Log of the update"), _("what the last update from this page said"), "", "", log))


def _updated(cfg: Config) -> str:
    built = cfg.out_dir / "index.html"
    if not built.is_file():
        return _("The dashboard has not been built yet.")
    return _("Dashboard updated {t}.").format(t=date_fmt(datetime.fromtimestamp(built.stat().st_mtime, common.tz()), "%d.%m %H:%M"))


def build_page(state: State, lang: str, host: dict) -> str:
    state.sync()
    cfg, e = state.cfg, esc
    p = state.cfg_path()
    data = state._on_disk(p)
    raw_text = p.read_text(encoding="utf-8") if p.is_file() else "{}\n"
    asked_hermes = gen_usage.without_price()
    unpriced = asked_hermes or []
    said = summaries(cfg, unpriced, asked_hermes is not None)

    messages = "".join(f'<div class="flash {kind}">{e(text)}</div>' for kind, text in state.pop_flash())
    if state.build_running:
        messages += (f'<div class="flash" id="poll" data-done="{e(_("Done: the dashboard is up to date."))}" data-failed="{e(_("The last update failed, the dashboard shows the pages from before. The log is under “For experts”."))}" '
                     f'data-open="{e(_("Open the dashboard"))}">{e(_("The dashboard is being updated, usually it takes less than a minute."))}</div>')
    elif state.build_failed:
        messages += (f'<div class="flash bad">{e(_("The last update failed, the dashboard shows the pages from before. The log is under “For experts”."))} '
                     f'<a href="#r-log">{e(_("Log of the update"))}</a></div>')

    asked = "".join(f'<div class="st-need"><p><b>{e(what)}</b> {e(why)}</p><a class="b2" href="#r-{card}">{e(button)}</a></div>'
                    for card, what, why, button in needs(cfg, unpriced))

    def line(card: dict) -> str:
        mine = common.reserves_stated(cfg) if card["id"] == "reserves" else any(_is_mine(cfg, data, f["path"]) for f in card["fields"])
        value, source, missing = said.get(card["id"], (_(card.get("note", "")), "", False))
        source, cls = ((_("answer needed"), " miss") if missing else (_("set by you"), " you") if mine else
                       (source or (_("by default") if card["id"] in said else ""), ""))
        body = f'<p class="fhint">{e(_(card["intro"]))}</p>' if card.get("intro") else ""
        if card["id"] == "reserves" and common.reserves_stated(cfg) and _chain_in_hermes():
            label = _("Read the list from Hermes")
            body += (f'<div class="fld" data-f="_reserves_auto" data-n="{e(label)}"><label class="st-switch"><b>{e(label)}</b>'
                     f'<input type="checkbox"{FORM} name="_reserves_auto" value="1"><span class="fhint">'
                     + e(_("The list below is removed with its names and tariffs. Free keys are kept, the bill of Anthropic is found by itself.")) + "</span></label></div>")
        body += "".join(render_field(cfg, f, cfg.languages, unpriced) for f in card["fields"])
        return _line(card["id"], _(card["title"]), value, source, cls, body)

    def section(s: dict) -> str:
        return "".join(line(card) for card in s["cards"])
    sections = "".join(f'<h2 class="st-h">{e(_(s["title"]))}</h2><div class="st-box">{section(s)}</div>' for s in SCHEMA if s["id"] != "rare")
    rare = next(s for s in SCHEMA if s["id"] == "rare")
    number = sum(_is_mine(cfg, data, f["path"]) for card in rare["cards"] for f in card["fields"])

    jobs = "".join(f'<option value="{e(j.get("id", ""))}">{e(j.get("name") or "")}</option>' for j in read_jobs() or [])
    page = [
        render.head(cfg, str(cfg.get("agent.name", "Hermes")) + " — " + _("dashboard settings"), lang, base="settings"),
        render.rail(cfg, lang, "", host["dot"], host["gwt"], host["sync"], host["sha"], host["commit"],
                    current_page="settings", link_prefix="../"),
        '<main class="work"><div class="pad"><div class="st">',
        f'<div class="st-top"><div><h1>{e(_("Settings"))}</h1><p id="when">{e(_updated(cfg))}</p></div>'
        f'<form method="post">{_csrf(state, lang, "rebuild")}<button class="b2">{e(_("Update now"))}</button></form></div>',
        f'<div role="status">{messages}</div>', asked,
        f'<form method="post" id="cfg" autocomplete="off">{_csrf(state, lang, "save_settings")}</form>',
        sections,
        f'<details class="st-rare" id="r-rare"><summary>{e(_("For experts"))}'
        + (f' <span>· {e(_("set by you: {n}").format(n=number))}</span>' if number else "") + "</summary>"
        f'<p class="fhint">{e(_("For when the dashboard got something wrong. Usually there is nothing to change here."))}</p>'
        f'<div class="st-box">{section(rare)}{_files(state, lang, cfg, raw_text)}</div></details>',
        f'<datalist id="jobs">{jobs}</datalist>',
        f'<div class="st-bar" id="bar" data-unsaved="{e(_("Not saved: {n}"))}" data-was="{e(_("Was: {v}"))}" data-empty="{e(_("empty"))}"><p></p>'
        f'<a class="b2" href="?lang={e(lang)}">{e(_("Cancel"))}</a>'
        f'<button class="b1"{FORM} name="then" value="rebuild">{e(_("Save and update the dashboard"))}</button></div>',
        "</div></div></main>",
        render.bottom_tabs(cfg, lang, "", current_page="settings", link_prefix="../"),
        render.script(),
        "<script>" + FORM_JS + "</script></body></html>",
    ]
    # Only the marks that keep to the text a person reads: those of Chinese and Japanese go over the whole page, and here it holds
    # the owner's own words in the fields, which are saved as they stand.
    return punctuate("\n".join(page)) if lang in ("ar", "fr") else "\n".join(page)


FORM_JS = """
(function(){
  var bar = document.getElementById("bar"), form = document.getElementById("cfg"), leaving = false;
  var fields = [].slice.call(document.querySelectorAll("[data-f]"));
  function controls(w){ return [].slice.call(w.querySelectorAll("[name]")); }
  function value(c){ return c.type === "checkbox" ? (c.checked ? "1" : "") : c.value; }
  function state(w){ return JSON.stringify(controls(w).map(function(c){ return [c.name, value(c)]; })); }
  var was = fields.map(function(w){
    var c = controls(w).filter(function(c){ return c.type !== "hidden"; });
    return {all: state(w), one: c.length === 1 && c[0].type !== "checkbox" ? c[0] : null,
            text: c.length === 1 ? (c[0].options ? c[0].options[c[0].selectedIndex].text : c[0].value) : ""};
  });
  function look(){
    var names = [];
    fields.forEach(function(w, i){
      var now = state(w) !== was[i].all, note = w.querySelector(".was");
      w.classList.toggle("changed", now);
      if(now) names.push(w.dataset.n);
      if(note && was[i].one){ note.hidden = !now; note.textContent = bar.dataset.was.replace("{v}", was[i].text || bar.dataset.empty); }
    });
    document.querySelectorAll(".st-box > details").forEach(function(d){
      var s = d.querySelector(".src"), on = !!d.querySelector(".changed");
      if(s.dataset.said === undefined) s.dataset.said = s.textContent;
      s.textContent = on ? s.dataset.changed : s.dataset.said;
      s.classList.toggle("chg", on);
    });
    bar.hidden = !names.length;
    bar.firstElementChild.innerHTML = "<b></b> <span></span>";
    bar.querySelector("b").textContent = bar.dataset.unsaved.replace("{n}", names.length);
    bar.querySelector("span").textContent = names.join(", ");
    return names.length;
  }
  function open(hash, focus){
    var d = /^#r-/.test(hash) && document.querySelector(hash);
    if(!d) return;
    for(var p = d; p; p = p.parentElement) if(p.tagName === "DETAILS") p.open = true;
    d.scrollIntoView({block: "start"});
    var c = focus && d.querySelector(".st-in input:not([type=hidden]), .st-in select");
    if(c) c.focus({preventScroll: true});
  }
  document.addEventListener("input", look);
  document.addEventListener("change", look);
  document.addEventListener("click", function(e){
    var add = e.target.closest(".addrow"), del = e.target.closest(".rowdel"), to = e.target.closest('a[href^="#r-"]');
    if(add){
      var set = add.closest(".rowset"), i = parseInt(set.dataset.next || "0", 10), wrap = document.createElement("div");
      wrap.innerHTML = set.querySelector("template").innerHTML.split("__I__").join(String(i));
      var row = set.querySelector(".obody").appendChild(wrap.firstElementChild);
      set.dataset.next = String(i + 1);
      row.querySelector("input,select").focus();
    }
    if(del){ var next = del.closest(".rowset").querySelector(".addrow"); del.closest(".orow").remove(); next.focus(); }
    if(to){ e.preventDefault(); open(to.getAttribute("href"), true); }
    if(e.target.closest("#bar a")) leaving = true;
    if(add || del) look();
  });
  form.addEventListener("submit", function(e){
    if(!look()){ e.preventDefault(); return; }
    leaving = true;
    // only what was touched is sent: somebody may have edited the rest of the file meanwhile
    fields.forEach(function(w){ if(!w.classList.contains("changed")) controls(w).forEach(function(c){ c.disabled = true; }); });
  });
  document.querySelectorAll("form").forEach(function(f){
    f.addEventListener("submit", function(e){
      if(e.defaultPrevented) return;
      if(f !== form) leaving = !look();
      [].slice.call(f.elements).forEach(function(b){ if(b.type === "submit") b.classList.add("busy"); });
    });
  });
  window.addEventListener("pageshow", function(e){ if(e.persisted) location.reload(); });
  window.addEventListener("beforeunload", function(e){ if(!leaving && !bar.hidden){ e.preventDefault(); e.returnValue = ""; } });
  look();
  if(location.hash) open(location.hash);
  var poll = document.getElementById("poll");
  function ask(){
    fetch("health", {cache: "no-store"}).then(function(r){ return r.json(); }).then(function(s){
      if(s.building){ setTimeout(ask, 1500); return; }
      document.getElementById("when").textContent = s.updated;
      poll.className = "flash " + (s.failed ? "bad" : "ok");
      poll.textContent = s.failed ? poll.dataset.failed : poll.dataset.done;
      if(s.failed) fetch("log", {cache: "no-store"}).then(function(r){ return r.text(); }).then(function(t){ document.getElementById("log").textContent = t; });
      else { var a = document.createElement("a"); a.href = "../"; a.textContent = poll.dataset.open; poll.append(" ", a); }
    }).catch(function(){ setTimeout(ask, 5000); });
  }
  if(poll) setTimeout(ask, 1500);
})();
"""


# ── HTTP ────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "hermes-agent-dashboard-settings"
    state: State

    def log_message(self, fmt, *args):
        sys.stderr.write("settings: " + (fmt % args) + "\n")

    def _send(self, body: str, status: int = 200, ctype: str = "text/html; charset=utf-8", extra=None):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("X-Content-Type-Options", "nosniff")
        # not "no-referrer": a browser then sends "Origin: null" with the forms of this very page, and _same_host() refuses them
        self.send_header("Referrer-Policy", "same-origin")
        # The page currently has inline style/script blocks. Keep those working,
        # while restricting every other resource and all navigation targets.
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
            "script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' "
            "https://fonts.googleapis.com; img-src 'self' data:; "
            "font-src 'self' https://fonts.gstatic.com; connect-src 'self'",
        )
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _same_host(self) -> bool:
        origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or ""
        if not origin:
            return True
        try:
            origin_host = urlparse(origin).hostname
            request_host = urlparse("//" + host).hostname
        except ValueError:
            return False
        return bool(origin_host and request_host
                    and origin_host.rstrip(".").lower() == request_host.rstrip(".").lower())

    def _lang(self) -> str:
        """Active language — ONLY ever one of cfg.languages.

        ?lang= and the cookie are attacker-controlled: the value ends up in
        <html lang>, in hidden form fields and in a Set-Cookie header, so an
        unchecked string is reflected XSS (and header injection) against an
        already-authenticated admin. Whitelisting is the fix; escaping in the
        renderer is the second line of defence.
        """
        allowed = self.state.cfg.languages
        q = parse_qs(urlparse(self.path).query)
        cand = (q.get("lang") or [None])[0]
        if cand not in allowed:
            m = re.search("hd-lang=(" + LANG_CHARS + ")", self.headers.get("Cookie") or "")
            cand = m.group(1) if m else None
        return cand if cand in allowed else self.state.cfg.default_lang

    def _host_info(self) -> dict:
        from . import sysinfo
        gw = sysinfo.gateway_state()
        sha, commit = sysinfo.git_head()
        return {"dot": sysinfo.gateway_look(gw)[1],
                "gwt": _("running") if gw == "active" else gw,
                "sync": sysinfo.last_sync(), "sha": sha, "commit": commit}

    def _https_request(self) -> bool:
        """Whether the trusted proxy presented this request over HTTPS."""
        return (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower() == "https"

    # set_lang() is process-wide state and ThreadingHTTPServer answers requests
    # in parallel: without this, two browsers on different languages hand each
    # other half-translated pages. The page is cheap, so one lock is enough.
    _render_lock = threading.Lock()

    def do_GET(self):
        path = urlparse(self.path).path
        with self._render_lock:
            return self._do_get_locked(path)

    def _do_get_locked(self, path):
        lang = self._lang()
        set_lang(lang, allowed=self.state.cfg.languages, default=self.state.cfg.default_lang)
        if path.endswith("/log"):
            return self._send(self.state.build_log or _("no build yet"), ctype="text/plain; charset=utf-8")
        if path.endswith("/health"):
            return self._send(json.dumps({"ok": True, "building": self.state.build_running, "failed": self.state.build_failed,
                                          "updated": _updated(self.state.cfg)}),
                              ctype="application/json")
        return self._send(build_page(self.state, lang, self._host_info()),
                          extra={"Set-Cookie": f"hd-lang={lang}; Path=/; HttpOnly; SameSite=Lax"
                                 + ("; Secure" if self._https_request() else "")})

    def do_POST(self):
        with self._render_lock:
            return self._do_post_locked()

    def _do_post_locked(self):
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else 0
        except (TypeError, ValueError):
            return self._send("invalid Content-Length", 400, "text/plain; charset=utf-8")
        if length < 0:
            return self._send("invalid Content-Length", 400, "text/plain; charset=utf-8")
        if length > MAX_UPLOAD + 262144:
            return self._send("payload too large", 413, "text/plain")
        raw = self.rfile.read(length)
        ctype = self.headers.get("Content-Type") or ""
        fields: dict[str, str] = {}
        files: dict[str, tuple[str, bytes]] = {}
        if ctype.startswith("multipart/form-data"):
            msg = email.parser.BytesParser().parsebytes(
                b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
            for part in msg.get_payload() if msg.is_multipart() else []:
                name = part.get_param("name", header="content-disposition")
                fname = part.get_param("filename", header="content-disposition")
                payload = part.get_payload(decode=True) or b""
                if fname:
                    files[name] = (fname, payload)
                elif name:
                    fields[name] = payload.decode("utf-8", "replace")
        else:
            for k, v in parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True).items():
                fields[k] = v[-1]          # checkbox: hidden "0" first, checked "1" wins
        if not hmac.compare_digest(fields.get("_csrf", ""), self.state.token) or not self._same_host():
            return self._send(_("Request rejected: bad or missing CSRF token."), 403, "text/plain; charset=utf-8")
        lang = set_lang(fields.get("lang") or self._lang(),
                        allowed=self.state.cfg.languages,
                        default=self.state.cfg.default_lang)
        st = self.state
        action = fields.get("action", "")
        with st.lock:
            if action == "save_settings":
                err = st.save_settings(fields)
                st.flash("bad" if err else "ok", err or _("Settings saved."))
                if not err and fields.get("then") == "rebuild":
                    st.rebuild()
            elif action == "save_config_raw":
                err = st.save_config_raw(fields.get("text", ""))
                st.flash("bad" if err else "ok", err or _("dashboard.json saved (backup: dashboard.json.bak)."))
            elif action == "save_budgets":
                err = st.save_budgets(fields)
                st.flash("bad" if err else "ok", err or _("Budget file saved."))
            elif action == "upload_csv":
                f = files.get("csv")
                if not f or not f[1]:
                    st.flash("bad", _("No file received."))
                else:
                    err = st.save_csv(f[1], f[0])
                    st.flash("bad" if err else "ok",
                             err or _("Export saved as {p}. Update the dashboard to see real $ on it.").format(
                                 p=st.csv_path().name))
            elif action == "rebuild":
                st.rebuild()
            else:
                st.flash("bad", _("Unknown action."))
        self.send_response(303)
        # Relative on purpose: behind the documented proxy this process sees "/" where the
        # browser sees /dashboard/settings/, and an absolute path sent every save — with
        # its error message — to the front page of the site.
        # The value is allowlisted above, then encoded as a query parameter.
        # Never interpolate request data into a response header.
        self.send_header("Location", "?" + urlencode({"lang": lang}))
        self.end_headers()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hermes-agent-dashboard settings")
    ap.add_argument("--config")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8648)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    Handler.state = State(cfg)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    sys.stderr.write(f"settings: listening on http://{a.host}:{a.port}/ (config {cfg.path})\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
