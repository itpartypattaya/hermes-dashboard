"""The settings page: what a person needs is on it, the rest of dashboard.json is safe from it.

`Browser` reads the page the way a browser does and posts what a form would send, so a case says what somebody
changed, and the assertions are about the file on the disk.
"""
from __future__ import annotations

import http.client
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import types
import unittest
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_other_setups import SetupCase, text  # noqa: E402
from hermes_dashboard import common, config, i18n, settings  # noqa: E402

HOST = {"dot": "var(--ok)", "gwt": "running", "sync": "-", "sha": "abc", "commit": "abc x"}
YAML = "model:\n  default: gpt-5.6-terra\n  provider: openai-codex\n"
RESERVES = "fallback_providers:\n- provider: anthropic\n  model: claude-sonnet-5\n- provider: gemini\n  model: gemini-2.5-flash\n"


class Browser(HTMLParser):
    """The controls of the form `cfg` with the values a browser would send."""

    def __init__(self, page: str):
        super().__init__(convert_charrefs=True)
        self.fields, self.kinds, self.template, self.select, self.area = [], {}, 0, None, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "template":
            self.template += 1
        if self.template:
            return
        if tag == "option" and self.select:
            if self.select[1] is None or "selected" in a:
                self.select[1] = a.get("value", "")
        if a.get("form") != "cfg" or "disabled" in a or not a.get("name"):
            return
        if tag == "input" and (a.get("type") not in ("checkbox", "radio") or "checked" in a):
            self.fields.append([a["name"], a.get("value", "")])
        elif tag == "select":
            self.select = [a["name"], None]
        elif tag == "textarea":
            self.area = [a["name"], ""]
        self.kinds[a["name"]] = a.get("type", tag)

    def handle_data(self, data):
        if self.area:
            self.area[1] += data

    def handle_endtag(self, tag):
        if tag == "template":
            self.template -= 1
        elif tag == "select" and self.select:
            self.fields.append([self.select[0], self.select[1] or ""])
            self.select = None
        elif tag == "textarea" and self.area:
            self.fields.append(self.area)
            self.area = None

    def sent(self, **changed) -> dict:
        """The last value of a name wins, as in the server: the hidden 0 of a switch goes before its 1."""
        return {**{k: v for k, v in self.fields}, **changed}


class Case(SetupCase):
    def setUp(self):
        super().setUp()
        for name in config.ADMIN_KEYS:
            os.environ.pop(name, None)
        self.path = self.home / "dashboard" / "dashboard.json"
        self.path.parent.mkdir()
        self.yaml(YAML)
        self.tables()

    def open(self, data=None, lang="en") -> Browser:
        if data is not None:
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        i18n.set_lang(lang)
        self.st = settings.State(config.load_config(str(self.path)))
        return self.look()

    def look(self) -> Browser:
        self.html = settings.build_page(self.st, i18n.lang(), HOST)
        self.assertEqual(self.html.count("<div"), self.html.count("</div>"))
        self.assertEqual(self.html.count("<details"), self.html.count("</details>"))
        self.words = text(self.html)
        return Browser(self.html)

    def saved(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, form: dict):
        self.assertIsNone(self.st.save_settings(form))
        return self.saved()

    def row(self, ident: str) -> str:
        return text(re.search(rf'<details[^>]* id="r-{ident}".*?</summary>', self.html, re.S).group(0))

    def need(self) -> str:
        found = re.search(r'<div class="st-need.*?(?=<h2)', self.html, re.S)
        return text(found.group(0)) if found else ""


class NothingIsLost(Case):
    # as files in the wild are: keys of a newer engine, notes of the owner, captions as plain strings, an old frozen default
    RICH = {"agent": {"name": "Bot", "tagline": "My line", "mood": "calm", "people": [{"label": "Ann", "handle": "@ann", "since": 2020}]},
            "providers": {"paid": [{"id": "anthropic", "label": "Claude", "in_per_m": 3, "note": "mine", "models": ["m-1"]}],
                          "prices": [{"id": "zai", "in_per_m": 0.6, "why": "from the invoice"}], "cost_fresh_days": 9},
            "cron": {"watchdogs": [{"id": "a1", "label": "Scanner", "schedule": {"en": "hourly", "zh": "每小时"}, "hue": 3}]},
            "sources": {"telegram": "TG"}, "timezone": {"name": "Home", "offset_hours": 5, "label": "HM"},
            "usage": {"stt_log_regex": "Heard", "tool_groups": [{"prefix": "x_", "label": "X", "k": 1}]},
            "memory_map": {"timeout_s": 90}, "future": {"a": [1, 2]}}

    def test_saving_without_a_change_leaves_the_file_alone(self):
        for data in ({}, self.RICH):
            form = self.open(data)
            before = self.path.read_bytes()
            self.save(form.sent())
            self.assertEqual(self.path.read_bytes(), before)
            self.assertFalse(self.path.with_suffix(".json.bak").exists(), "and the last copy is not replaced by the same file")

    def test_one_change_is_one_change_in_the_file(self):
        for data in ({}, self.RICH):
            form = self.open(data)
            saved = self.save(form.sent(**{"agent.name": "New"}))
            self.assertEqual(saved, {**data, "agent": {**data.get("agent", {}), "name": "New"}})

    def test_a_row_keeps_what_the_form_does_not_show(self):
        form = self.open(self.RICH)
        saved = self.save(form.sent(**{"providers.paid.label.0": "Claude S", "agent.people.handle.0": "@anna", "cron.watchdogs.id.0": "a2",
                                       "providers.prices.in_per_m.0": "0.7", "usage.tool_groups.label.0": "Y"}))
        self.assertEqual(saved["providers"]["paid"], [{**self.RICH["providers"]["paid"][0], "label": "Claude S"}])
        self.assertEqual(saved["agent"]["people"], [{"label": "Ann", "handle": "@anna", "since": 2020}])
        self.assertEqual(saved["cron"]["watchdogs"][0]["hue"], 3)
        self.assertEqual(saved["cron"]["watchdogs"][0]["schedule"]["zh"], "每小时")
        self.assertEqual(saved["providers"]["prices"], [{"id": "zai", "in_per_m": 0.7, "why": "from the invoice"}])
        self.assertEqual(saved["usage"]["tool_groups"], [{"prefix": "x_", "label": "Y", "k": 1}])

    def test_a_removed_row_takes_only_itself(self):
        two = [{"id": "a", "label": "A", "note": 1}, {"id": "b", "label": "B", "note": 2}]
        form = self.open({"providers": {"paid": two}})
        left = {k: v for k, v in form.sent().items() if not re.fullmatch(r"providers\.paid\.\w+\.0", k)}
        self.assertEqual(self.save(left)["providers"]["paid"], two[1:])

    def test_a_change_made_on_the_server_meanwhile_stays(self):
        """The page sends only the fields that were touched; here the browser is one with scripts."""
        self.open({"agent": {"name": "Bot"}})
        self.path.write_text(json.dumps({"agent": {"name": "Bot", "glyph": "X"}, "added": 1}), encoding="utf-8")
        self.assertEqual(self.save({"agent.name": "New"}), {"agent": {"name": "New", "glyph": "X"}, "added": 1})

    def test_a_list_that_was_changed_on_the_server_meanwhile(self):
        """A row is known by its number: against another list the edit would land on a stranger and bring back what was removed."""
        two = [{"id": "a", "label": "A", "note": 1}, {"id": "b", "label": "B", "note": 2}]
        for path, ident, stored, edit in (("providers.paid", "id", two, {"providers.paid.label.1": "B2"}),
                                          ("providers.prices", "id", [{"id": "a", "in_per_m": 1}, {"id": "b", "in_per_m": 2}],
                                           {"providers.prices.in_per_m.1": "3"})):
            with self.subTest(path):
                key = path.partition(".")[2]
                form = self.open({"providers": {key: stored}})
                sent = {k: v for k, v in form.sent(**edit).items() if k.startswith(path)}
                now = {"providers": {key: stored[1:]}}
                self.path.write_text(json.dumps(now), encoding="utf-8")
                self.assertIn(path, self.st.save_settings(sent) or "", "it says so instead of guessing")
                self.assertEqual(self.saved(), now)

    def test_lines_of_a_text_are_lines_in_the_file(self):
        """A browser sends the lines of a text field with \\r\\n."""
        text_ = {"en": "one\ntwo"}
        form = self.open({"agent": {"description": text_}, "security": {"shield_bullets": {"en": ["a", "b"]}}})
        sent = {k: v.replace("\n", "\r\n") for k, v in form.sent().items()}
        before = self.path.read_bytes()
        self.save(sent)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.save({"agent.description.en": "one\r\nthree"})["agent"]["description"]["en"], "one\nthree")

    def test_what_is_not_on_the_page_cannot_be_posted(self):
        self.open(self.RICH)
        for name in ("usage.stt_log_regex", "memory_map.timeout_s", "paths.gateway_unit", "providers.cost_fresh_days", "agent.favicon",
                     "paths.out_dir", "memory_map.plugin_dir"):
            self.assertNotIn(f'name="{name}"', self.html, name)
            self.assertEqual(self.save({name: "7"}), self.RICH, name)


class OnlyWhatIsNeeded(Case):
    def test_the_first_screen_is_eight_lines_and_the_rest_is_folded(self):
        self.open({})
        top, _sep, rare = self.html.partition('<details class="st-rare"')
        self.assertTrue(rare, "the rare settings are folded, not gone")
        self.assertEqual(re.findall(r'id="r-(\w+)"', top), ["pay", "prices", "name", "lang", "zone", "chats", "tabs", "fonts"])
        for path in ("providers.paid", "cron.watchdogs", "security.shield_file"):
            self.assertIn(f'data-f="{path}"', rare)
            self.assertNotIn(f'data-f="{path}"', top)
        self.assertNotRegex(self.html, r"<details[^>]* open")

    def test_each_line_says_where_its_value_comes_from(self):
        self.yaml(YAML + "timezone: Asia/Bangkok\n")
        self.open({"agent": {"name": "Bot"}, "views": {"web_fonts": True}})
        self.assertRegex(self.row("name"), r"Bot set by you$")
        self.assertRegex(self.row("zone"), r"Asia/Bangkok, UTC\+7 from Hermes$" if settings.zones() else r"UTC\S* from Hermes$")
        self.assertRegex(self.row("fonts"), r"Google by default$", "an old page wrote the defaults into the file")
        self.assertRegex(self.row("pay"), r"Codex · subscription")

    def test_it_asks_only_what_it_does_not_know(self):
        self.open({"providers": {"primary": {"subscription_usd_month": 20}}})
        self.assertEqual(self.need(), "")
        self.open({})
        self.assertIn("The price of the Codex subscription is not set", self.need())
        self.yaml("model:\n  default: grok-5\n  provider: xai\n")
        self.open({})
        self.assertIn("It is not known how xAI is paid for", self.need())
        self.assertNotIn("Codex", self.need())


class RoughInput(Case):
    def test_the_page_opens_where_the_agent_has_left_a_mess(self):
        """It is the place where one repairs the settings, so it stands whatever it reads."""
        (self.home / "cron" / "jobs.json").write_text("{", encoding="utf-8")
        for db in (b"SQLite format 3\0" + b"\xff" * 5000, b"", None):
            (self.home / "state.db").unlink()
            if db is not None:
                (self.home / "state.db").write_bytes(db)
            for data in ({}, {"providers": {"paid": "x", "prices": [1], "cost_fresh_days": "six"}, "chats": {"names": []},
                              "timezone": {"offset_hours": "seven"}, "cron": {"watchdogs": ["a", {"id": 5, "label": "L"}]}},
                         {"chats": {"names": ["a"]}, "timezone": 7}, {"providers": {"free": [{"model": "x"}]}},
                         {"providers": {"paid": [{"in_per_m": 3}]}}, {"timezone": "Asia/Tokyo"}):
                with self.subTest(db=db and len(db), data=data):
                    self.open(data)
                    self.assertIn("Agent name", self.words)
            (self.home / "state.db").touch()


class Prices(Case):
    def test_a_provider_without_a_price_is_named_and_filled_in(self):
        self.answer("stepfun", "step-9", None, calls=412, i=1_000_000, o=0, source="cli")
        self.answer("deepseek", "deepseek-v4", 0.4, calls=3, source="cli")
        form = self.open({"providers": {"primary": {"subscription_usd_month": 20}}})
        self.assertIn("Hermes does not know the price of StepFun", self.need())
        self.assertIn("412", self.need())
        self.assertNotIn("DeepSeek", self.need())
        names = [k for k, v in form.sent().items() if v == "stepfun"]
        self.assertEqual(names, ["providers.prices.id.0"], "its row is ready, only the price is missing")
        self.assertNotIn("prices", self.save(form.sent())["providers"], "a row without a price is not an answer")
        saved = self.save(form.sent(**{"providers.prices.in_per_m.0": "0.5", "providers.prices.out_per_m.0": "2"}))
        self.assertEqual(saved["providers"]["prices"], [{"id": "stepfun", "in_per_m": 0.5, "out_per_m": 2.0}])
        self.look()
        self.assertEqual(self.need(), "")
        self.cfg = self.st.cfg
        self.assertIn("step-9 StepFun ≈$0.50 412", self.cost())

    def test_the_four_ways_to_pay(self):
        blank = {"providers.prices.id.0": "zai", "providers.prices.in_per_m.0": "1", "providers.prices.out_per_m.0": "2",
                 "providers.prices.per_month.0": "30", "providers.prices.currency.0": "USD", "providers.prices.model.0": "m-1"}
        for how, kept in (("tokens", {"in_per_m": 1.0, "out_per_m": 2.0}), ("plan", {"per_month": 30.0}),
                          ("both", {"per_month": 30.0, "in_per_m": 1.0, "out_per_m": 2.0}), ("free", {"free": True, "model": "m-1"})):
            with self.subTest(how):
                self.open({})
                saved = self.save({**blank, "providers.prices.how.0": how})
                self.assertEqual(saved["providers"]["prices"], [{"id": "zai", **kept}])
                form = self.look()
                self.assertEqual(form.sent()["providers.prices.how.0"], how, "and the page shows it back")
                self.assertEqual(self.save(form.sent()), saved)

    def test_yuan(self):
        self.open({})
        saved = self.save({"providers.prices.id.0": "zai", "providers.prices.how.0": "plan", "providers.prices.per_month.0": "70",
                           "providers.prices.currency.0": "CNY", "providers.cny_per_usd": "7"})
        self.assertEqual(saved["providers"], {"prices": [{"id": "zai", "per_month": 70.0, "currency": "CNY"}], "cny_per_usd": 7.0})


class ReservesByHand(Case):
    """An old file lists the reserves; since then the dashboard reads them from Hermes."""
    HAND = {"providers": {"primary": {"subscription_usd_month": 20},
                          "paid": [{"id": "anthropic", "label": "Old Claude", "in_per_m": 3.0, "cost_cache": "cache/anthropic_cost.json"}],
                          "free": [{"id": "gemini", "model": "gemini-2.5-flash", "label": "Flash"}], "fallback_sources": ["telegram"]}}

    def test_the_page_offers_to_read_them_from_hermes(self):
        self.yaml(YAML + RESERVES)
        form = self.open(self.HAND)
        self.assertIn("The list of reserve models is written by hand", self.need())
        self.assertNotIn("_reserves_auto", form.sent(), "it is an offer, a save of something else does not take it")
        saved = self.save(form.sent(_reserves_auto="1"))
        self.assertEqual(saved["providers"], {"primary": {"subscription_usd_month": 20}, "fallback_sources": ["telegram"],
                                              "prices": [{"id": "gemini", "model": "gemini-2.5-flash", "free": True}]})
        self.assertEqual([[e["label"] for e in part] for part in common.reserves()],
                         [["Anthropic claude-sonnet-5"], ["Gemini gemini-2.5-flash"]])
        self.look()
        self.assertEqual(self.need(), "")
        self.assertRegex(self.row("reserves"), r"Anthropic claude-sonnet-5, Gemini gemini-2\.5-flash from Hermes$")

    def test_the_offer_taken_when_there_is_nothing_to_take(self):
        """The list went away in the file while the page was open."""
        self.open({})
        self.assertEqual(self.save({"_reserves_auto": "1"}), {})

    def test_no_offer_where_hermes_has_no_chain(self):
        form = self.open(self.HAND)
        self.assertEqual(self.need(), "")
        self.assertNotIn("_reserves_auto", form.kinds)

    def test_a_free_key_already_told_is_not_told_twice(self):
        self.yaml(YAML + RESERVES)
        data = json.loads(json.dumps(self.HAND))
        data["providers"]["prices"] = [{"id": "gemini", "model": "gemini-2.5-flash", "free": True, "note": "x"}]
        self.assertEqual(self.save(self.open(data).sent(_reserves_auto="1"))["providers"]["prices"], data["providers"]["prices"])


@unittest.skipUnless(settings.zones(), "no zone data on this machine")
class TheZone(Case):
    def test_from_hermes_from_the_list_and_back(self):
        self.yaml(YAML + "timezone: Asia/Bangkok\n")
        form = self.open({"timezone": {"name": "UTC+5", "offset_hours": 5, "label": "HM"}})
        self.assertRegex(self.row("zone"), r"UTC\+5 set by you$")
        self.assertEqual(self.save(form.sent(**{"timezone.name": "Asia/Tokyo"}))["timezone"], {"name": "Asia/Tokyo"})
        self.assertEqual((common.tz().utcoffset(None).total_seconds() / 3600, common.tz_label()), (9, "UTC+9"))
        form = self.look()
        self.assertRegex(self.row("zone"), r"Asia/Tokyo, UTC\+9 set by you$")
        self.assertNotIn("timezone", self.save(form.sent(**{"timezone.name": ""})))
        self.assertEqual(common.tz_label(), "UTC+7")
        form = self.open({"timezone": {"name": "UTC", "mine": 42}})
        self.assertEqual(self.save(form.sent(**{"timezone.name": ""}))["timezone"], {"mine": 42})
        form = self.open({"timezone": "Asia/Tokyo"})
        self.assertRegex(self.row("zone"), r"Asia/Tokyo, UTC\+9 set by you$")
        before = self.path.read_bytes()
        self.save(form.sent())
        self.assertEqual(self.path.read_bytes(), before)

    def test_the_build_uses_the_same_zone(self):
        from hermes_dashboard import build
        self.yaml(YAML + "timezone: Asia/Bangkok\n")
        for given, label in (({}, "UTC+7"), ({"timezone": {"name": "Asia/Tokyo"}}, "UTC+9"), ({"timezone": "Asia/Tokyo"}, "UTC+9"),
                             ({"timezone": {"name": "Asia/Tokyo", "offset_hours": 2, "label": "MINE"}}, "MINE")):
            self.path.write_text(json.dumps(given), encoding="utf-8")
            seen = []
            with mock.patch.object(build, "build_all", side_effect=lambda cfg, *a: seen.append(common.tz_label()) or []):
                build.main(["--config", str(self.path)])
            self.assertEqual(seen, [label], given)

    def test_the_alert_about_the_quota_names_the_same_hour(self):
        """It is a program of its own, started by cron."""
        self.yaml(YAML + "timezone: Asia/Bangkok\n")
        for given, label in (({}, "UTC+7"), ({"timezone": {"name": "Asia/Tokyo"}}, "UTC+9")):
            self.path.write_text(json.dumps({**given, "paths": {"hermes_cli": "off"}}), encoding="utf-8")
            out = subprocess.run([sys.executable, "-c", "from hermes_dashboard.collectors import codex_quota\n"
                                  "from hermes_dashboard import common\ncodex_quota._snapshot()\nprint(common.tz_label())"], capture_output=True, text=True,
                                 cwd=str(Path(__file__).resolve().parent.parent), env={**os.environ, "HERMES_HOME": str(self.home)})
            self.assertEqual(out.stdout.strip(), label, out.stderr)

    def test_a_name_that_is_not_a_zone_is_refused(self):
        self.open({})
        self.assertIn("timezone", self.st.save_settings({"timezone.name": "Mars/Olympus"}) or "")
        self.assertEqual(self.saved(), {})


class Chats(Case):
    def test_the_chats_are_there_already(self):
        self.answer("openai-codex", "gpt-5.6-terra", 0.0, "included", chat="-7", calls=5)
        form = self.open({"chats": {"names": {"-9": "Old club", "-7": "Home, sweet"}}})
        self.assertIn("Home", self.words)
        at = {v: k.rpartition(".")[2] for k, v in form.sent().items() if re.fullmatch(r"chats\.names\.__k\.\d+", k)}
        self.assertEqual(set(at), {"-7", "-9"}, "one that was silent for a month keeps its name")
        value = f"chats.names.__v.{at['-7']}"
        self.assertEqual(form.sent()[value], "Home, sweet")
        self.assertEqual(self.save(form.sent(**{value: "Us"}))["chats"]["names"], {"-9": "Old club", "-7": "Us"})
        self.assertEqual(self.save(self.look().sent(**{value: ""}))["chats"]["names"], {"-9": "Old club"}, "empty: the name of the messenger")


class LanguagesAndTabs(Case):
    def test_languages(self):
        form = self.open({"i18n": {"default": "en", "languages": ["en", "ru", "zh-CN"]}})
        self.assertEqual(form.kinds["i18n.languages.zh"], "checkbox")
        sent = {k: v for k, v in form.sent(**{"i18n.default": "ru"}).items() if k != "i18n.languages.en"}
        saved = self.save(sent)["i18n"]
        self.assertEqual((saved["default"], sorted(saved["languages"])), ("ru", ["ru", "zh"]))
        self.assertEqual(self.st.cfg.languages, ["ru", "zh"])

    def test_a_tab_that_cannot_be_built_is_not_offered(self):
        form = self.open({})
        self.assertNotIn("views.memory_map", form.sent())
        self.assertIn("changed only in the file on the server", self.words)
        form = self.open({"memory_map": {"plugin_dir": "plugins/holographic"}, "paths": {"venv_python": "/opt/py"}})
        self.assertEqual(form.sent()["views.memory_map"], "0")
        self.assertIs(self.save(form.sent(**{"views.memory_map": "1"}))["views"]["memory_map"], True)


class SaveAndRefresh(Case):
    def post(self, **fields) -> dict:
        body = urlencode({"_csrf": self.st.token, "lang": "en", **fields}).encode()
        h = settings.Handler.__new__(settings.Handler)
        h.state, h.path, h.rfile, h.wfile = self.st, "/", io.BytesIO(body), io.BytesIO()
        h.headers = {"Content-Length": str(len(body)), "Content-Type": "application/x-www-form-urlencoded"}
        sent = {}
        h.send_response = lambda code, *a: sent.__setitem__("code", code)
        h.send_header, h.end_headers = sent.__setitem__, lambda: None
        h.do_POST()
        return sent

    def health(self) -> dict:
        h = settings.Handler.__new__(settings.Handler)
        h.state, h.path, h.headers, got = self.st, "/health", {}, []
        h._send = lambda body, *a, **k: got.append(json.loads(body))
        h.do_GET()
        return got[0]

    def wait(self) -> dict:
        end = time.time() + 20
        while self.health()["building"] and time.time() < end:
            time.sleep(0.02)
        return self.health()

    def test_one_button_saves_and_rebuilds(self):
        self.open({})
        seen = []
        with mock.patch.object(settings.subprocess, "run", side_effect=lambda *a, **k: seen.append(self.saved()) or
                               types.SimpleNamespace(returncode=0, stdout="", stderr="wrote")):
            self.assertEqual(self.post(action="save_settings", then="rebuild", **{"agent.name": "New"})["code"], 303)
            self.assertIs(self.wait()["failed"], False)
        self.assertEqual(seen, [{"agent": {"name": "New"}}], "the build reads what was just saved")

    def test_the_page_says_how_old_the_dashboard_is(self):
        site = self.home / "site"
        self.yaml(YAML + "timezone: UTC\n")
        self.open({"paths": {"out_dir": str(site)}, "timezone": {"name": "X", "offset_hours": 7, "label": "X"}})
        self.assertIn("has not been built yet", self.words)
        self.assertIn("has not been built yet", self.health()["updated"])
        site.mkdir()
        (site / "index.html").write_text("x", encoding="utf-8")
        os.utime(site / "index.html", (datetime(2026, 12, 31, 7, tzinfo=timezone.utc).timestamp(),) * 2)
        self.look()
        self.assertIn("Dashboard updated 31.12 14:00.", self.words)
        self.assertIn("31.12 14:00", self.health()["updated"])

    def test_a_refused_save_does_not_rebuild(self):
        self.open({})
        with mock.patch.object(self.st, "rebuild") as rebuild:
            self.post(action="save_settings", then="rebuild", **{"providers.primary.subscription_usd_month": "twenty"})
        rebuild.assert_not_called()
        self.look()
        self.assertIn("twenty", self.words)

    def test_a_save_during_a_build_is_built_too(self):
        self.open({})
        seen = []

        def slow(*a, **k):
            seen.append(self.saved().get("agent", {}).get("name"))
            time.sleep(0.2)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        with mock.patch.object(settings.subprocess, "run", side_effect=slow):
            for name in ("One", "Two", "Three"):
                self.post(action="save_settings", then="rebuild", **{"agent.name": name})
            self.wait()
        self.assertEqual(seen[-1], "Three")
        self.assertLessEqual(len(seen), 2, "not once per click")

    def test_the_cron_build_in_the_way_is_waited_for(self):
        self.open({})
        answers = ["[build] another build holds x — skipping this run\n", "wrote index.html\n"]
        with mock.patch.object(settings.subprocess, "run", side_effect=lambda *a, **k: types.SimpleNamespace(
                returncode=0, stdout="", stderr=answers.pop(0))), mock.patch.object(settings, "LOCK_WAIT_S", 0):
            self.post(action="rebuild")
            self.assertIs(self.wait()["failed"], False)
        self.assertEqual(answers, [], "it is not done while the pages are the old ones")

    def test_a_build_that_never_got_its_turn_is_not_called_done(self):
        self.open({})
        busy = types.SimpleNamespace(returncode=0, stdout="", stderr="[build] another build holds x — skipping this run\n")
        with mock.patch.object(settings.subprocess, "run", return_value=busy), mock.patch.object(settings, "LOCK_WAIT_S", 0):
            self.post(action="rebuild")
            self.assertIs(self.wait()["failed"], True)

    def test_a_save_at_the_very_end_of_a_build_is_not_forgotten(self):
        """Between the last look at "once more?" and "not running" there was a gap."""
        self.open({})
        builds, state = [], self.st

        class Late(settings.State):
            armed = True

            def __setattr__(self, name, value):
                if name == "build_running" and value is False and Late.armed and "token" in self.__dict__:
                    Late.armed = False
                    late = threading.Thread(target=late_save)
                    late.start()
                    late.join(0.3)          # it either gets in before the flag falls or waits for it
                super().__setattr__(name, value)

        def late_save():
            with state.lock:
                state.rebuild()
        state.__class__ = Late
        with mock.patch.object(settings.subprocess, "run", side_effect=lambda *a, **k: builds.append(1) or
                               types.SimpleNamespace(returncode=0, stdout="", stderr="")):
            self.post(action="rebuild")
            end = time.time() + 5
            while len(builds) < 2 and time.time() < end:
                time.sleep(0.02)
            self.wait()
        self.assertEqual(len(builds), 2)

    def test_a_failed_build_is_not_called_done(self):
        self.open({})
        with mock.patch.object(settings.subprocess, "run", return_value=types.SimpleNamespace(returncode=1, stdout="", stderr="Boom")):
            self.post(action="rebuild")
            self.assertIs(self.wait()["failed"], True)
        self.look()
        self.assertIn("The last update failed", self.words)
        self.assertIn("Boom", self.words)


class ARealBrowser(Case):
    def ask(self, method: str, body: str = "", **headers):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), type("Quiet", (settings.Handler,), {"state": self.st, "log_message": lambda *a: None,
                                                                                    "_host_info": lambda self: HOST}))
        thread = threading.Thread(target=srv.handle_request)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=20)
            self.origin = f"http://127.0.0.1:{srv.server_port}"
            if headers.get("Origin") == "own":
                headers["Origin"] = self.origin
            conn.request(method, "/", body, {"Content-Type": "application/x-www-form-urlencoded", **headers} if body else headers)
            answer = conn.getresponse()
            answer.read()
            conn.close()
            return answer
        finally:
            thread.join()
            srv.server_close()

    def test_a_form_of_the_page_is_accepted_and_a_foreign_one_is_not(self):
        """A browser that is told to send no referrer hides the origin of a form as well ("Origin: null", Fetch standard,
        "append a request Origin header"): the page refused every save of its own."""
        self.open({})
        body = urlencode({"_csrf": self.st.token, "action": "save_settings", "agent.name": "New"})
        policy = self.ask("GET").getheader("Referrer-Policy")
        self.assertIn(policy, ("no-referrer", "same-origin", "strict-origin", "strict-origin-when-cross-origin"))
        for origin in ("null", "https://evil.example", "http://127.0.0.1.evil.example"):
            self.assertEqual(self.ask("POST", body, Origin=origin).status, 403, origin)
        self.assertEqual(self.saved(), {})
        self.assertEqual(self.ask("POST", body, Origin="null" if policy == "no-referrer" else "own").status, 303)
        self.assertEqual(self.saved(), {"agent": {"name": "New"}})


class InEveryLanguage(Case):
    def test_the_words_are_there(self):
        self.answer("stepfun", "step-9", None, calls=4)
        self.yaml(YAML + RESERVES)
        for lang, said in (("ru", "задано тобой"), ("zh", "由你设定")):
            i18n._missing.clear()
            self.open(ReservesByHand.HAND, lang)
            self.assertEqual({k for k in i18n.missing() if re.search("[a-z]", k)}, set(), lang)     # not "$/1M"
            self.assertIn(said, self.words)


if __name__ == "__main__":
    unittest.main()
