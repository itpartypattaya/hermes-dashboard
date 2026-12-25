"""The Russian page is Russian.

Its reader is not a developer: every word that carries meaning has to be in their language.
Names (Telegram, Gateway, cron, MCP), file names and setting names stay as they are.
`tools/extract_strings.py` only sees a string that has no translation. It misses a string
that never reaches `_()` and a "translation" that is English itself; the page shows both.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_honest_numbers import USAGE_DDL, HomeCase  # noqa: E402

from hermes_dashboard import build, i18n, sysinfo  # noqa: E402

DAY = 24 * 3600

# Words that mean something to the reader and have a plain Russian counterpart.
FORBIDDEN = """
    input output reasoning fallback usage billing window calls load unknown autonomous evals durable
    bounded free script only
    inference session sessions weekly tool tools tokens cache job jobs watchdog watchdogs precheck pre-check
    no-op per-token usage-billed free-tier fail-open fail-closed runtime builtin bundled native tier
    primary paid subagent subagents vision speech shell extract prompt-injection retrieval decay schedule
    error failed inactive activating deactivating reloading running enabled disabled true false
""".split()
WORD = re.compile(r"(?<![\w-])(" + "|".join(sorted(map(re.escape, FORBIDDEN), key=len, reverse=True)) + r")(?![\w-])",
                  re.I)

# Names of files (state.db, cron/jobs.json, knowledge/) and of settings (auxiliary.vision, tool_name)
# are names, not prose. "input/output/reasoning" is prose: a bare slash does not make a name.
NAMES = re.compile(r"(?<![\w/])[\w-]+(?:/[\w-]+)*(?:\.[A-Za-z_]\w*)+|(?<![\w/])[A-Za-z]+/(?![\w])")

# not part of this check: the settings and config views show real field names, the memory map has its own tests
SKIPPED_VIEWS = {"v-cfg", "v-mmap"}
VIEWS = {"v-over", "v-cost", "v-mem", "v-cron"}
VOID = {"meta", "link", "br", "img", "input", "hr", "path", "rect", "line", "circle"}


class Shown(HTMLParser):
    """What the reader can see or hear: (where, text) for text, title, aria-label, placeholder and alt."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str]] = []
        self.pieces: list[tuple[str, str]] = []
        self.feed(html)
        self.close()

    def _hidden(self) -> bool:
        return any(tag in ("script", "style") or view in SKIPPED_VIEWS for tag, view in self.stack)

    def _add(self, text: str):
        if text and text.strip() and not self._hidden():
            where = next((view for _t, view in reversed(self.stack) if view), "page frame")
            self.pieces.append((where, " ".join(text.split())))

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.stack.append((tag, (a.get("id") or "") if tag == "section" else ""))
        for name in ("title", "aria-label", "placeholder", "alt"):
            self._add(a.get(name) or "")
        if tag in VOID:
            self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self._add(data)


def english(html: str) -> list[str]:
    """Every forbidden word the page shows, as "view: word — the text around it"."""
    found = []
    for where, piece in Shown(html).pieces:
        words = sorted({w.lower() for w in WORD.findall(NAMES.sub(" ", piece))})
        if words:
            found.append(f"{where}: {', '.join(words)} — {piece[:110]}")
    return sorted(set(found))


# An invented agent whose owner writes Russian. No English word on its page can come from its own data.
CONF = {
    "agent": {"name": "Василиса", "host_label": "домашний агент",
              "tagline": {"en": "Home agent", "ru": "Домашний агент"},
              "people": [{"label": "Пётр", "handle": "@petr_example"}]},
    "i18n": {"default": "ru", "languages": ["ru"]},
    "providers": {
        "primary": {"id": "openai-codex", "label": "Codex", "billing": "subscription", "subscription_usd_month": 20,
                    "weekly_input_budget": 5_000_000, "ref_in_per_m": 1.0, "ref_out_per_m": 8.0,
                    "quota_cache": "cache/quota.json"},
        "paid": [{"id": "anthropic", "label": "Claude", "in_per_m": 3.0, "out_per_m": 15.0, "rank": 1,
                  "cost_cache": "cache/cost.json"},
                 {"id": "openrouter", "label": "OpenRouter", "in_per_m": 1.5, "out_per_m": 9.0, "rank": 2}],
        "free": [{"id": "gemini", "model": "gemini-2.5-flash", "label": "Gemini"}],
        "fallback_sources": ["telegram", "cron", "line"]},
    "chats": {"names": {"-100": "Семейный чат"}},
    "cron": {"dream_job_id": "dream",
             "watchdogs": [{"id": "guard", "label": "Сторож сканера", "schedule": "каждые 15 минут"},
                           {"id": "gone", "label": "Сторож архива", "schedule": "раз в сутки"}]},
    "security": {"shield_file": "SHIELD.md", "shield_bullets": {"ru": ["Пароли в чат не присылать"]},
                 "evals_path": "evals/evals.json", "evals_bullets": {"ru": ["Письмо с чужим приказом"]},
                 "alert_channel_label": "служебный чат"},
    "views": {"config_map": False, "memory_map": False, "connectors": False},
}


class PageCase(HomeCase):
    """The agent above with everything a page can show; the page is built in `lang` and must show `own`."""
    conf = CONF
    lang = "ru"
    own = ("Василиса", "Семейный чат", "Дайджест новостей", "Сторож сканера", "Письмо с чужим приказом",
           "Codex", "Claude", "OpenRouter")

    def setUp(self):
        super().setUp()
        self.addCleanup(i18n.set_lang, "en")
        self.sql(USAGE_DDL)
        self._conversations()
        self._jobs()
        self._files()
        self._trouble()

    def _trouble(self):
        """Every new card with every kind of row it can draw: words nobody prints are words nobody checks."""
        from test_attention import LATE, LEDGER_DDL, ONE_OFF, SKIPPED
        from hermes_dashboard import gen_tool_failures as tf
        db = sqlite3.connect(self.home / "cron" / "executions.db")
        db.executescript(LEDGER_DDL)
        runs = [("news", s, None, d) for s in ("completed", "failed", "unknown", "cancelled")
                for d in ("delivered", "failed", "not_configured")]
        runs += [("mail", "missed", SKIPPED.format(n=2), None), ("guard", "missed", LATE.format(n=5), None),
                 ("gone", "missed", ONE_OFF.format(n=1), None)]
        for n, (job, status, error, sent) in enumerate(runs):
            db.execute("INSERT INTO executions(id,job_id,source,process_id,pid,status,claimed_at,error,delivery_outcome,"
                       "scheduled_instant) VALUES (?,?,'builtin','p',1,?,?,?,?,?)",
                       (str(n), job, status, self.iso(600 + n), error, sent, self.iso(900)))
        kinds = ("rate_limit", "timeout", "auth", "delivery", "delivery_failed", "config", "script", "agent", "unknown")
        for n, kind in enumerate(kinds[:8] if self._testMethodName != "test_when_things_go_wrong_too" else kinds[::-1][:8]):
            db.execute("INSERT INTO cron_incidents(id,job_id,error_sig,state,failure_type,first_seen_at,last_seen_at,error)"
                       " VALUES (?,'news','s',?,?,?,?,'x')",
                       (str(n), ("resolved", "closed", "alerted")[n % 3], kind, self.iso(DAY), self.iso(DAY)))
        db.commit()
        db.close()
        for kind in ("memory", "skills"):
            self.write(f"pending/{kind}/00000001.json", json.dumps({"id": "x", "created_at": self.now - 3 * DAY}))
        self.sql("ALTER TABLE messages ADD COLUMN content TEXT")
        said = {"command_not_found": "command not found", "no_access": "Permission denied", "auth": "HTTP 401",
                "rate_limit": "rate limit", "timeout": "timed out", "network": "Connection refused",
                "file_not_found": "No such file", "bad_arguments": "missing required x", "other": "odd"}
        bodies = [json.dumps({"error": text}) for text in said.values()] + [json.dumps({"exit_code": 137, "output": ""})]
        self.assertEqual(len(bodies), len(tf.LABELS), "a kind of failure without its row here")
        for n, body in enumerate(bodies):
            for day in range(6 if n < 6 else 3):
                self.insert("messages", session_id="s-telegram", role="tool", content=body, timestamp=self.now - 3600 - day * DAY,
                            tool_name="terminal" if "exit_code" in body else ("read_file", "web_search", "memory", "speak")[n % 4])

    def _conversations(self):
        sub = dict(input_tokens=90_000, output_tokens=9_000, reasoning_tokens=4_000, cache_read_tokens=300_000)
        for i, source in enumerate(("telegram", "cron", "cli", "subagent", "tool", "tui", "line", "api")):
            sid = f"cron_dream_2026120{i}_030000" if source == "cron" else f"s-{source}"
            self.session(sid, source, ago=(i + 2) * 3600, calls=4, message_count=6, tool_call_count=2,
                         chat_id="-100", chat_type="group", display_name="Семья", cost_status="included", **sub)
            self.usage(sid, calls=4, first=(i + 2) * 3600, cost_status="included", **sub)
        # the main model was out: the last chat went to a paid one, and a desktop run used a paid key on purpose
        paid = dict(input_tokens=5_000, output_tokens=500, estimated_cost_usd=0.4, cost_status="estimated")
        for sid, source, provider, model, ago in (
                ("s-forced", "telegram", "anthropic", "claude-sonnet-5", 1800),
                ("s-desk", "cli", "openrouter", "vendor/large-1", 2 * DAY),
                ("s-free", "telegram", "gemini", "gemini-2.5-flash", 3 * DAY)):
            self.session(sid, source, provider, model, ago=ago, calls=2, chat_id="555", chat_type="dm",
                         display_name="Пётр", **paid)
            self.usage(sid, provider, model, calls=2, first=ago, **paid)
        for tool in ("terminal", "read_file", "web_search", "web_extract", "memory", "vision_analyze", "speak",
                     "image_generate", "session_search", "delegate_task", "mcp_google_calendar_list"):
            for _n in range({"vision_analyze": 5, "terminal": 4, "speak": 3, "memory": 3}.get(tool, 1)):
                self.insert("messages", session_id="s-telegram", role="tool", tool_name=tool,
                            timestamp=self.now - 3600)

    def _jobs(self):
        ran = {"last_status": "ok", "last_run_at": self.iso(3600)}
        daily = {"kind": "cron", "expr": "0 3 * * *"}
        self.jobs(
            {"id": "dream", "name": "Ночной разбор памяти", "enabled": True, "schedule": daily, **ran},
            {"id": "guard", "name": "Сторож сканера", "enabled": True, "no_agent": True, "script": "guard.py",
             "schedule": {"kind": "interval", "minutes": 15}, **ran},
            {"id": "mail", "name": "Разбор почты", "enabled": True, "script": "mail.py",
             "schedule": {"kind": "cron", "expr": "0 9 * * 1"}, **ran},
            {"id": "news", "name": "Дайджест новостей", "enabled": True, "provider": "anthropic",
             "schedule": {"kind": "cron", "expr": "30 18 1 * *"}, "last_status": "error",
             "last_error": "сайт не ответил", "last_run_at": self.iso(7200)},
            {"id": "water", "name": "Полить цветы", "enabled": True, "provider": "gemini",
             "model": "gemini-2.5-flash", "schedule": {"kind": "once", "run_at": self.iso(-DAY)}},
            {"id": "late", "name": "Утренний отчёт", "enabled": True, "schedule": daily,
             **ran, "next_run_at": self.iso(5 * 3600)},
            {"id": "lost", "name": "Напоминание", "enabled": True, "schedule": daily, **ran,
             "last_status": "delivery_failed", "last_delivery_error": "чат не найден"},
            {"id": "queued", "name": "Сводка", "enabled": True, "schedule": daily, "last_status": "delivery_queued",
             "last_run_at": self.iso(5 * 3600)},
            {"id": "mute", "name": "Тихая проверка", "enabled": True, "schedule": daily, **ran,
             "last_delivery_error": "чат не найден", "last_run_silent": True},
        )

    def _files(self):
        self.write("memories/MEMORY.md", "§ отвечать коротко\n§ не будить ночью\n")
        self.write("memories/USER.md", "имя: Пётр\n")
        self.write("SHIELD.md", "Пароли в чат не присылать\n")
        self.write("evals/evals.json", json.dumps({"evals": [1, 2, 3]}))
        self.write("logs/agent.log", "2026-12-20 10:00:00 Transcribed 4 s\n")
        self.write("config.yaml", (self.home / "config.yaml").read_text(encoding="utf-8")
                   + "tirith_enabled: true\ntirith_fail_open: true\n")
        self.write("cache/quota.json", json.dumps({"plan": "Plus", "fetched_at": self.iso(60), "windows": [
            {"key": "session", "label": "session window", "remaining_percent": 60, "reset_at": self.iso(-3 * 3600)},
            {"key": "weekly", "label": "weekly window", "remaining_percent": 20, "reset_at": self.iso(-4 * DAY)}]}))
        self.bill(age_days=0)

    def write(self, rel: str, text: str):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def bill(self, age_days: int):
        day = (datetime.now(timezone.utc).date() - timedelta(days=age_days)).isoformat()
        self.write("cache/cost.json", json.dumps({
            "source": "csv", "usd_30d": 3.2, "usd_7d": 1.1, "data_through": day, "fetched_at": self.iso(60),
            "by_type": {"input_cache_write_5m": 1.5, "input_cache_read": 0.7, "input_no_cache": 0.5, "output": 0.5},
            "buckets": [{"date": day, "usd": 3.2}]}))

    def page(self, gateway: str = "active") -> str:
        # the collectors ask providers over the network and systemctl is not on every machine
        with mock.patch.object(build, "run_collectors"), \
                mock.patch.object(sysinfo, "gateway_state", return_value=gateway):
            files = build.build_all(self.cfg, self.lang, self.home / "public")
        self.assertEqual([f.name for f in files], ["index.html"])
        html = files[0].read_text(encoding="utf-8")
        shown = Shown(html).pieces
        self.assertEqual({w for w, _t in shown} & VIEWS, VIEWS, "a view is missing from the page")
        everything = " ".join(t for _w, t in shown)
        for card, row in (("cronruns", "evt"), ("toolfail", "<td"), ("approvals", "/memory pending"), ("attention", "att-t")):
            self.assertIn(row, html.split(f'id="{card}"', 1)[1][:6000], f"the card {card} is empty: its words are not checked")
        for own in self.own:
            self.assertIn(own, everything, "the page did not draw the card this belongs to")
        return html


class RussianPageTests(PageCase):
    def assertRussian(self, html: str):
        found = english(html)
        self.assertEqual(found, [], "\nEnglish on the Russian page:\n" + "\n".join(found))

    def test_every_view_speaks_russian(self):
        self.assertRussian(self.page())

    def test_when_things_go_wrong_too(self):
        """The rare states carry the rare words: a rejected login, an old bill, an old quota snapshot."""
        self.bill(age_days=40)
        self.write("auth.json", json.dumps({"credential_pool": {"openai-codex": [
            {"last_status": "dead", "last_error_message": "вход отозван"}]}}))
        quota = json.loads((self.home / "cache" / "quota.json").read_text(encoding="utf-8"))
        self.write("cache/quota.json", json.dumps({**quota, "fetched_at": self.iso(5 * DAY)}))
        self.assertRussian(self.page())

    def test_the_state_of_the_gateway(self):
        for state in ("failed", "inactive", "activating", "unknown"):
            with self.subTest(state=state):
                shown = Shown(self.page(gateway=state)).pieces
                self.assertEqual([p for p in shown if re.search(rf"(?i)\b{state}\b", p[1])], [])


class DetectorTests(unittest.TestCase):
    """The check itself must see what a reader sees, and must not cry about names."""

    def test_it_sees_text_and_attributes(self):
        html = ('<section id="v-cost"><p>Input <b>5M</b></p><i title="2026: input 5 · кэш 3"></i>'
                '<svg aria-label="Free tier"><text>BOUNDED · 40%</text></svg><p>input/output/reasoning</p></section>')
        self.assertEqual([line.split(" — ")[0] for line in english(html)],
                         ["v-cost: bounded", "v-cost: free, tier", "v-cost: input", "v-cost: input",
                          "v-cost: input, output, reasoning"])

    def test_names_and_hidden_parts_are_not_prose(self):
        html = ('<style>.free{}</style><script>var input=1</script><section id="v-cfg">input</section>'
                '<section id="v-cron">из <b>cron/jobs.json</b>, auxiliary.vision, messages.tool_name, evals/ '
                '<br>и state.db<img alt="щит"></section>')
        self.assertEqual(english(html), [])


class LocaleTests(unittest.TestCase):
    """A lost {placeholder} or an unclosed tag breaks the sentence only on the Russian page."""

    PLACEHOLDER = re.compile(r"\{\w*\}")
    TAG = re.compile(r"</?(?:b|i|em|code|a|br|span|strong|li|ul|sup|sub)\b[^>]*>")

    def test_placeholders_and_tags_survive_translation(self):
        table = json.loads((i18n.LOCALES / "ru.json").read_text(encoding="utf-8"))
        self.assertGreater(len(table), 900)
        broken = []
        for key, value in table.items():
            if key.count("|") == 1 and value.count("|") != 2:       # with two forms, 21 and 22 take the English rule
                broken.append(f"{key[:90]} → not three forms")
            for form in value.split("|"):                       # "one|few|many": each form is shown alone
                for rx in (self.PLACEHOLDER, self.TAG):
                    want = [Counter(rx.findall(k)) for k in key.split("|")]
                    if Counter(rx.findall(form)) not in want:
                        broken.append(f"{key[:90]} → {form[:90]}")
        self.assertEqual(broken, [])


if __name__ == "__main__":
    unittest.main()
