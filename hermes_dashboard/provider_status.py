"""What Hermes says about its model providers: which key works, what is left of a quota or a balance.

Hermes is asked with two of its own commands, `hermes auth list` and `hermes usage --provider X --json`. The files with
its keys are never opened here: the commands print states and numbers, and only those are kept, in
cache/provider-status.json. The names people give their keys (often a mail) are dropped while reading.

No answer is never good news and never erases the last one: a reading keeps its own time, and the page shows it.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .common import _config_provider, atomic_write, cache_dir, parse_ts, primary_id, read_json, recorded_id, reserves, tz
from .config import Config, child_environment, current

FILE = "provider-status.json"
TIMEOUT_S = 45
FRESH_S = 3 * 3600              # several builds in a row have not learned anything: that is no longer "now"
SILENT_S = 86400                # who has nothing to tell is asked again after a day, not at every build
ADMIN_KEYS = ("HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY", "ANTHROPIC_ADMIN_KEY")

# Window key → label. The label does NOT name the duration: upstream turned out to return a single 'Session' window that
# resets after a WEEK, while the card labelled it "5 hours". The page shows the time until the reset instead.
WINDOW_LABELS = {"session": "session window", "weekly": "weekly window"}

# Becomes an argument of a command, and settings files are written by people.
_PROVIDER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_UNIT_S = {"d": 86400, "h": 3600, "m": 60, "s": 1}


# ── asking ────────────────────────────────────────────────────────────

def command(cfg: Config) -> str | None:
    """The `hermes` to ask: the one named in the settings, else the one of this agent, else the one on PATH.
    "" = switched off, None = there is none. Cron starts with a bare PATH, hence the usual places first."""
    named = os.environ.get("HERMES_DASHBOARD_HERMES_CLI") or str(cfg.get("paths.hermes_cli") or "")
    if named:
        return "" if named.lower() == "off" else os.path.expanduser(named)
    venv = cfg.home / "hermes-agent" / "venv"
    places = [Path(cfg.venv_python).parent] if cfg.venv_python else []
    for place in places + [venv / "bin", venv / "Scripts"]:
        for name in ("hermes", "hermes.exe", "hermes.cmd"):
            if (place / name).is_file():
                return str(place / name)
    usual = Path.home() / ".local" / "bin" / "hermes"
    return str(usual) if usual.is_file() else shutil.which("hermes")


def _ask(cfg: Config, cli: str, *args: str) -> tuple[int, str, str]:
    """(exit code, stdout, last line of stderr); code -1 = the command did not run."""
    env = child_environment(cfg.home, {"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"}, credentials=False)
    if cfg.data:
        env.pop("PYTHONPATH", None)     # it is there for this engine
    try:
        r = subprocess.run([cli, *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, "", type(e).__name__
    return r.returncode, r.stdout, (r.stderr.strip().splitlines() or [""])[-1].strip()[:200]


# ── reading the answers ───────────────────────────────────────────────

def _key_state(row: str, now: float) -> dict:
    """The state of one key from its line. The words after the source of the key are the state; none = it works."""
    tail = re.sub(r"^.*? priority=-?\d+ ", "", row.rstrip().removesuffix("←").rstrip())
    m = re.search(r"(?:^|\s)(rate-limited|auth failed|exhausted|signed out)\b(.*)$", tail)
    if not m:
        return {"state": "unknown"} if "(" in tail else {"state": "ok"}
    label, rest = m.groups()
    reason, notes = rest.partition("(")[0].strip()[:160], re.findall(r"\(([^()]*)\)", rest)
    last = notes[-1] if notes else ""
    if last == "ready to retry":
        return {"state": "ok"}
    if label in ("auth failed", "signed out"):
        return {"state": "rejected", "reason": reason}
    left = re.fullmatch(r"((?:\d+[dhms] ?)+) left", last)
    if left:
        parts = re.findall(r"(\d+)([dhms])", left.group(1))
        # Hermes cuts the rest off: "1d 5h" is anything up to six hours
        return {"state": "cooldown", "reason": reason, "until": now + sum(int(n) * _UNIT_S[u] for n, u in parts),
                "step": _UNIT_S[parts[-1][1]]}
    return {"state": "cooldown", "reason": reason} if not last or last.isdigit() else {"state": "unknown"}


def parse_auth_list(text: str, now: float) -> dict:
    """{provider: state} of `hermes auth list`. Hermes goes through the keys of a provider, so one that works is enough;
    a key that will come back outranks one that will not, and the soonest to come back counts."""
    pools, rows = {}, None
    for line in text.splitlines():
        head = re.match(r"(\S.*?) \(\d+ credentials?\):\s*$", line)
        if head:
            rows = pools.setdefault(head.group(1), [])
        elif rows is not None and re.match(r"  #\d+\s", line):
            rows.append(_key_state(line, now))
        elif line and not line.startswith(" "):
            rows = None
    order = {"ok": 0, "unknown": 1, "cooldown": 2, "rejected": 3}
    return {name: min(rows, key=lambda r: (order[r["state"]], r.get("until") or float("inf")))
            for name, rows in pools.items() if rows}


def parse_usage(text: str, provider: str, now: float) -> dict | None:
    """The document of `hermes usage --json` as the page and the quota file keep it, None when it is not one."""
    try:
        doc = json.loads(text[text.index("{"):])
        found = doc["windows"]
    except (ValueError, KeyError, TypeError):
        return None
    windows = []
    for w in found:
        if w.get("used_percent") is None:
            continue
        label, reset = str(w.get("label") or ""), parse_ts(w.get("resets_at"))
        key = "session" if "session" in label.lower() else "weekly" if "week" in label.lower() else label.lower()
        used = max(0.0, min(100.0, float(w["used_percent"])))
        windows.append({
            "key": key, "label": WINDOW_LABELS.get(key, label), "upstream_label": label, "detail": str(w.get("detail") or ""),
            "used_percent": round(used, 1), "remaining_percent": round(100.0 - used, 1),
            "reset_at": None if reset is None else datetime.fromtimestamp(reset, timezone.utc).isoformat(),
            "reset_local": None if reset is None else datetime.fromtimestamp(reset, tz()).strftime("%d.%m %H:%M"),
            "reset_in_h": None if reset is None else round((reset - now) / 3600.0, 1)})
    return {"fetched_at": str(doc.get("fetched_at") or datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")),
            "provider": provider, "plan": doc.get("plan"), "windows": windows,
            "details": [str(d) for d in doc.get("details") or []], "unavailable": str(doc.get("unavailable_reason") or "")}


def ask_usage(cfg: Config, cli: str, provider: str) -> tuple[dict | None, str]:
    """(the snapshot, "") or (None, why there is none, in the words of Hermes)."""
    code, out, err = _ask(cfg, cli, "usage", "--provider", provider, "--json")
    doc = parse_usage(out, provider, time.time()) if code == 0 else None
    return (doc, "") if doc else (None, err or f"exit code {code}, no answer")


# ── keeping them ──────────────────────────────────────────────────────

def _asked(cfg: Config) -> dict:
    """{id on the page: the names Hermes may know it by}: the main model first, then its reserves."""
    pid, name, out = primary_id(cfg), _config_provider(), {}
    if pid:                                     # dashboard.json may name another provider than config.yaml does
        out[pid] = [name, pid] if name and recorded_id(name) == pid else [pid]
    for entry in sum(reserves(cfg), []):
        out.setdefault(str(entry.get("id") or ""), [str(entry.get("id") or "")])
    return {k: names for k, names in out.items() if k and k != "custom" and _PROVIDER_RE.fullmatch(names[0])}


def _exact(state: dict, before: dict, snapshot: dict | None) -> dict:
    """Hermes cuts the end of a pause to the hour or the minute: "1d 5h" is anything up to six hours. The quota window
    that ends within this span gives the exact time. Without one the page names the end of the span, and the earlier
    promise while it still holds: the start of the span would creep forward from build to build and come too soon."""
    if state.get("until") is None:
        return state
    low = state["until"]
    high = low + state.pop("step", 0)
    known = [parse_ts(w.get("reset_at")) for w in (snapshot or {}).get("windows", [])] + [before.get("until")]
    return {**state, "until": next((t for t in known if t is not None and low - 60 <= t <= high + 60), high)}


def save(path: Path, providers: dict, error: str = "") -> None:
    atomic_write(path, json.dumps({"error": error, "providers": providers}, ensure_ascii=False, indent=2), mode=0o600)


def refresh(cfg: Config) -> None:
    """Ask Hermes and keep what it said. Never raises for an answer it cannot use; stderr says why."""
    cli = command(cfg)
    if cli == "":
        return
    providers = _asked(cfg)
    old, now, said = _read(), time.time(), []
    if cli is None:
        save(cache_dir() / FILE, old, "no hermes command")
        print("[collector] provider_status: no hermes command found; name it in paths.hermes_cli", file=sys.stderr)
        return

    def silent(pid):
        return now - (old.get(pid, {}).get("silent_at") or 0) < SILENT_S

    with ThreadPoolExecutor(2) as pool:         # each is a whole Python start: two at a time is enough for a small server
        listing = pool.submit(_ask, cfg, cli, "auth", "list")
        usage = {pid: pool.submit(ask_usage, cfg, cli, names[0]) for pid, names in providers.items() if not silent(pid)}
    code, out, err = listing.result()
    keys = parse_auth_list(out, now) if code == 0 else None
    if keys is None:
        said.append(f"auth list: {err or code}")
    kept = {}
    for pid, names in providers.items():
        before = old.get(pid, {})
        entry = {**before, "asked_at": now}
        snapshot, why = usage[pid].result() if pid in usage else (None, "")
        if snapshot and (snapshot["windows"] or snapshot["details"]):
            entry.update(snapshot=snapshot, silent_at=None)
        elif snapshot and not snapshot["unavailable"].startswith("Rate limited") or "no usage endpoint" in why:
            entry["silent_at"] = now
        elif why and "no credential is configured" not in why:
            said.append(f"usage {pid}: {why}")
        state = None
        if keys is not None:
            state = next((keys[n] for n in names if n in keys), {"state": "absent"})
        if (state is None or state["state"] == "unknown") and "cooling down" in why:
            state = {"state": "cooldown"}
        if state is not None:
            entry = {k: v for k, v in entry.items() if k not in ("state", "until", "reason")}
            entry.update(_exact(dict(state), before, entry.get("snapshot")), state_at=now)
        kept[pid] = entry
        if pid == primary_id(cfg) and snapshot and snapshot["windows"] and cfg.get("providers.primary.quota_cache"):
            write_quota(cfg.path_in_home(cfg.get("providers.primary.quota_cache")), snapshot)
    save(cache_dir() / FILE, kept, "" if keys is not None else said[0])
    for line in said:
        print(f"[collector] provider_status: {line}", file=sys.stderr)


def write_quota(path: Path, snapshot: dict) -> None:
    """providers.primary.quota_cache: scripts of the owner may read it, so its fields stay what they were."""
    atomic_write(path, json.dumps({k: snapshot[k] for k in ("fetched_at", "provider", "plan", "windows")},
                                  ensure_ascii=False, indent=2), mode=0o600)


# ── reading them back ─────────────────────────────────────────────────

def _read() -> dict:
    data = read_json(cache_dir() / FILE)
    found = data.get("providers") if isinstance(data, dict) else None
    return {k: v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def known(cfg: Config | None = None) -> list[tuple[str, dict]]:
    """(id, entry) of the providers in use, the main one first; a provider that has left the settings is not shown."""
    found = _read()
    return [(pid, found[pid]) for pid in _asked(cfg or current()) if pid in found]


def _now_state(entry: dict) -> str:
    """The state as of now: a pause ends by itself, and what several builds could not confirm is unknown."""
    state, until, now = entry.get("state") or "unknown", entry.get("until"), time.time()
    if state == "cooldown" and until is not None:
        return "cooldown" if until > now else "ok"
    return state if now - (entry.get("state_at") or 0) <= FRESH_S else "unknown"


def state_of(pid: str) -> tuple[str, float | None, str]:
    """(ok | cooldown | rejected | absent | unknown, when it ends, why)."""
    entry = _read().get(pid, {})
    return _now_state(entry), entry.get("until"), str(entry.get("reason") or "")


def checked(cfg: Config | None = None) -> bool:
    """False = the page cannot tell whether the key of the main model works, and has to say so."""
    cfg = cfg or current()
    pid = primary_id(cfg)
    if not pid or pid not in _asked(cfg) or command(cfg) == "":
        return True
    return state_of(pid)[0] != "unknown"


def bill_without_key(cfg: Config | None = None) -> bool:
    """The real bill came from the Cost API and the key is not in the environment (any more): it will not be renewed."""
    cfg = cfg or current()
    files = {p.get("cost_cache") for p in [cfg.get("providers.primary")] + cfg.get("providers.paid", [])} - {None, ""}
    bills = [read_json(cfg.path_in_home(f)) for f in files]
    return any(isinstance(b, dict) and b.get("source") == "admin_api" for b in bills) and not any(os.environ.get(k) for k in ADMIN_KEYS)
