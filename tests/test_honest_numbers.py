"""What the owner must be able to trust on the page: money, freshness, status colours,
and what the settings page can and cannot do to the server.

Every test states a situation the owner can be in and what the page has to say about it.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import sys
import time
import unittest
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import PROVIDERS, make_home  # noqa: E402

from hermes_dashboard import (build, config, gen_banner, gen_cron, gen_events, gen_security,  # noqa: E402
                              gen_usage, i18n, render, settings, sysinfo)

HOUR = 3600
DAY = 24 * HOUR

# the table as Hermes creates it (persistence/sqlite/_schema.py, v1.1.0)
USAGE_DDL = """CREATE TABLE session_model_usage (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, model TEXT NOT NULL,
    billing_provider TEXT NOT NULL DEFAULT '', billing_base_url TEXT NOT NULL DEFAULT '',
    billing_mode TEXT NOT NULL DEFAULT '', task TEXT NOT NULL DEFAULT '',
    api_call_count INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0, reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0, actual_cost_usd REAL NOT NULL DEFAULT 0,
    cost_status TEXT, cost_source TEXT, first_seen REAL, last_seen REAL,
    PRIMARY KEY (session_id, model, billing_provider, billing_base_url, billing_mode, task))"""


def text(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


class HomeCase(unittest.TestCase):
    """A synthetic home whose conversations are written by the test itself."""

    conf: dict = PROVIDERS

    def setUp(self):
        self.home = make_home()
        os.environ["HERMES_HOME"] = str(self.home)
        i18n.set_lang("en")
        self.use(self.conf)
        self.now = time.time()
        self.sql("DELETE FROM sessions")

    def use(self, data: dict) -> config.Config:
        self.cfg = config.Config(json.loads(json.dumps(data)))
        config.set_current(self.cfg)
        return self.cfg

    def sql(self, *statements):
        db = sqlite3.connect(self.home / "state.db")
        for st in statements:
            db.execute(*(st if isinstance(st, tuple) else (st,)))
        db.commit()
        db.close()

    def insert(self, table: str, **row):
        self.sql((f"INSERT INTO {table}({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values())))

    def session(self, sid, source="telegram", provider="openai-codex", model="gpt-test", ago=HOUR, calls=1, **kw):
        self.insert("sessions", id=sid, source=source, billing_provider=provider, model=model,
                    started_at=self.now - ago, api_call_count=calls, **kw)

    def usage(self, sid, provider="openai-codex", model="gpt-test", calls=1, first=HOUR, last=None, **kw):
        self.insert("session_model_usage", session_id=sid, billing_provider=provider, model=model,
                    api_call_count=calls, first_seen=self.now - first,
                    last_seen=self.now - (first if last is None else last), **kw)

    def jobs(self, *jobs):
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": list(jobs)}), encoding="utf-8")

    def iso(self, ago: float) -> str:
        return datetime.fromtimestamp(self.now - ago, timezone.utc).isoformat()


class MoneyTests(HomeCase):
    def setUp(self):
        super().setUp()
        self.sql(USAGE_DDL)

    def _switched(self, ago=HOUR):
        """A chat that starts on the subscription and moves to a paid model half way. Hermes keeps
        the first provider on the session row; only the usage table knows about the second."""
        self.session("chat", ago=ago, calls=30, input_tokens=3000, output_tokens=300, cost_status="included")
        self.usage("chat", calls=20, first=ago, input_tokens=2000, output_tokens=200, cost_status="included")
        self.usage("chat", "anthropic", "claude-sonnet-5", calls=10, first=ago / 2, input_tokens=1000,
                   output_tokens=100, estimated_cost_usd=4.5, cost_status="estimated")

    def test_a_paid_switch_inside_a_chat_is_seen_everywhere(self):
        self._switched()
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 1)
        usage, analytics = gen_usage.build()
        self.assertIn("$4.50", text(usage))
        self.assertIn("Paid fallback ≈$4.50", text(analytics))
        self.assertIn("Paid fallback — 10", text(analytics), "ten of the thirty requests were paid")
        self.assertIn("paid fallback Claude", text(gen_events.build()))

    def test_the_switch_does_not_make_the_whole_chat_paid(self):
        """One paid call, then the primary came back: its work must stay with the primary."""
        self.session("job", "cron", "anthropic", "claude-sonnet-5", calls=51, input_tokens=510_000)
        self.usage("job", "anthropic", "claude-sonnet-5", calls=1, input_tokens=10_000, estimated_cost_usd=0.03,
                   cost_status="estimated")
        self.usage("job", calls=50, input_tokens=500_000, cost_status="included")
        usage, analytics = gen_usage.build()
        self.assertIn("Input · 7d 500K", text(usage))
        self.assertIn("Paid fallback — 1", text(analytics))
        self.assertEqual(build.collect_kpis(self.cfg)["TOK7_IN"], 510_000)

    def test_a_helper_call_on_a_paid_provider_is_money_but_not_an_incident(self):
        """Pictures may be configured to go to a paid provider: that is spending, nobody fell back."""
        self.session("chat", calls=3, input_tokens=100)
        self.usage("chat", calls=3, input_tokens=100, cost_status="included")
        self.usage("chat", "anthropic", "claude-sonnet-5", calls=2, task="vision", estimated_cost_usd=0.4)
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 0)
        self.assertIn("Paid fallback ≈$0.40", text(gen_usage.build()[1]))
        self.assertNotIn("Claude", text(gen_events.build()))

    def test_a_helper_call_does_not_mark_a_cron_job_as_fallen_back(self):
        self.session("cron_aaa_20261101_030000", "cron", calls=4, input_tokens=700)
        self.usage("cron_aaa_20261101_030000", calls=4, input_tokens=700)
        self.usage("cron_aaa_20261101_030000", "anthropic", "claude-sonnet-5", calls=1, input_tokens=200, task="vision")
        self.assertRegex(text(gen_cron.job_telemetry_card()), r"nightly dream 1 900 900")

    def test_voice_turns_are_counted_once(self):
        """Unlike the other helpers, voice_chat is written both to the session and to the usage table."""
        self.session("voice", calls=4, input_tokens=1000)
        self.usage("voice", "gemini", "gemini-voice", calls=4, input_tokens=1000, task="voice_chat")
        kpis = build.collect_kpis(self.cfg)
        self.assertEqual((kpis["TOK7_IN"], kpis["TOK7_CALLS"]), (1000, 4))

    def test_a_price_for_a_part_of_the_calls_is_completed_by_the_tariff(self):
        self.use({"providers": {"paid": [{"id": "anthropic", "label": "Claude", "in_per_m": 3, "out_per_m": 15}]}})
        for sid, cost in (("priced", {"estimated_cost_usd": 2.0, "cost_status": "estimated"}),
                          ("unpriced", {"cost_status": "unknown"})):
            self.session(sid, provider="anthropic", model="claude-sonnet-5")
            self.usage(sid, "anthropic", "claude-sonnet-5", input_tokens=1_000_000, **cost)
        page = text(gen_usage.build()[0])
        self.assertIn("$5.00 core estimate + tariff", page)

    def test_chats_from_before_the_usage_table_still_count(self):
        self.session("old", provider="anthropic", model="claude-sonnet-5", ago=2 * DAY, calls=4,
                     estimated_cost_usd=1.25, cost_status="estimated")
        self.session("new", provider="anthropic", model="claude-sonnet-5", calls=1, estimated_cost_usd=0.5,
                     cost_status="estimated")
        self.usage("new", "anthropic", "claude-sonnet-5", calls=1, estimated_cost_usd=0.5, cost_status="estimated")
        self.assertIn("Paid fallback ≈$1.75", text(gen_usage.build()[1]))
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 2)

    def test_a_switch_today_in_an_old_chat_counts_this_week(self):
        self._switched(ago=12 * DAY)
        self.sql(("UPDATE session_model_usage SET first_seen=?, last_seen=? WHERE billing_provider='anthropic'",
                  (self.now - HOUR, self.now - HOUR)))
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 1)

    def test_falling_back_again_in_the_same_chat_is_a_new_incident(self):
        """Hermes keeps one row per chat and model: the second switch only moves last_seen."""
        self._switched(ago=80 * DAY)                        # the first switch was 40 days ago
        self.sql(("UPDATE session_model_usage SET last_seen=? WHERE billing_provider='anthropic'",
                  (self.now - 600,)))
        self.assertIn("last answer came from a paid model", text(gen_banner.build()))
        self.assertEqual(build.collect_kpis(self.cfg)["FALLBACK7"], 1)
        feed = text(gen_events.build())
        self.assertIn("paid fallback Claude", feed)
        self.assertIn(datetime.fromtimestamp(self.now - 600, timezone.utc).strftime("%d.%m %H:%M"), feed)
        card = next(c for c in text(gen_usage.build()[0]).split("Paid fallback · ") if c.startswith("Claude"))
        self.assertIn("forced sessions — 1", card)
        self.assertNotIn("Not triggered yet", card)

    def test_who_answers_now_is_the_last_call_not_the_last_started_chat(self):
        self._switched(ago=3 * DAY)
        self.sql(("UPDATE session_model_usage SET last_seen=? WHERE billing_provider='anthropic'",
                  (self.now - 600,)))
        self.session("newer", ago=2 * HOUR, calls=1)
        self.usage("newer", first=2 * HOUR)
        self.assertEqual(gen_banner.state()["active"], "anthropic")
        self.assertIn("last answer came from a paid model", text(gen_banner.build()))

    def test_a_cron_job_that_fell_back_is_marked_in_its_row(self):
        self.session("cron_aaa_20261101_030000", "cron", calls=5, input_tokens=900)
        self.usage("cron_aaa_20261101_030000", calls=4, input_tokens=700)
        self.usage("cron_aaa_20261101_030000", "anthropic", "claude-sonnet-5", calls=1, input_tokens=200)
        card = text(gen_cron.job_telemetry_card())
        self.assertRegex(card, r"nightly dream 💳1 1 900 900", "one run, all its tokens, one paid switch")

    def test_watching_a_group_is_not_deliberate_paid_work(self):
        self.session("a", provider="anthropic", model="claude-sonnet-5", calls=3, estimated_cost_usd=0.2,
                     cost_status="estimated")
        for i in range(4):
            self.session(f"quiet{i}", provider="anthropic", model="claude-sonnet-5", calls=0)
        page = text(gen_usage.build()[0])
        self.assertIn("forced sessions — 1", page)
        self.assertNotIn("deliberate", page)
        self.assertIn("$0.20", page, "silent sessions must not throw the core estimate away")

    def test_reasoning_is_part_of_the_output(self):
        """Hermes counts reasoning inside output_tokens; adding it again invents work and savings."""
        self.use({"providers": {"primary": {"id": "openai-codex", "ref_in_per_m": 1, "ref_out_per_m": 10}}})
        self.session("r", calls=1, input_tokens=1_000_000, output_tokens=500_000, reasoning_tokens=300_000)
        self.usage("r", input_tokens=1_000_000, output_tokens=500_000, reasoning_tokens=300_000)
        usage, analytics = gen_usage.build()
        self.assertIn("Processed · 30d 1.5M", text(usage))
        self.assertIn("Covered by subscription ≈$6.00", text(analytics))
        self.assertIn("Total with cache · 30d 1.5M", text(analytics))
        self.assertNotIn("1.8M", text(usage + analytics))


class FreshnessTests(HomeCase):
    def _quota(self, age_h: float, reset_in_h: float, remaining=63.0):
        """The cache as the collector left it `age_h` hours ago."""
        self.use({"providers": {"primary": {"id": "openai-codex", "label": "Codex",
                                            "quota_cache": "cache/quota.json"}}})
        fetched = self.now - age_h * HOUR
        (self.home / "cache" / "quota.json").write_text(json.dumps({
            "fetched_at": datetime.fromtimestamp(fetched, timezone.utc).isoformat(), "plan": "Plus",
            "windows": [{"key": "weekly", "label": "weekly window", "remaining_percent": remaining,
                         "reset_at": datetime.fromtimestamp(fetched + reset_in_h * HOUR, timezone.utc).isoformat(),
                         "reset_local": "x", "reset_in_h": reset_in_h}]}), encoding="utf-8")
        return text(gen_usage.quota_card())

    def test_a_fresh_quota_is_shown_as_current(self):
        card = self._quota(age_h=0.2, reset_in_h=30.3)
        self.assertIn("limits right now", card)
        self.assertIn("63% free", card)
        self.assertIn("in 30 h", card)

    def test_an_old_quota_is_not_called_current(self):
        card = self._quota(age_h=17, reset_in_h=71.1)
        self.assertNotIn("right now", card)
        self.assertIn("17 h", card, "the page says how old the snapshot is")
        self.assertNotIn("2 d 23 h", card, "the time left is counted from now, not from the snapshot")
        self.assertIn("2 d 6 h", card)

    def test_a_window_that_has_reset_since_shows_no_remainder(self):
        card = self._quota(age_h=17, reset_in_h=5, remaining=100.0)
        self.assertNotIn("100%", card)
        self.assertIn("has reset since", card)

    def test_a_fresh_snapshot_keeps_its_remainder_whatever_reset_it_names(self):
        """A reset that had already passed when the snapshot was taken is not news since the snapshot."""
        card = self._quota(age_h=0.02, reset_in_h=-1, remaining=12.0)
        self.assertIn("12% free", card)
        self.assertNotIn("has reset since", card)
        self.assertNotIn("in -", card)

    def _billing(self, days: int) -> dict:
        through = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
        cost = {"source": "admin_api", "usd_30d": 50.0, "usd_7d": 9.0, "data_through": through, "data_age_days": 1}
        (self.home / "cache" / "cost.json").write_text(json.dumps(cost), encoding="utf-8")
        return {"providers": {"paid": [{"id": "anthropic", "label": "Claude", "cost_cache": "cache/cost.json"}]}}

    def test_billing_that_stopped_updating_is_not_real_money(self):
        """The collector writes the age once; when it stops, the age in the file stops too."""
        self.use(self._billing(days=60))
        page = text(gen_usage.build()[0])
        self.assertNotIn("$50", page)
        self.assertIn("60 days ago", page)
        self.use(self._billing(days=2))
        self.assertIn("$50.00", text(gen_usage.build()[0]))

    def test_the_settings_page_agrees_about_old_billing(self):
        path = self.home / "dashboard.json"
        path.write_text(json.dumps(self._billing(days=60)), encoding="utf-8")
        page = text(settings.build_page(settings.State(config.load_config(str(path))), "en", HOST))
        self.assertIn("too old to use", page)

    WATCHED = {"cron": {"watchdogs": [{"id": "w", "label": "Scanner", "schedule": "every 15 min"}]}}

    def _watchdog(self, **job):
        self.use(self.WATCHED)
        self.jobs({"id": "w", "name": "scanner check", "enabled": True, "last_status": "ok", "no_agent": True, **job})
        html = gen_security.build()
        return re.search(r'<div class="kpi (\w*)"><div class="l">Scanner</div>.*?</div></div>', html)

    EVERY_15 = {"kind": "cron", "expr": "*/15 * * * *"}

    def test_a_watchdog_that_stopped_running_is_not_green(self):
        tile = self._watchdog(schedule=self.EVERY_15, last_run_at=self.iso(3 * DAY), next_run_at=self.iso(3 * DAY - 900))
        self.assertEqual(tile.group(1), "no")
        self.assertIn("overdue", tile.group(0))
        feed = text(gen_events.build())
        self.assertNotIn("No incidents", feed)
        self.assertIn("scanner check", feed)
        card = text(gen_cron.efficiency_card())
        self.assertNotIn("All enabled jobs report", card)
        self.assertIn("Jobs with problems 1", card, "the counter above the list agrees with the list")

    def test_a_job_that_failed_and_then_stopped_is_one_problem(self):
        self.jobs({"id": "w", "name": "scanner check", "enabled": True, "last_status": "error", "last_error": "boom",
                   "schedule": self.EVERY_15, "last_run_at": self.iso(DAY), "next_run_at": self.iso(DAY - 900)})
        card = gen_cron.efficiency_card()
        self.assertIn("Jobs with problems 1", text(card))
        self.assertEqual(card.count("scanner check"), 1)
        for part in ("error", "overdue by", "boom"):
            self.assertIn(part, card)

    def test_a_failure_stamped_in_utc_reaches_the_feed(self):
        """Python before 3.11 does not read the trailing Z by itself."""
        stamp = datetime.fromtimestamp(self.now - HOUR, timezone.utc)
        tile = self._watchdog(last_status="error", schedule=self.EVERY_15, next_run_at=self.iso(-300),
                              last_run_at=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertIn(stamp.strftime("%d.%m %H:%M"), tile.group(0))
        self.assertIn("finished with status error", text(gen_events.build()))

    def test_a_watchdog_on_time_stays_green(self):
        tile = self._watchdog(schedule=self.EVERY_15, last_run_at=self.iso(600), next_run_at=self.iso(-300))
        self.assertEqual(tile.group(1), "ok")
        self.assertNotIn("overdue", text(gen_events.build()))
        self.assertIn("All enabled jobs report", text(gen_cron.efficiency_card()))

    def test_a_job_file_without_the_next_run_is_judged_by_its_schedule(self):
        weekly = {"kind": "cron", "expr": "0 9 * * 1"}
        self.assertEqual(self._watchdog(schedule=weekly, last_run_at=self.iso(6 * DAY)).group(1), "ok")
        weekdays = {"kind": "cron", "expr": "0 9 * * 1-5"}
        self.assertEqual(self._watchdog(schedule=weekdays, last_run_at=self.iso(3 * DAY)).group(1), "ok")
        self.assertEqual(self._watchdog(schedule=self.EVERY_15, last_run_at=self.iso(DAY)).group(1), "no")
        by_name = {"kind": "cron", "expr": "0 9 * * MON-FRI"}
        self.assertEqual(self._watchdog(schedule=by_name, last_run_at=self.iso(3 * DAY)).group(1), "ok")
        self.assertEqual(self._watchdog(schedule=by_name, last_run_at=self.iso(12 * DAY)).group(1), "no")

    def test_a_long_planned_rest_is_not_a_delay(self):
        for expr, rest in (("0 9 1 1 *", 200 * DAY), ("0 9 1-5 * *", 26 * DAY), ("*/15 9-18 * * *", 15 * HOUR),
                           ("*/15 9-18 * * 1-5", 3 * DAY)):
            tile = self._watchdog(schedule={"kind": "cron", "expr": expr}, last_run_at=self.iso(rest))
            self.assertEqual(tile.group(1), "ok", expr)

    def test_jobs_that_are_waiting_on_purpose_are_not_overdue(self):
        self.jobs({"id": "1", "name": "one-off", "enabled": True, "schedule": {"kind": "once"},
                   "next_run_at": self.iso(2 * DAY)},
                  {"id": "2", "name": "paused", "enabled": False, "schedule": self.EVERY_15, "last_status": "ok",
                   "last_run_at": self.iso(9 * DAY), "next_run_at": self.iso(9 * DAY)},
                  {"id": "3", "name": "on hold", "enabled": True, "schedule": self.EVERY_15, "last_status": "ok",
                   "last_run_at": self.iso(DAY), "next_run_at": self.iso(DAY),
                   "quota_hold_until": self.iso(-2 * DAY)})
        self.assertNotIn("overdue", text(gen_events.build()))
        self.assertIn("Jobs with problems 0", text(gen_cron.efficiency_card()))

    def test_a_stopped_scheduler_is_one_message_not_a_wall(self):
        self.jobs(*[{"id": str(i), "name": f"job {i}", "enabled": True, "schedule": self.EVERY_15, "last_status": "ok",
                     "last_run_at": self.iso(2 * DAY), "next_run_at": self.iso(2 * DAY - 900)} for i in range(12)])
        self.assertEqual(gen_events.build().count("overdue"), 1)
        self.assertIn("12", text(gen_events.build()))

    def test_a_collector_that_could_not_ask_says_so_in_the_log(self):
        """It exits 0 so the build goes on; the reason must still reach the log."""
        self.use({"providers": {"primary": {"id": "openai-codex", "quota_cache": "cache/codex_quota.json"}}})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            build.run_collectors(self.cfg)
        self.assertIn("[collector] codex_quota", err.getvalue(), "the log names the collector")


HOST = {"dot": "var(--ok)", "gwt": "running", "sync": "-", "sha": "abc", "commit": "abc x"}
Usage = namedtuple("usage", "total used free")


class StatusColourTests(HomeCase):
    def _overview(self, disk_used=40, gateway="active", load="0.10 0.10 0.10", ram=40.0):
        out = self.home / "public"
        gb = 1024 ** 3
        with mock.patch("shutil.disk_usage", return_value=Usage(105 * gb, disk_used * gb, (100 - disk_used) * gb)), \
                mock.patch.object(sysinfo, "gateway_state", return_value=gateway), \
                mock.patch.object(sysinfo, "loadavg", return_value=load), \
                mock.patch.object(sysinfo, "ram", return_value=("x GB", ram)), \
                mock.patch.object(sysinfo.os, "cpu_count", return_value=4), \
                contextlib.redirect_stderr(io.StringIO()):
            self.use({"i18n": {"languages": ["en"]}, "views": {"connectors": False, "config_map": False}})
            build.build_all(self.cfg, out_dir=out)
        return (out / "index.html").read_text(encoding="utf-8")

    def tile(self, page, label):
        return re.search(r'<div class="kpi ([^"]*)"><div class="l">(?:<span[^>]*></span>)?' + re.escape(label)
                         + r"</div>.*?</div></div>", page)

    def test_a_full_disk_is_not_green(self):
        for used, cls in ((40, "ok"), (88, "warn"), (97, "no")):
            self.assertEqual(self.tile(self._overview(disk_used=used), "Server disk").group(1), cls, used)

    def test_memory_running_out_is_not_green(self):
        for share, cls in ((40.0, "ok"), (88.0, "warn"), (97.0, "no"), (None, "na")):
            self.assertEqual(self.tile(self._overview(ram=share), "Server RAM").group(1), cls, share)

    def test_disk_share_is_the_one_df_shows(self):
        """Blocks reserved for root are not free for the agent: used / (used + available)."""
        self.assertIn("82%", self.tile(self._overview(disk_used=82), "Server disk").group(0))

    def test_an_overloaded_server_is_not_green(self):
        self.assertEqual(self.tile(self._overview(load="3.0 5.0 2.0"), "Load 1/5/15").group(1), "warn")
        self.assertEqual(self.tile(self._overview(load="9.9 9.0 8.0"), "Load 1/5/15").group(1), "no")
        self.assertEqual(self.tile(self._overview(load="—"), "Load 1/5/15").group(1), "na")

    def test_the_neutral_tile_is_not_painted_like_the_healthy_one(self):
        """A tile with no class of its own is green by default, so "no class" is not neutral."""
        css = re.sub(r"\s+", "", (ROOT / "assets" / "style.css").read_text(encoding="utf-8"))
        colour = {c: re.search(r"\.kpi\.%s::before\{background:([^}]*)\}" % c, css).group(1) for c in ("ok", "na")}
        self.assertNotEqual(colour["ok"], colour["na"])

    def test_a_gateway_that_is_down_is_red_and_an_unknown_one_is_neutral(self):
        for state, cls in (("active", "ok"), ("failed", "no"), ("inactive", "no"), ("unknown", "na")):
            page = self._overview(gateway=state)
            self.assertEqual(self.tile(page, "Gateway").group(1), cls, state)
            self.assertEqual("pip on" in self.tile(page, "Gateway").group(0), state == "active", state)


class RoutingTests(HomeCase):
    def _pool(self, *entries):
        (self.home / "auth.json").write_text(json.dumps({"credential_pool": {"openai-codex": list(entries)}}),
                                             encoding="utf-8")
        chain = build.chain_card(self.cfg, gen_banner.state())
        return text(gen_banner.build()), chain

    def answering(self, chain: str) -> list:
        return [text(x) for x in re.findall(r'<div class="lnk act.*?<div class="n">(.*?)</div>', chain)]

    def test_after_the_reset_neither_place_reports_a_paid_model(self):
        banner, chain = self._pool({"last_status": "exhausted", "last_error_code": 429,
                                    "last_error_reset_at": self.now - HOUR})
        self.assertEqual(banner, "")
        self.assertNotIn("pip bad", chain)
        self.assertEqual(self.answering(chain), ["Primary gpt-test"])

    def test_during_the_cooldown_both_places_say_so(self):
        banner, chain = self._pool({"last_status": "exhausted", "last_error_code": 429,
                                    "last_error_reset_at": self.now + HOUR})
        self.assertIn("A paid model is answering", banner)
        self.assertEqual(self.answering(chain), ["Claude"])

    def test_the_first_key_to_come_back_sets_the_recovery_time(self):
        later, sooner = ({"last_status": "exhausted", "last_error_code": 429, "last_error_reset_at": self.now + h * HOUR}
                         for h in (90, 2))
        banner, _chain = self._pool(later, sooner)
        self.assertIn(datetime.fromtimestamp(self.now + 2 * HOUR, timezone.utc).strftime("%d.%m %H:%M"), banner)

    def test_times_written_as_text_are_understood(self):
        """Hermes reads both epoch numbers and ISO strings in the pool; so do we."""
        for old in ({"last_error_reset_at": self.iso(HOUR)}, {"last_status_at": self.iso(5 * HOUR)}):
            self.assertEqual(self._pool({"last_status": "exhausted", "last_error_code": 429, **old})[0], "", old)

    def test_a_rejected_key_is_not_shown_as_answering(self):
        banner, chain = self._pool({"last_status": "dead", "last_error_code": 401})
        self.assertIn("credential was rejected", banner)
        self.assertNotIn("Primary gpt-test", self.answering(chain))
        self.assertIn("sign in again", chain)

    def test_one_healthy_key_is_enough(self):
        """Hermes rotates to the next key of the pool; one tired key is not an outage."""
        banner, chain = self._pool({"last_status": "exhausted", "last_error_code": 429,
                                    "last_error_reset_at": self.now + HOUR}, {"last_status": "ok"})
        self.assertEqual(banner, "")
        self.assertEqual(self.answering(chain), ["Primary gpt-test"])


class SettingsPageTests(unittest.TestCase):
    def setUp(self):
        self.home = make_home(with_db=False)
        os.environ["HERMES_HOME"] = str(self.home)
        i18n.set_lang("en")
        self.path = self.home / "dashboard" / "dashboard.json"
        self.path.parent.mkdir()
        self.start({"providers": {"paid": [{"id": "anthropic", "label": "Claude"}]}})

    def start(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.st = settings.State(config.load_config(str(self.path)))

    def page(self):
        return settings.build_page(self.st, "en", HOST)

    def test_a_table_gets_a_column_per_field(self):
        style = re.search(r'data-path="providers\.paid"[^>]*style="([^"]*)"', self.page()).group(1)
        declarations = [d for d in style.split(";") if d.strip()]
        self.assertEqual(len(declarations), 1, "a `;` inside the value ends the declaration")
        fields = next(f for s in settings.SCHEMA for c in s["cards"] for f in c["fields"]
                      if f["path"] == "providers.paid")["item"]
        self.assertEqual(len(declarations[0].split(":", 1)[1].split()), len(fields))

    def _post(self, **fields):
        """A POST as the handler gets it behind the documented proxy: the prefix is stripped."""
        body = "&".join(f"{k}={v}" for k, v in {"_csrf": self.st.token, **fields}.items()).encode()
        h = settings.Handler.__new__(settings.Handler)
        h.state, h.path, h.rfile, h.wfile = self.st, "/", io.BytesIO(body), io.BytesIO()
        h.headers = {"Content-Length": str(len(body)), "Content-Type": "application/x-www-form-urlencoded"}
        sent = {}
        h.send_response = lambda code, *a: sent.__setitem__("code", code)
        h.send_header = sent.__setitem__
        h.end_headers = lambda: None
        h.do_POST()
        return sent

    def test_saving_returns_to_the_settings_page_behind_a_proxy(self):
        sent = self._post(action="nothing", lang="en")
        self.assertEqual(sent["code"], 303)
        target = urlparse(urljoin("https://host/dashboard/settings/", sent["Location"]))
        self.assertEqual((target.netloc, target.path), ("host", "/dashboard/settings/"))

    def test_saving_the_paths_section_keeps_the_gateway_tile_alive(self):
        shown = re.search(r'name="paths\.gateway_unit" value="([^"]*)"', self.page()).group(1)
        self.assertIsNone(self.st.save_settings({"paths.gateway_unit": shown, "timezone.offset_hours": "2"}))
        with mock.patch.object(sysinfo, "_run", return_value="active\n") as run:
            sysinfo.gateway_state()
        self.assertEqual(run.call_args[0][0][-1], "hermes-gateway")

    def test_the_budget_file_cannot_be_turned_into_a_script(self):
        """budgets.env is `source`d by cron wrappers: whatever is written there runs."""
        path = self.st.budgets_path()
        path.write_text("# mine\nWEEKLY=100\nNOTE=$(date)\n", encoding="utf-8")
        before = path.read_text(encoding="utf-8")
        for value in ("$(touch x)", "`touch x`", "1\ntouch x", "1\rtouch x", "1; touch x", "1 touch", "a&b", "/tmp/x"):
            for form in ({"budget.__newkey": "NEW", "budget.__newval": value}, {"budget.WEEKLY": value}):
                self.assertIsNotNone(self.st.save_budgets(form), (value, form))
                self.assertEqual(path.read_text(encoding="utf-8"), before, value)
        self.assertIsNone(self.st.save_budgets({"budget.WEEKLY": "2.5", "budget.NOTE": "$(date)",
                                                "budget.__newkey": "NEW", "budget.__newval": "7"}))
        self.assertEqual(path.read_text(encoding="utf-8"), "# mine\nWEEKLY=2.5\nNOTE=$(date)\nNEW=7\n",
                         "a line the owner wrote on the server is left as it is")

    def test_a_new_budget_variable_cannot_break_the_shell_that_reads_it(self):
        path = self.st.budgets_path()
        for name in ("PATH", "HOME", "IFS", "LD_PRELOAD", "PYTHONHOME", "BASH_ENV", "HERMES_HOME"):
            self.assertIsNotNone(self.st.save_budgets({"budget.__newkey": name, "budget.__newval": "0"}), name)
        self.assertIsNotNone(self.st.save_budgets({"budget.__newkey": "NEW", "budget.__newval": ""}), "no value")
        self.assertFalse(path.exists() and path.read_text(encoding="utf-8"))
        self.assertIsNone(self.st.save_budgets({"budget.__newkey": "MY_ALERT_PCT", "budget.__newval": "15"}))

    SERVER_ONLY = {"paths.budgets_env": "plug/memory_map.py", "paths.venv_python": "/tmp/x", "paths.node": "/tmp/x",
                   "paths.hermes_home": "/tmp", "paths.out_dir": "/tmp", "memory_map.python": "/tmp/x",
                   "memory_map.plugin_dir": "plug", "memory_map.store": "other.db",
                   # overwritten by the build; read by it; an option smuggled into `git log`; searched line by line
                   "paths.history_csv": "auth.json", "paths.config_descriptions": {"en": "auth.json"},
                   "config_map.truth_ref": "--output=auth.json", "security.log_files": [".env"]}

    def test_the_web_form_cannot_choose_what_the_server_runs(self):
        before = self.path.read_text(encoding="utf-8")
        for dotted, value in self.SERVER_ONLY.items():
            data = json.loads(before)
            settings.put(data, dotted, value)
            error = self.st.save_config_raw(json.dumps(data))
            self.assertIn(dotted, error or "", "raw editor")
            self.st.save_settings({dotted: value})
            self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), json.loads(before), dotted)
        self.assertNotRegex(self.page(), r'<input(?![^>]*disabled)[^>]*name="paths\.venv_python"',
                            "a field that cannot be saved must not look editable")

    def test_an_upload_stays_in_the_cache_folder(self):
        """The provider id is typed in the browser and becomes a part of the file name."""
        outside = self.home / "outside"
        for bad in ("../outside/x", str(outside / "x")):
            self.assertIsNone(self.st.save_config_raw(json.dumps(
                {"providers": {"paid": [{"id": bad, "label": "C", "cost_cache": "cache/c.json"}]}})))
            self.assertIsNone(self.st.save_csv(b"usage_date_utc,cost_usd\n2026-01-01,1\n", "c.csv"))
            self.assertFalse(outside.exists(), bad)
        saved = list((self.home / "cache").glob("*cost_export.csv"))
        self.assertTrue(saved, "still where the collector looks")

    def test_an_icon_comes_from_the_agent_or_the_engine_only(self):
        secret = self.home.parent / (self.home.name + "-private.png")
        secret.write_bytes(b"\x89PNG")
        self.addCleanup(secret.unlink)
        render._FAVICON_CACHE.clear()
        for path in (str(secret), "../" + secret.name):
            self.assertEqual(render.favicon_link(config.Config({"agent": {"favicon": path}})), "", path)
        self.assertIn("image/x-icon", render.favicon_link(config.Config({})), "the shipped icon still works")

    def test_a_path_set_on_the_server_survives_other_edits(self):
        self.start({"paths": {"venv_python": "/opt/py"}, "memory_map": {"plugin_dir": "plugins/holo"}})
        self.assertIsNone(self.st.save_settings({"agent.name": "N", "memory_map.timeout_s": "30"}))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((data["agent"]["name"], data["paths"]["venv_python"]), ("N", "/opt/py"))
        data["agent"]["name"] = "Raw"
        self.assertIsNone(self.st.save_config_raw(json.dumps(data)))

    def test_only_an_image_can_become_the_icon(self):
        """The icon is copied into every page: a key file must not travel that way."""
        (self.home / ".env").write_text("API_KEY=very-secret", encoding="utf-8")
        (self.home / "icon.png").write_bytes(b"\x89PNG")
        render._FAVICON_CACHE.clear()
        self.assertEqual(render.favicon_link(config.Config({"agent": {"favicon": ".env"}})), "")
        self.assertIn("image/png", render.favicon_link(config.Config({"agent": {"favicon": "icon.png"}})))

    def test_an_error_message_shows_the_input_as_text(self):
        self.st.flash("bad", self.st.save_budgets({"budget.__newkey": "<img src=x onerror=alert(1)>"}))
        page = self.page()
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;img src=x", page)

    def test_infinity_is_not_a_number_for_a_setting(self):
        before = self.path.read_text(encoding="utf-8")
        for field in ("providers.primary.subscription_usd_month", "providers.cost_fresh_days"):
            for value in ("1e999", "nan", "-inf"):
                self.assertIsNotNone(self.st.save_settings({field: value}), (field, value))
        for raw in ('{"timezone": {"offset_hours": 1e999}}',
                    '{"providers": {"paid": [{"id": "a", "in_per_m": 1%s}]}}' % ("0" * 400)):
            self.assertIn("must be", self.st.save_config_raw(raw) or "", "raw editor")
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
