"""The pages inside Hermes: what differs when the Hermes plugin starts the build instead of the owner's cron.

    python -m hermes_dashboard.build --embedded DIR

DIR is the folder Hermes gives the plugin. Everything this build writes goes there, and the only settings file it reads
is DIR/dashboard.json: the one of a separate installation names an output folder and a web address of its own.

Hermes shows the page in a frame without an origin: no storage, no way out, no other page to go to. So the page has
no switches of its own (language and theme are those of Hermes), carries a policy that loads nothing and runs only the
scripts of this build, and asks the frame's owner to open the other page. Nothing here starts a file of another plugin or
imports Hermes: what is asked of either is asked with the command `hermes`.
"""
from __future__ import annotations

import os
import secrets
from datetime import datetime
from pathlib import Path

from .common import fill_zone, primary_id
from .config import Config, load_config, set_current
from .i18n import available
from .provider_status import ADMIN_KEYS
from .render import page_name


def load(folder: Path) -> Config:
    own = Path(folder) / "dashboard.json"
    cfg = load_config(str(own)) if own.is_file() else Config()
    cfg.data = Path(folder)
    cfg.nonce = secrets.token_urlsafe(16)
    raw = cfg.raw
    raw["i18n"] = {"default": "en", "languages": available()}      # the plugin asks for one of them, see --lang
    raw["views"].update(web_fonts=False, memory_map=(cfg.given.get("views") or {}).get("memory_map") is not False)   # the build looks whether there is one
    raw["paths"].update(out_dir=str(cfg.data / "pages"), history_csv=str(cfg.cache / "dashboard-history.csv"),
                        budgets_env=str(cfg.data / "budgets.env"), settings_url="", venv_python="")
    raw["security"]["shield_file"] = ""                  # its date comes from git: the plugin starts nothing but `hermes`
    raw["providers"]["primary"]["quota_cache"] = ""      # a copy for scripts, somewhere in the home of the agent
    set_current(cfg)
    fill_zone(cfg)
    bill = cfg.cache / "anthropic_cost.json"
    if primary_id(cfg) == "anthropic" and (bill.is_file() or any(os.environ.get(k) for k in ADMIN_KEYS)):
        raw["providers"]["primary"]["cost_cache"] = str(bill)
    return cfg


def forget_other_languages(cfg: Config, lang: str, pages: Path) -> None:
    """A page of another language is of an earlier build: it may hold a fact the agent has forgotten since, or a map that was
    switched off, and nobody would build it anew until Hermes changes its language."""
    keep = {page_name(lang, cfg, base) for base in ("index", "connectors")}
    for page in pages.glob("*.html"):
        if page.name not in keep:
            page.unlink(missing_ok=True)


def _zone(name: str) -> dict:
    """The zone Hermes itself is set to, else the one of this machine. Windows may have no zone data to look a name up in."""
    now = None
    if name:
        try:
            from zoneinfo import ZoneInfo
            now = datetime.now(ZoneInfo(name))
        except Exception:  # noqa: BLE001 — a wrong name, no such file, no data at all: three different errors
            now = None
    if now is None:
        now, name = datetime.now().astimezone(), ""
    minutes = int(now.utcoffset().total_seconds() // 60)
    hours, rest = divmod(abs(minutes), 60)
    label = "UTC" + (("+" if minutes > 0 else "-") + str(hours) + (f":{rest:02d}" if rest else "") if minutes else "")
    return {"name": name or label, "offset_hours": minutes / 60, "label": label}
