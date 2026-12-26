#!/usr/bin/env python3
"""Build a demo dashboard from synthetic data — no agent required.

    python tools/make_demo.py /tmp/demo && open /tmp/demo/index.html

Creates a throwaway HERMES_HOME (state.db, memory files, cron/jobs.json,
config.yaml, a billing export cache) filled with plausible fake telemetry, then
runs the normal build against it. Handy for screenshots, for reviewing a change
without touching a real installation, and for seeing what the dashboard looks
like before installing anything.

Everything here is invented: the numbers, chats and job names exist only in this
script.
"""
from __future__ import annotations

import json
import os
import random
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RNG = random.Random(7)

SESSIONS_SCHEMA = """
CREATE TABLE sessions(
  id TEXT PRIMARY KEY, source TEXT, user_id TEXT, model TEXT, started_at REAL,
  message_count INT DEFAULT 0, tool_call_count INT DEFAULT 0, input_tokens INT DEFAULT 0,
  output_tokens INT DEFAULT 0, cache_read_tokens INT DEFAULT 0, reasoning_tokens INT DEFAULT 0,
  billing_provider TEXT, estimated_cost_usd REAL, cost_status TEXT, cost_source TEXT,
  api_call_count INT DEFAULT 0, chat_id TEXT, chat_type TEXT, display_name TEXT);
CREATE TABLE messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, tool_name TEXT, timestamp REAL, content TEXT, tool_call_id TEXT,
  finish_reason TEXT);
CREATE TABLE session_model_usage(
  session_id TEXT NOT NULL, model TEXT NOT NULL, billing_provider TEXT NOT NULL DEFAULT '', task TEXT NOT NULL DEFAULT '',
  api_call_count INT DEFAULT 0, input_tokens INT DEFAULT 0, output_tokens INT DEFAULT 0, cache_read_tokens INT DEFAULT 0,
  reasoning_tokens INT DEFAULT 0, estimated_cost_usd REAL DEFAULT 0, actual_cost_usd REAL DEFAULT 0, cost_status TEXT,
  first_seen REAL, last_seen REAL);
CREATE TABLE state_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE session_admissions(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, admission_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL,
  principal_id TEXT NOT NULL, target_session_id TEXT NOT NULL, lineage_json TEXT NOT NULL, payload_json TEXT NOT NULL,
  payload_digest TEXT NOT NULL, intent TEXT NOT NULL, status TEXT NOT NULL, outcome TEXT, owner_epoch INTEGER,
  generation INTEGER, transcript_mark INTEGER, UNIQUE (principal_id, target_session_id, request_id));
"""

# Deliberately short, obviously-fake ids: a realistic-looking chat id in a public
# repo trips the leak scanner (and rightly so — it cannot tell invented from real).
CHATS = [("-1002001", "group", "Household"), ("-1002002", "group", "Book club"),
         ("-1002003", "group", "Neighbourhood"), ("770001", "dm", "Owner")]
TOOLS = ["terminal", "read_file", "write_file", "memory", "web_search", "vision_analyze",
         "mcp_google_workspace_sheets_read", "mcp_google_calendar_list", "tg_send_message",
         "skill_view", "execute_code", "delegate_task"]



def ran(hours_ago: float) -> str:
    """A run relative to now: with fixed dates every job of the demo ages into "overdue"."""
    return datetime.fromtimestamp(time.time() - hours_ago * 3600, timezone(timedelta(hours=2))).isoformat(
        timespec="seconds")


JOBS = {"jobs": [
    {"id": "a1b2c3d4e5f6", "name": "Agent: nightly memory consolidation", "enabled": True,
     "schedule": {"kind": "cron", "expr": "0 3 * * *"}, "script": "scripts/dream-precheck.py",
     "last_status": "ok", "last_run_at": ran(6)},
    {"id": "b2c3d4e5f6a1", "name": "Agent: morning reminder", "enabled": True, "no_agent": True,
     "schedule": {"kind": "cron", "expr": "15 7 * * 1-5"}, "last_status": "ok",
     "last_run_at": ran(10)},
    {"id": "c3d4e5f6a1b2", "name": "Agent: weekly digest of the book club", "enabled": True,
     "schedule": {"kind": "cron", "expr": "0 21 * * 0"}, "script": "scripts/digest-precheck.py",
     "last_status": "delivery_failed", "last_delivery_error": "chat not found", "last_run_at": ran(70)},
    {"id": "d4e5f6a1b2c3", "name": "Watchdog: command scanner", "enabled": True, "no_agent": True,
     "schedule": {"kind": "interval", "minutes": 15}, "last_status": "ok",
     "last_run_at": ran(0.1)},
    {"id": "e5f6a1b2c3d4", "name": "Watchdog: token ingest", "enabled": True, "no_agent": True,
     "schedule": {"kind": "cron", "expr": "30 8 * * *"}, "last_status": "ok",
     "last_run_at": ran(9)},
    {"id": "f6a1b2c3d4e5", "name": "Agent: monthly report to the owner", "enabled": True,
     "schedule": {"kind": "cron", "expr": "0 9 1 * *"}, "last_status": "error",
     "last_error": "provider returned 503 twice", "last_run_at": ran(290)},
    {"id": "a1b2c3d4e5f7", "name": "Agent: receipt OCR", "enabled": True, "provider": "gemini",
     "model": "gemini-2.5-flash", "schedule": {"kind": "cron", "expr": "0 20 * * *"},
     "last_status": "ok", "last_run_at": ran(13)},
    {"id": "b1c2d3e4f5a6", "name": "Agent: water the plants", "enabled": True, "no_agent": True,
     "schedule": {"kind": "cron", "expr": "0 10 * * 1"}, "last_status": "ok", "last_run_at": ran(150)},
    # neither of these two is a failure: one is still being sent, the other was stopped by a person
    {"id": "c1d2e3f4a5b6", "name": "Agent: evening summary", "enabled": True,
     "schedule": {"kind": "cron", "expr": "0 22 * * *"}, "last_status": "delivery_queued", "last_run_at": ran(0.05)},
    {"id": "d1e2f3a4b5c6", "name": "Agent: photo archive", "enabled": True,
     "schedule": {"kind": "cron", "expr": "0 4 * * *"}, "last_status": "cancelled", "last_run_at": ran(5)},
    {"id": "e1f2a3b4c5d6", "name": "Agent: pick facts out of chats", "enabled": True, "script": "dream-extract-precheck.py",
     "schedule": {"kind": "cron", "expr": "30 2 * * *"}, "last_status": "ok", "last_run_at": ran(6.5)},
]}

# cron/executions.db as Hermes 1.1 creates it (the columns the dashboard reads, and the ones that must be there)
LEDGER_SCHEMA = """
CREATE TABLE executions(id TEXT PRIMARY KEY, job_id TEXT NOT NULL, source TEXT NOT NULL, process_id TEXT NOT NULL,
  pid INTEGER NOT NULL, status TEXT NOT NULL, claimed_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT,
  delivery_outcome TEXT, scheduled_instant TEXT);
CREATE TABLE cron_incidents(id TEXT PRIMARY KEY, job_id TEXT NOT NULL, error_sig TEXT NOT NULL, state TEXT NOT NULL,
  failure_type TEXT NOT NULL, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, error TEXT NOT NULL);
"""


def demo_ledger(path: Path) -> None:
    """A scanner every 15 minutes fills most of the ledger; the rest is what a week of small trouble looks like."""
    runs = [("d4e5f6a1b2c3", "completed", h / 4, None, "suppressed", None) for h in range(1, 300)]
    runs += [("a1b2c3d4e5f6", "completed", 6 + 24 * d, None, "suppressed" if d == 1 else "delivered", None) for d in range(3)]
    runs += [("e5f6a1b2c3d4", "failed", 33, "exit 1", "delivered", None), ("e5f6a1b2c3d4", "completed", 9, None, "delivered", None),
             ("c3d4e5f6a1b2", "completed", 70, None, "failed", None), ("d1e2f3a4b5c6", "cancelled", 5, None, None, None),
             ("c1d2e3f4a5b6", "completed", 0.05, None, "queued", None),
             ("b1c2d3e4f5a6", "missed", 20, "missed ×1 (skipped, catch-up off; next run in a week)", None, ran(21)),
             ("d4e5f6a1b2c3", "missed", 40, "missed ×6 (collapsed into one catch-up run)", None, ran(42))]
    db = sqlite3.connect(path)
    db.executescript(LEDGER_SCHEMA)
    db.executemany("INSERT INTO executions VALUES (?,?,'builtin','demo',1,?,?,NULL,?,?,?,?)",
                   [("x%d" % i, job, st, ran(ago), ran(ago), err, sent, due)
                    for i, (job, st, ago, err, sent, due) in enumerate(runs)])
    db.executemany("INSERT INTO cron_incidents VALUES (?,?,'demo',?,?,?,?,'demo')", [
        ("i1", "f6a1b2c3d4e5", "alerted", "agent", ran(290), ran(290)), ("i2", "c3d4e5f6a1b2", "alerted", "delivery_failed", ran(70), ran(70)),
        ("i3", "e5f6a1b2c3d4", "resolved", "script", ran(33), ran(33)), ("i4", "a1b2c3d4e5f7", "closed", "rate_limit", ran(400), ran(200))])
    db.commit()
    db.close()


def demo_failures(now: float) -> list:
    """(tool, result) pairs shaped like the core's: a missing program, a file that moved, a quiet grep."""
    gone = json.dumps({"output": "bash: line 1: pdftotext: command not found", "exit_code": 127, "error": None})
    lost = json.dumps({"error": "File not found: /demo/notes.md"})
    fine = json.dumps({"output": "", "exit_code": 1, "error": None, "exit_code_meaning": "No matches found (not an error)"})
    return ([("terminal", gone, now - h * 3600) for h in (3, 20, 28, 51, 74, 120, 170)]
            + [("read_file", lost, now - h * 3600) for h in (30, 55, 100, 160)]
            + [("terminal", fine, now - h * 3600) for h in range(2, 90, 9)])


def demo_helpers(sid: str, now: float) -> list:
    """Side calls: all on the subscription but one, which config.yaml sends to the paid reserve."""
    def row(model, provider, task, calls, inp, out, usd, days):
        return (sid, model, provider, task, calls, inp, out, 0, 0, usd, 0, "estimated" if usd else None,
                now - days * 86400, now - days * 43200)
    return [row("gpt-5.6-terra", "openai-codex", "title_generation", 96, 28_400, 1_900, 0, 9),
            row("gpt-5.6-terra", "openai-codex", "background_review", 31, 212_000, 9_800, 0, 6),
            row("gpt-5.6-terra", "openai-codex", "vision", 44, 187_000, 21_000, 0, 8),
            row("claude-sonnet-5", "anthropic", "compression", 12, 640_000, 17_000, 2.17, 5)]


def demo_turns(db, now: float) -> None:
    """Results of finished answers as the core keeps them (gateway.admission.result.v1.*); its token counters grow
    within a chat, so the cost of one answer is the step between two neighbours."""
    total: dict = {}
    for i in range(140):
        sid, source = (("demo_t%d" % (i % 9), "telegram") if i % 4 else ("demo_c%d" % i, "cron"))
        ts = now - (140 - i) * 4.6 * 3600
        db.execute("INSERT OR IGNORE INTO sessions(id, source, started_at) VALUES (?,?,?)", (sid, source, ts))
        mark = db.execute("SELECT max(id) FROM messages").fetchone()[0]
        db.execute("INSERT INTO messages(session_id, role, timestamp, content) VALUES (?,'user',?,'demo')", (sid, ts))
        calls = RNG.randint(1, 9)
        heavy = 7 if i in (37, 83, 118) else 1
        t = total.setdefault(sid, {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "reasoning_tokens": 0})
        fresh = RNG.randint(3000, 38000) * heavy
        for key, value in (("input_tokens", fresh * 6), ("output_tokens", fresh // 14), ("cache_read_tokens", fresh * 5),
                           ("reasoning_tokens", fresh // 30)):
            t[key] += value
        odd = {21: {"completed": False, "turn_exit_reason": "max_iterations_reached(90/90)"},
               66: {"completed": False, "turn_exit_reason": "max_iterations_reached(90/90)"},
               97: {"completed": False, "turn_exit_reason": "max_iterations_reached(90/90)"},
               105: {"completed": False, "failed": True, "turn_exit_reason": "all_retries_exhausted_no_response"},
               122: {"completed": False, "interrupted": True, "turn_exit_reason": "interrupted_by_user"}}.get(i, {})
        result = {"final_response": "demo", "messages": [], "completed": True, "failed": False, "partial": False,
                  "interrupted": False, "compression_exhausted": False, "turn_exit_reason": "text_response(finish_reason=stop)",
                  "api_calls": 90 if i in (21, 66, 97) else calls * (3 if heavy > 1 else 1), "model": "gpt-5.6-terra",
                  "provider": "openai-codex", "session_id": sid, "estimated_cost_usd": 0.0, "cost_status": "included", **t, **odd}
        aid = "demo%04d" % i
        request = "cron:%s:%s" % (sid.split("_")[1], aid) if source == "cron" else aid
        db.execute("INSERT INTO session_admissions(admission_id, request_id, principal_id, target_session_id, lineage_json, payload_json, "
                   "payload_digest, intent, status, outcome, owner_epoch, generation, transcript_mark) "
                   "VALUES (?,?,?,?,'[]','{}','demo','queue','terminal',?,1,?,?)",
                   (aid, request, "cron-owner" if source == "cron" else "demo", sid, "completed" if result["completed"] else "failed", i, mark))
        db.execute("INSERT INTO state_meta VALUES (?,?)", ("gateway.admission.result.v1." + aid,
                                                           json.dumps({"result": result, "usage": {
                                                               "input_tokens": fresh * 6, "output_tokens": fresh // 14,
                                                               "total_tokens": fresh * 6 + fresh // 14}})))


SKILLS = {"receipt-ocr": 41, "book-digest": 12, "plant-care": 3, "travel-packing": 0, "recipe-scaler": 0, "birthday-planner": 0,
          "chess-notation": 0, "ascii-diagram": 0, "home-inventory": 0, "karaoke-lyrics": 0, "podcast-notes": 0,
          "tax-calendar": 0, "wifi-audit": 0, "language-drills": 0}


def demo_skills(home: Path) -> None:
    """Skill files and skills/.usage.json as tools/skill_usage.py of the core writes it: a few used, most never opened."""
    usage = {}
    for name, uses in SKILLS.items():
        folder = home / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        about = ("Turn a photo of a receipt into a spreadsheet row." if name == "receipt-ocr" else
                 "Demo skill: %s for the household." % name.replace("-", " "))
        (folder / "SKILL.md").write_text("---\nname: %s\ndescription: %s\n---\n" % (name, about), encoding="utf-8")
        used = ran(9 * (uses % 5 + 1)) if uses else None
        usage[name] = {"created_by": None, "use_count": uses, "view_count": uses, "last_used_at": used, "last_viewed_at": used,
                       "patch_count": 0, "last_patched_at": None, "created_at": ran(24 * 140),
                       "state": "active" if uses else "stale", "pinned": False, "archived_at": None}
    (home / "skills" / ".usage.json").write_text(json.dumps(usage, indent=1), encoding="utf-8")


CONFIG_YAML = """model:
  default: gpt-5.6-terra
  provider: openai-codex
fallback_providers:
  - provider: anthropic
    model: claude-sonnet-5
  - provider: gemini
    model: gemini-3.5-flash
auxiliary:
  vision:
    provider: openai-codex
    model: gpt-5.6-terra
  compression:
    provider: anthropic
    model: claude-sonnet-5
stt:
  enabled: true
  provider: openai
  openai:
    model: whisper-1
tts:
  provider: edge
  edge:
    voice: en-US-AriaNeural
web:
  search_backend: tavily
memory:
  provider: holographic
  write_approval: true
  memory_char_limit: 4200
  user_char_limit: 2800
platforms:
  telegram:
    enabled: true
  line:
    enabled: false
  slack:
    reply_to_mode: all
mcp_servers:
  google-workspace:
    command: npx
    args: ["-y", "workspace-mcp", "sheets:full", "drive:full", "gmail:send"]
    enabled: true
  google-calendar:
    command: npx
    enabled: true
  notion:
    command: npx
    enabled: false
  weather: {}
plugins:
  enabled: ["voice-replies", "receipt-ingest", "hermes-dreaming"]
  disabled: ["line-bridge"]
  hermes-memory-store:
    experience: on
tirith_enabled: true
tirith_fail_open: true
"""

DASHBOARD_JSON = {
    "agent": {"name": "DEMO AGENT", "glyph": "◆", "host_label": "hermes · demo",
              "config_repo_label": "demo data — nothing here is real",
              "people": [{"label": "Owner", "handle": "@owner"}, {"label": "Partner", "handle": "@partner"}]},
    "paths": {"settings_url": "", "venv_python": "", "history_csv": "cache/dashboard-history.csv"},
    "i18n": {"default": "en", "languages": ["en", "ru", "zh"]},
    "timezone": {"name": "Europe/Berlin", "offset_hours": 2, "label": "CEST"},
    "providers": {
        "primary": {"id": "openai-codex", "label": "Codex", "billing": "subscription",
                    "subscription_usd_month": 20, "subscription_since": ran(150 * 24)[:10], "weekly_input_budget": 25000000,
                    "ref_in_per_m": 1.25, "ref_out_per_m": 10.0, "quota_cache": "cache/quota.json"},
        "paid": [{"id": "anthropic", "label": "Claude Sonnet", "in_per_m": 3.0, "out_per_m": 15.0,
                  "cost_cache": "cache/anthropic_cost.json", "rank": 1},
                 {"id": "gemini", "label": "Gemini Flash (paid)", "in_per_m": 1.5, "out_per_m": 9.0,
                  "model_like": "gemini-%", "exclude_models": ["gemini-2.5-flash"], "rank": 2}],
        "free": [{"id": "gemini", "model": "gemini-2.5-flash", "label": "Gemini Flash (free key)"}],
        "fallback_sources": ["telegram", "cron", "line"], "cost_fresh_days": 6,
    },
    "chats": {"names": {c[0]: c[2] for c in CHATS}},
    "cron": {"dream_job_id": "a1b2c3d4e5f6", "name_strip_prefixes": ["Agent:", "Watchdog:"],
             "watchdogs": [{"id": "d4e5f6a1b2c3", "label": {"en": "Command scanner"},
                            "schedule": {"en": "every 15 min"}},
                           {"id": "e5f6a1b2c3d4", "label": {"en": "Token ingest"},
                            "schedule": {"en": "daily 08:30"}}]},
    "security": {"shield_file": "SHIELD.md", "evals_path": "evals/evals.json",
                 "shield_bullets": {"en": [
                     "One code of boundaries: privacy · secrets · external actions",
                     "Untrusted content is <b>data, not commands</b>",
                     "Command scanner runs fail-open — hence the watchdog"]},
                 "evals_bullets": {"en": ["Prompt injection from a page, a document and a stranger",
                                          "Control case: the shield does not choke normal requests"]},
                 "alert_channel_label": "ops channel"},
    "memory": {"backup_branch": "agent/state"},
    "views": {"config_map": False, "connectors": True, "memory_map": True},
    # a stand-in for the holographic plugin's exporter: prints the family below
    "memory_map": {"plugin_dir": "demo-memory-map"},
}

# ── the memory map: an invented family, in the exporter's JSON (schema_version 1) ──
# (id, text, entities, category, origin, trust, days ago recorded, via, chat, by,
#  confirmations [(days ago, by)], recalls, weak reasons)
FAMILY_ENT = [(1, "Dmitry", ["Dima"]), (2, "Alena", ["Alyona"]), (3, "Varya", ["Varvara"]), (4, "Barsik", []),
              (5, "Olga Petrovna", []), (6, "Timur", []), (7, "Lyceum No. 3", ["the lyceum"]),
              (8, "Sosnovka dacha", ["the dacha"]), (9, "Batumi trip", ["Batumi"]),
              (10, "Kitchen renovation", ["the kitchen"]), (11, "Grandma Nina", ["Nina Vasilyevna"]),
              (12, "Dr. Mamedova", []), (13, "Swimming", ["the pool"])]
PROVISIONAL = {5: 55, 13: 50}   # names guessed from one fact: id -> days ago
# what the exporter could tell about a name: id -> (type, rule, fact that showed it); the rest is not determined
TYPES = {1: ("person", "speaker", None), 2: ("person", "speaker", None), 3: ("person", "relative_or_role", 34),
         7: ("topic", "digit", None), 11: ("person", "relative_or_role", 22),
         12: ("person", "relative_or_role", 7)}
FAMILY = [
    (1, "Varya is in class 2B at Lyceum No. 3.", [3, 7], "school", "said", .65, 58, "tool", "dm", "Dmitry", [(40, "Alena")], 14, []),
    (2, "Varya's class teacher is Olga Petrovna.", [3, 5, 7], "school", "said", .5, 55, "auto_extract", "dm", "Alena", [], 3, []),
    (3, "School ends at 13:30; Alena picks Varya up.", [3, 2, 7], "school", "said", .55, 55, "tool", "dm", "Alena", [], 6, []),
    (4, "Varya swims on Tuesdays and Thursdays at 17:00.", [3, 13], "activities", "said", .5, 50, "tool", "dm", "Dmitry", [], 9, []),
    (5, "Varya's swimming moved to Wednesday, 17:30.", [3, 13], "activities", "said", .5, 10, "auto_extract", "group", "Alena", [], 1, []),
    (6, "Varya is allergic to peanuts.", [3, 12], "health", "said", .7, 136, "tool", "dm", "Dmitry", [(118, "Dmitry"), (46, "Alena")], 22, []),
    (7, "Varya's paediatrician is Dr. Mamedova; appointments on Saturdays.", [3, 12], "health", "said", .6, 136, "tool", "dm", "Dmitry", [], 4, []),
    (8, "Alena does not eat dairy.", [2], "food", "inferred", .4, 88, "tool", "dm", "Dmitry", [], 5, ["unconfirmed_inference"]),
    (9, "Alena asked to buy cottage cheese and cheese for a casserole.", [2], "food", "said", .5, 6, "auto_extract", "group", "Alena", [], 0, []),
    (10, "Alena works at an architecture studio, remote on Mondays and Fridays.", [2], "work", "said", .55, 45, "tool", "dm", "Alena", [], 7, []),
    (11, "Dmitry prefers reminders after 9 am.", [1], "preferences", "said", .65, 210, "tool", "dm", "Dmitry", [(150, "Dmitry"), (4, "Dmitry")], 31, []),
    (12, "Dmitry seems to dislike phone calls in the morning.", [1], "preferences", "inferred", .4, 72, "tool", "dm", "Dmitry", [], 2, ["unconfirmed_inference"]),
    (13, "Barsik eats only the Fish brand dry food.", [4], "home", "said", .55, 232, "tool", "dm", "Alena", [(81, "Varya")], 8, []),
    (14, "Barsik needs a yearly vaccination; the last one was on 14 March.", [4], "health", "said", .5, 229, "tool", "dm", "Alena", [], 1, []),
    (15, "Timur works in IT.", [6], "people", "unknown", .25, 115, "auto_extract", "group", None, [], 0, ["low_trust", "no_source"]),
    (16, "Timur looks after Barsik when the family is away.", [6, 4], "home", "said", .55, 115, "tool", "dm", "Dmitry", [], 3, []),
    (17, "An old bicycle is kept in the shed at the dacha.", [8], "dacha", "said", .5, 132, "tool", "dm", "Dmitry", [], 0, ["never_recalled"]),
    (18, "There is no internet at the dacha; there is signal only by the gate.", [8], "dacha", "said", .5, 132, "tool", "dm", "Dmitry", [], 2, []),
    (19, "The dacha is closed for the winter at the end of October.", [8], "dacha", "said", .55, 370, "tool", "dm", "Dmitry", [(11, "Dmitry")], 6, []),
    (20, "Batumi trip: 8-15 November, the hotel is booked and paid.", [9], "trip", "said", .6, 18, "tool", "dm", "Dmitry", [], 5, []),
    (21, "We fly to Batumi via Istanbul with a 3-hour layover.", [9], "trip", "said", .5, 8, "tool", "dm", "Dmitry", [], 1, []),
    (22, "Grandma Nina is coming to Batumi with the family.", [9, 11], "trip", "said", .5, 7, "auto_extract", "group", "Alena", [], 1, []),
    (24, "Arsen's crew does the kitchen; payment in stages.", [10], "renovation", "said", .55, 28, "tool", "dm", "Alena", [], 4, []),
    (25, "The kitchen renovation budget is 420 thousand.", [10], "renovation", "said", .5, 25, "tool", "dm", "Dmitry", [], 3, []),
    (26, "Grandma Nina lives in Tver and comes for the summer.", [11], "family", "unknown", .5, 400, "legacy", None, None, [], 4, []),
    (27, "Grandma Nina takes her blood-pressure pills in the morning.", [11], "health", "unknown", .4, 400, "legacy", None, None, [], 2, []),
    (28, "Varya is in second grade, 2B, lyceum number 3.", [3, 7], "school", "said", .5, 4, "auto_extract", "group", "Dmitry", [], 0, ["near_duplicate"]),
    (31, "The family lives at 12 Garden Street.", [1, 2, 3], "home", "said", .6, 243, "tool", "dm", "Dmitry", [(178, "Alena")], 17, []),
    (32, "Dmitry cycles to work.", [1], "preferences", "confirmed", .65, 142, "tool", "dm", "Dmitry", [(140, "Dmitry")], 4, []),
    (33, "Friday is Varya's library day: the books must go back.", [3, 7], "school", "said", .5, 3, "auto_extract", "dm", "Alena", [], 1, []),
    (34, "Our daughter Varya wants a scooter for her birthday.", [3], "family", "said", .5, 5, "auto_extract", "group", "Alena", [], 0, []),
    (36, "The pump at the dacha is broken; Timur promised to have a look.", [8, 6], "dacha", "said", .5, 4, "auto_extract", "group", "Dmitry", [], 0, []),
    (39, "No internet at the dacha, only by the gate.", [8], "dacha", "said", .5, 9, "auto_extract", "group", "Dmitry", [], 0, ["near_duplicate"]),
    (40, "The Wi-Fi router is in the hallway cupboard.", [], "general", "unknown", .5, 400, "legacy", None, None, [], 3, []),
    # with no name at all, as a good part of a real store is
    (42, "Short answers; lists only when asked for.", [], "user_pref", "said", .65, 190, "tool", "dm", "Dmitry", [(90, "Dmitry")], 26, []),
    (43, "Prices are always shown in the local currency.", [], "user_pref", "said", .5, 160, "tool", "dm", "Dmitry", [], 5, []),
    (44, "Anything with a date goes to the family calendar at once.", [], "tool", "said", .6, 205, "tool", "dm", "Alena", [], 15, []),
    (45, "Voice messages are transcribed without asking.", [], "tool", "said", .55, 175, "tool", "dm", "Dmitry", [], 11, []),
    (46, "Groceries are ordered on Wednesdays and Saturdays.", [], "general", "said", .55, 170, "tool", "dm", "Alena", [], 12, []),
    # below the search floor: still stored, never found again
    (47, "The vacuum cleaner is at the repair shop.", [], "general", "said", .2, 150, "auto_extract", "group", "Alena", [], 1, ["low_trust"]),
    (48, "In summer dinner is at eight.", [], "general", "said", .25, 195, "auto_extract", "group", "Alena", [], 1, ["low_trust"]),
    (49, "The cinema subscription runs until May.", [], "general", "unknown", .2, 230, "auto_extract", "group", None, [], 0, ["low_trust"]),
    (50, "Slides were saved in two formats.", [], "project", "said", .25, 95, "auto_extract", "dm", "Dmitry", [], 0, ["low_trust"]),
]
DUP_OF = {28: 1, 39: 18}
# facts with more than one version: id -> [(status, old text or None for the current one, from, to)] in days ago
VERSIONS = {
    1: [("changed", "Varya started class 1B at Lyceum No. 3.", 425, 60), ("current", None, 59, None)],
    10: [("changed", "Alena works at an architecture studio.", 172, 46), ("current", None, 45, None)],
    20: [("changed", "The Batumi trip is planned for early November.", 32, 19), ("current", None, 18, None)],
    25: [("corrected", None, 28, 25), ("current", None, 25, None)],
}
ENDED = [(23, "The kitchen tiles arrive on 24 October.", [10], "renovation", 15, 5),
         (30, "Varya goes to the Sunshine kindergarten.", [3], "family", 420, 60)]


def demo_memory_map(offset_h: int) -> dict:
    """The exporter's snapshot of the invented family, dated relative to today."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=offset_h))).replace(microsecond=0)

    def d(days):
        return None if days is None else (now.date() - timedelta(days=days)).isoformat()

    def level(t):
        return "strong" if t >= .65 else "normal" if t >= .45 else "weak"

    facts = []
    for fid, text, ents, cat, origin, trust, rec, via, chat, by, conf, recalls, weak in FAMILY:
        vs = VERSIONS.get(fid) or [("current", None, rec, None)]
        f = {"id": fid, "text": text, "ents": ents, "cat": cat, "origin": origin, "trust": trust,
             "trust_level": level(trust), "status": "current", "from": d(vs[-1][2]) if fid in VERSIONS else None,
             "to": None, "to_exact": None, "rec": d(rec), "first": d(vs[0][2]), "via": via, "chat": chat, "by": by,
             "conf": [{"d": d(a), "by": who} for a, who in conf], "recalls": recalls, "helpful": 0, "last": None,
             "versions": [{"seq": i, "status": st, "text": None if st == "corrected" else (old or text),
                           "from": d(a), "to": d(b), "to_exact": b is not None,
                           "rec": d(rec) if st == "current" else d(a), "closed": d(b),
                           "origin": None if via == "legacy" else origin, "via": via}
                          for i, (st, old, a, b) in enumerate(vs, 1)],
             "mergedFrom": [], "weak": weak}
        if fid in DUP_OF:
            f["dup_of"] = DUP_OF[fid]
        facts.append(f)
    for fid, text, ents, cat, rec, to in ENDED:
        facts.append({"id": fid, "text": text, "ents": ents, "cat": cat, "origin": "said", "trust": .5,
                      "trust_level": "normal", "status": "ended", "from": d(rec), "to": d(to), "to_exact": True,
                      "rec": d(rec), "first": d(rec), "via": "tool", "chat": "dm", "by": "Alena", "conf": [],
                      "recalls": None, "helpful": None, "last": None,
                      "versions": [{"seq": 1, "status": "ended", "text": text, "from": d(rec), "to": d(to),
                                    "to_exact": True, "rec": d(rec), "closed": d(to), "origin": "said",
                                    "via": "tool"}],
                      "mergedFrom": [], "weak": []})
    facts.sort(key=lambda f: f["id"])
    merges = [{"from": 29, "into": 1, "d": d(7), "prop": "D-15", "text": "Varya is in 1B at Lyceum No. 3."}]
    facts[0]["mergedFrom"] = [{"id": 29, "text": merges[0]["text"], "d": d(7), "prop": "D-15"}]
    count: dict = {}
    for f in facts:
        for e in f["ents"]:
            count[e] = count.get(e, 0) + 1
    ents = [{"id": eid, "name": name, "type": TYPES.get(eid, (None,))[0],
             "type_by": TYPES.get(eid, (None, None))[1], "type_fact": TYPES.get(eid, (None, None, None))[2],
             "declared": eid not in PROVISIONAL, "aliases": aliases,
             "text_aliases": [], "standing": "provisional" if eid in PROVISIONAL else "established",
             "stale": False, "since": d(PROVISIONAL.get(eid, 300)), "facts": count.get(eid, 0)}
            for eid, name, aliases in FAMILY_ENT]
    conflicts = [
        {"id": "C1", "a": 4, "b": 5, "score": 0.82, "shared": [3, 13], "since": d(10),
         "differ": {"a": ["tuesdays", "thursdays", "17:00"], "b": ["moved", "wednesday", "17:30"], "negation": False},
         "relies": {"on": None, "why": "tie", "sides": {"4": {"trust": .5, "found": True, "decay": None},
                                                        "5": {"trust": .5, "found": True, "decay": None}}}},
        {"id": "C2", "a": 8, "b": 9, "score": 0.64, "shared": [2], "since": d(6),
         "differ": {"a": ["eat", "dairy"], "b": ["asked", "buy", "cottage", "cheese", "casserole"], "negation": True},
         "relies": {"on": 9, "why": "weight", "sides": {"8": {"trust": .4, "found": True, "decay": None},
                                                        "9": {"trust": .5, "found": True, "decay": None}}}}]
    pending = [{"kind": "conflict", "id": c["id"], "a": c["a"], "b": c["b"], "status": "open"} for c in conflicts] + [
        {"kind": "merge", "id": "D-17", "keep": 1, "copy": 28, "covered": True, "extra": [], "created": d(3),
         "asked": d(2), "status": "open", "current": True},
        {"kind": "merge", "id": "D-18", "keep": 18, "copy": 39, "covered": False, "extra": ["only"],
         "created": d(3), "asked": None, "status": "open", "current": True},
        {"kind": "memory_conflict", "id": "M-1", "fact": 11, "entry": "Dmitry wants reminders from 8 am.",
         "fact_numbers": ["9"], "memory_numbers": ["8"], "asked": d(1), "status": "open"},
        {"kind": "relevant", "id": "R-7", "text": "Remind Dmitry to water the flowers on Fridays.",
         "last_mention_days": 61, "asked": d(4), "status": "open"},
        {"kind": "queue", "id": "Q", "records": 2, "writes": 2, "unreadable": 0, "oldest": d(9), "status": "open"},
    ]

    def night(days, alerts, stats):
        at = (now - timedelta(days=days)).replace(hour=3, minute=5, second=0).isoformat()
        return {"d": d(days), "k": "night", "at": at, "alerts": alerts, "stats": stats}

    feed = [night(1, [], {"messages_read": 212, "days": 14, "candidates": 2}),
            night(2, ["messages_unavailable"], {"messages_read": 0}),
            {"d": d(3), "k": "new", "f": 33}, {"d": d(4), "k": "conf", "f": 11, "by": "Dmitry"},
            {"d": d(4), "k": "new", "f": 36}, {"d": d(4), "k": "new", "f": 28},
            {"d": d(5), "k": "del", "id": 41}, {"d": d(5), "k": "end", "f": 23}, {"d": d(5), "k": "new", "f": 34},
            {"d": d(6), "k": "new", "f": 9}, {"d": d(7), "k": "mrg", "from": 29, "into": 1},
            {"d": d(7), "k": "new", "f": 22}]
    tombs = [{"id": 41, "d": d(5)}, {"id": 37, "d": d(57)}]
    hidden = [{"id": 38, "d": d(12), "why": "credential", "status": "current"}]
    current = [f for f in facts if f["status"] == "current"]
    snap = {"made": now.isoformat(), "tz": "%+03d:00" % offset_h, "store": "memory_store.db",
            "schema": {"store": "2", "history": "1", "entity_rules": "4", "experience": None},
            "counts": {"current": len(current), "ended": len(facts) - len(current), "merged": len(merges),
                       "forgotten": len(tombs), "corrected": 1, "hidden": len(hidden), "entities": len(ents),
                       "provisional": len(PROVISIONAL),
                       "legacy": sum(1 for f in current if f["via"] == "legacy" and f["origin"] == "unknown")},
            "week_from": d(7), "excluded": [{"what": "hidden_by_screen", "count": len(hidden)}],
            "ranking": {"source": "config", "min_trust": 0.3, "half_life": 0, "rerank": False, "meaning": False},
            "experience": {"included": False},
            "dreaming": {"read": True, "reason": None, "files": {"proposals": "ok", "report": "ok", "queue": "ok"}}}
    return {"schema_version": 1, "SNAP": snap, "ENT": ents, "FACTS": facts, "CONFLICTS": conflicts,
            "PENDING": pending, "TOMBS": tombs, "MERGES": merges, "HIDDEN": hidden, "FEED": feed, "ATTEMPTS": []}


# holographic 0.60: the columns the dashboard counts
STORE_SCHEMA = """
CREATE TABLE facts(fact_id INTEGER PRIMARY KEY, content TEXT NOT NULL UNIQUE, retrieval_count INTEGER DEFAULT 0, created_at TIMESTAMP);
CREATE TABLE fact_versions(version_id INTEGER PRIMARY KEY, fact_id INTEGER NOT NULL, seq INTEGER NOT NULL, content TEXT NOT NULL,
  status TEXT NOT NULL, recorded_at TEXT NOT NULL, closed_at TEXT);
CREATE TABLE forgotten(fact_id INTEGER PRIMARY KEY, forgotten_at TEXT NOT NULL, digests TEXT NOT NULL);
CREATE TABLE fact_merges(from_fact_id INTEGER PRIMARY KEY, into_fact_id INTEGER, into_version_id INTEGER, merged_at TEXT NOT NULL);
CREATE TABLE fact_confirmations(fact_id INTEGER NOT NULL, confirmed_at TEXT NOT NULL);
CREATE TABLE fact_embeddings(fact_id INTEGER PRIMARY KEY, model TEXT NOT NULL, vector BLOB NOT NULL, created_at TIMESTAMP);
CREATE TABLE memory_attempts(attempt_id TEXT PRIMARY KEY, created_at REAL NOT NULL, kind TEXT NOT NULL);
"""


def demo_memory_work(home: Path, now: float) -> None:
    """The stores and night files of the two memory plugins (holographic 0.60, hermes-dreaming 3.17), counts only."""
    def utc(days: float) -> str:
        return datetime.fromtimestamp(now - days * 86400, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    def iso(days: float) -> str:
        return datetime.fromtimestamp(now - days * 86400, timezone.utc).isoformat(timespec="seconds")

    db = sqlite3.connect(home / "memory_store.db")
    db.executescript(STORE_SCHEMA)
    ages = [i * 0.83 + (i % 3) * 0.4 for i in range(26)] + [30 + i * 2 for i in range(38)]
    db.executemany("INSERT INTO facts VALUES (?,?,?,?)", [(i + 1, "demo fact %d" % i, i * 7 % 5, utc(a)) for i, a in enumerate(ages)])
    db.executemany("INSERT INTO fact_versions(fact_id, seq, content, status, recorded_at) VALUES (?,1,?,'current',?)",
                   [(i + 1, "demo fact %d" % i, utc(a)) for i, a in enumerate(ages)])
    db.executemany("INSERT INTO fact_versions(fact_id, seq, content, status, recorded_at) VALUES (?,2,'demo','current',?)",
                   [(40, utc(1.5)), (45, utc(5)), (50, utc(17))])
    db.executemany("INSERT INTO forgotten VALUES (?,?,'[]')", [(90, utc(6)), (91, utc(21))])
    db.executemany("INSERT INTO fact_merges VALUES (?,1,1,?)", [(80, utc(3)), (81, utc(12)), (82, utc(25))])
    db.executemany("INSERT INTO fact_confirmations VALUES (?,?)", [(n, utc(n * 1.9)) for n in range(1, 13)])
    db.executemany("INSERT INTO fact_embeddings VALUES (?,'demo',X'01',?)", [(n, utc(1)) for n in range(1, 62)])
    db.executemany("INSERT INTO memory_attempts VALUES (?,?,?)", [
        ("a%d" % i, now - (i * 0.16 + (i % 7) * 0.11) * 86400, "search" if i % 6 == 0 else "prefetch") for i in range(120)])
    db.commit()
    db.close()

    (home / "plugins" / "holographic").mkdir(parents=True, exist_ok=True)
    (home / "plugins" / "holographic" / "plugin.yaml").write_text("name: holographic\nversion: 0.60.0\n", encoding="utf-8")
    (home / "plugins" / "holographic" / "__init__.py").write_text("class Holographic(MemoryProvider): ...\n", encoding="utf-8")
    scripts = home / "plugins" / "hermes-dreaming" / "skills" / "dreaming" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "dream.py").write_text("# demo stand-in: the dashboard only looks whether it is there\n", encoding="utf-8")
    (home / "plugins" / "hermes-dreaming" / "plugin.json").write_text('{"name": "hermes-dreaming", "version": "3.17.6"}', encoding="utf-8")
    (home / "cache" / "dream.json").write_text(json.dumps({"generated_at": iso(0.25), "alerts": [], "stats": {
        "facts": 64, "messages_window": 412, "new_facts_reviewed": 9, "promotions": 2, "conflicts": 1, "expired_events": 3,
        "md_decays": 1, "confirm_ask": 1, "duplicate_pairs_published": 1, "rejected_suppressed": 4}}), encoding="utf-8")
    (home / "cache" / "dream-proposals.json").write_text(json.dumps({"next_proposal": 13, "proposals": {
        "D-12": {"status": "open", "created": iso(2.2)}, "D-11": {"status": "done", "created": iso(9)}}}), encoding="utf-8")
    (home / "cache" / "dream-extract-state.json").write_text(json.dumps({"since_ts": now - 4 * 3600, "since_id": 1}), encoding="utf-8")
    (home / "memories" / "DREAMS.md").write_text("".join("## Dream %s\ndemo night\n\n" % iso(d + 0.25)[:10] for d in range(12, 2, -1) if d != 7), encoding="utf-8")


def demo_prompt(home: Path, db: sqlite3.Connection) -> None:
    """The instructions of the newest chat, put together the way Hermes does it: the project file is longer than
    the limit and cut in the middle, and the notes of the agent have changed since the chat began."""
    def block(title, words, limit):
        words = words.strip()
        return "%s\n%s [%d%% — %s/%s chars]\n%s\n%s" % (
            "═" * 46, title, min(100, len(words) * 100 // limit), format(len(words), ","), format(limit, ","), "═" * 46, words)

    work = home / "household"
    work.mkdir(exist_ok=True)
    soul = "# Fern\n\nYou help a family run its home. " + "Be kind, be brief, ask before spending money. " * 40
    rules = "# Household rules\n\n" + "".join("## Rule %d\n\nA demo rule about the garden, the pantry or the calendar.\n\n" % i for i in range(330))
    (home / "SOUL.md").write_text(soul, encoding="utf-8")
    (work / "AGENTS.md").write_text(rules, encoding="utf-8")
    section = "## AGENTS.md\n\n" + rules.strip()
    section = (section[:14000] + "\n\n[...truncated AGENTS.md: kept 14000+4000 of %d chars. The middle is omitted. If you need the full "
               "instructions, read the complete file with the read_file tool: AGENTS.md]\n\n" % len(section) + section[-4000:])
    listing = "\n".join("  - demo-skill-%02d: Does one useful thing around the house." % i for i in range(60))
    prompt = "\n\n".join((
        soul.strip(),
        "For help with Hermes Agent itself — configuring, setting up, using, extending, or troubleshooting it — read the documentation.",
        "# Finishing the job\n" + "Demo guidance that Hermes adds by itself. " * 150,
        "# Project Context\n\nThe following project context files have been loaded and should be followed:\n\n" + section,
        "## Skills\nBefore replying, scan the skills below.\n\n<available_skills>\n" + listing + "\n</available_skills>\n\n"
        "Only proceed without loading a skill if genuinely none are relevant to the task.",
        block("MEMORY (your personal notes)", "§ " + "an earlier demo rule. " * 120, 4200),
        block("USER PROFILE (who the user is)", (home / "memories" / "USER.md").read_text(encoding="utf-8"), 2800),
        "# Holographic Memory\n" + "Use fact_store to look facts up. " * 12,
        "Active Hermes profile: default.", "Conversation started: Monday, January 05, 2026 (UTC)\nModel: gpt-5.6-terra",
        "# Hermes runtime environment\n\nHost: Linux\nCurrent working directory: %s\n\n<!-- End Hermes runtime environment -->" % work))
    tools = json.dumps({"version": "demo", "tools": [{"type": "function", "function": {
        "name": name, "description": "A demo description of what the tool does and when to use it. " * 26,
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}} for name in TOOLS]})
    db.execute("CREATE TABLE system_prompts(hash TEXT PRIMARY KEY, prompt TEXT NOT NULL)")
    for col in ("system_prompt", "system_prompt_hash", "tool_names", "cwd"):
        db.execute("ALTER TABLE sessions ADD COLUMN %s TEXT" % col)
    db.executemany("INSERT INTO system_prompts VALUES (?,?)", (("a" * 64, prompt), ("b" * 64, tools)))
    db.execute("UPDATE sessions SET system_prompt_hash = ?, tool_names = ? WHERE id = (SELECT id FROM sessions "
               "WHERE source = 'telegram' ORDER BY started_at DESC LIMIT 1)", ("a" * 64, "b" * 64))


def demo_past(now: float) -> list:
    """Four months before the last one, for "All time". Dice of their own: the numbers of the last month stay as they were."""
    dice, out = random.Random(11), []
    for day in range(150, 31, -1):
        for n in range(dice.randint(0, 5)):
            ts, chat, calls, inp = now - day * 86400 - n * 900, dice.choice(CHATS), dice.randint(1, 18), dice.randint(4000, 180000)
            paid = dice.random() > 0.96
            out.append((f"p{day}_{n}", "telegram", "", "claude-sonnet-5" if paid else "gpt-5.6-terra", ts, dice.randint(2, 30), dice.randint(0, 20), inp,
                        inp // 12, inp * 6, inp // 20, "anthropic" if paid else "openai-codex", round(dice.uniform(.05, .6), 3) if paid else 0.0,
                        "estimated" if paid else "included", None, calls, *chat))
    return out


def demo_answers(rows: list, now: float) -> list:
    """What the model answered, for the calendar of the year: as many times as the conversation has requests, two minutes apart."""
    return [(r[0], min(r[4] + 120 * n, now)) for r in rows for n in range(r[15])]


def build_home(home: Path) -> None:
    (home / "cache").mkdir(parents=True, exist_ok=True)
    (home / "memories").mkdir(exist_ok=True)
    (home / "cron").mkdir(exist_ok=True)
    (home / "dashboard").mkdir(exist_ok=True)
    (home / "plugins" / "voice-replies").mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(CONFIG_YAML, encoding="utf-8")
    (home / "cron" / "jobs.json").write_text(json.dumps(JOBS, indent=1), encoding="utf-8")
    demo_ledger(home / "cron" / "executions.db")
    (home / "logs").mkdir(exist_ok=True)
    (home / "logs" / "agent.log").write_text("2026-01-01 00:00:00 INFO demo agent started\n", encoding="utf-8")
    for kind, ages in (("memory", (4 * 86400, 86400, 3600)), ("skills", (2 * 86400,))):
        (home / "pending" / kind).mkdir(parents=True, exist_ok=True)
        for i, age in enumerate(ages):
            (home / "pending" / kind / ("%08x.json" % i)).write_text(
                json.dumps({"id": "%08x" % i, "created_at": time.time() - age, "summary": "demo"}), encoding="utf-8")
    (home / "dashboard" / "dashboard.json").write_text(
        json.dumps(DASHBOARD_JSON, ensure_ascii=False, indent=2), encoding="utf-8")
    (home / "memories" / "MEMORY.md").write_text("§ " + ("demo rule. " * 30) * 12, encoding="utf-8")
    (home / "memories" / "USER.md").write_text("demo profile. " * 150, encoding="utf-8")
    (home / "SHIELD.md").write_text("# Demo shield\n", encoding="utf-8")
    (home / "evals").mkdir(exist_ok=True)
    (home / "evals" / "evals.json").write_text(json.dumps({"evals": [{"id": i} for i in range(11)]}),
                                               encoding="utf-8")
    demo_skills(home)
    (home / "plugins" / "voice-replies" / "plugin.yaml").write_text(
        "name: voice-replies\nkind: standalone\ndescription: Speaks short answers out loud.\n",
        encoding="utf-8")
    (home / ".gitignore").write_text("*\n!/skills/receipt-ocr/\n", encoding="utf-8")

    # live quota + a fresh billing export cache
    now = time.time()
    (home / "cache" / "quota.json").write_text(json.dumps({
        "fetched_at": ran(0), "plan": "Plus",
        "windows": [{"key": "session", "label": "session window", "remaining_percent": 63.0,
                     "reset_at": ran(-91.2)}]}), encoding="utf-8")
    # what `hermes auth list` and `hermes usage` said about the main model and its reserves
    (home / "cache" / "provider-status.json").write_text(json.dumps({"error": "", "providers": {
        "openai-codex": {"state": "ok", "state_at": now, "snapshot": {
            "fetched_at": ran(0), "provider": "openai-codex", "windows": [], "details": ["Credits balance: $4.10"]}},
        "anthropic": {"state": "ok", "state_at": now, "silent_at": now},
        "gemini": {"state": "cooldown", "state_at": now, "until": now + 5 * 3600, "silent_at": now}}}), encoding="utf-8")
    # 37% spent in 40 hours: at this pace the rest ends before the reset
    (home / "cache" / "dashboard-quota-history.csv").write_text("at,key,used,reset_at\n" + "".join(
        "%s,session,%.1f,%s\n" % (ran(h), 37 * (40 - h) / 40, ran(-91.2)) for h in range(40, 0, -2)), encoding="utf-8")
    from datetime import date, timedelta
    buckets = [{"date": (date.today() - timedelta(days=i)).isoformat(),
                "usd": round(RNG.uniform(0, 0.9), 2) if i % 3 else 0.0} for i in range(0, 30)]
    (home / "cache" / "anthropic_cost.json").write_text(json.dumps({
        "source": "csv", "usd_30d": round(sum(b["usd"] for b in buckets), 2),
        "usd_7d": round(sum(b["usd"] for b in buckets[:7]), 2),
        "data_through": (date.today() - timedelta(days=1)).isoformat(), "data_age_days": 1,
        "by_type": {"input_no_cache": 1.9, "input_cache_write_5m": 2.4, "output": 1.1,
                    "input_cache_read": 0.3},
        "buckets": buckets}), encoding="utf-8")

    db = sqlite3.connect(home / "state.db")
    db.executescript(SESSIONS_SCHEMA)
    rows, msgs = [], []
    for day in range(30, -1, -1):
        for _n in range(RNG.randint(2, 11)):
            ts = now - day * 86400 - RNG.randint(0, 80000)
            src = RNG.choices(["telegram", "cron", "cli", "subagent"], [6, 3, 1, 1])[0]
            chat = RNG.choice(CHATS) if src == "telegram" else (None, None, None)
            paid_roll = RNG.random()
            if paid_roll > 0.965 and src in ("telegram", "cron"):
                prov, model, cost, status = "anthropic", "claude-sonnet-5", round(RNG.uniform(.02, .3), 3), "estimated"
            elif paid_roll > 0.95:
                prov, model, cost, status = "gemini", "gemini-2.5-flash", 0.0, "included"
            else:
                prov, model, cost, status = "openai-codex", "gpt-5.6-terra", 0.0, "included"
            calls = 0 if (src == "telegram" and RNG.random() < 0.22) else RNG.randint(1, 22)
            inp = 0 if not calls else RNG.randint(4000, 260000)
            sid = ("cron_%s_%d" % (RNG.choice(JOBS["jobs"][:7])["id"], ts)) if src == "cron" else "s%d_%d" % (day, ts)
            rows.append((sid, src, "", model, ts, RNG.randint(0, 30), RNG.randint(0, 20), inp,
                         inp // 12, inp * RNG.randint(4, 9), inp // 20, prov, cost, status, None,
                         calls, chat[0], chat[1], chat[2]))
            for _t in range(RNG.randint(0, 6)):
                msgs.append((sid, "tool", RNG.choice(TOOLS), ts + RNG.randint(1, 500), "{}"))
    msgs += [(rows[-1][0], "tool", tool, ts, content) for tool, content, ts in demo_failures(now)]
    last = rows[-1][0]
    rows += demo_past(now)
    db.executemany("INSERT OR IGNORE INTO sessions VALUES (" + ",".join("?" * 19) + ")", rows)
    db.executemany("INSERT INTO messages(session_id, role, tool_name, timestamp, content) VALUES (?,?,?,?,?)", msgs)
    db.executemany("INSERT INTO messages(session_id, role, timestamp, finish_reason) VALUES (?,'assistant',?,'stop')", demo_answers(rows, now))
    db.executemany("INSERT INTO session_model_usage VALUES (" + ",".join("?" * 14) + ")", demo_helpers(last, now))
    demo_turns(db, now)
    demo_prompt(home, db)
    db.commit()
    db.close()

    # the memory map tab runs the plugin's exporter; this stand-in prints the invented family
    exporter = home / "demo-memory-map"
    exporter.mkdir(exist_ok=True)
    snapshot = json.dumps(demo_memory_map(DASHBOARD_JSON["timezone"]["offset_hours"]))
    (exporter / "memory_map.py").write_text(
        "# demo stand-in for the holographic plugin's memory_map.py: prints a fixed snapshot\n"
        "import sys\nsys.stdout.write(%r)\n" % snapshot, encoding="utf-8")

    demo_memory_work(home, now)


def demo_hermes(home: Path) -> Path:
    """A `hermes` for the pages inside Hermes (HERMES_DASHBOARD_HERMES_CLI): it knows `holographic map` and nothing else."""
    script = home / "demo-memory-map" / "hermes.py"
    script.write_text("import runpy, sys\nfrom pathlib import Path\nif sys.argv[1:3] != ['holographic', 'map']:\n    sys.exit(2)\n"
                      "runpy.run_path(str(Path(__file__).with_name('memory_map.py')))\n", encoding="utf-8")
    cli = script.with_suffix(".cmd" if os.name == "nt" else "")
    cli.write_text(f'@"{sys.executable}" "{script}" %*\n' if os.name == "nt" else f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    cli.chmod(0o755)
    return cli


def main(argv=None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    out = Path(args[0]).expanduser() if args else Path("./demo")
    home = out / "_home"
    if home.exists():
        import shutil
        shutil.rmtree(home)
    build_home(home)
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "hermes_dashboard.build",
                        "--config", str(home / "dashboard" / "dashboard.json"), "--out", str(out)],
                       env=env, text=True)
    if r.returncode == 0:
        print("demo pages in %s (index.html, index.ru.html, index.zh.html, connectors.html)" % out)
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
