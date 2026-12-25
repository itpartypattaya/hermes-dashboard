"""«Will the quota last until the reset»: the history of readings and the projection made from it.

The snapshots have the fields hermes_dashboard/collectors/codex_quota.py writes
(_snapshot_to_dict), the history lines the ones quota_history.record() writes.
Times are counted from the current moment, as in a real build.
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_usage, quota_history  # noqa: E402

MIN = 60
HEADER = "at,key,used,reset_at"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class QuotaCase(HomeCase):
    conf = {"timezone": {"offset_hours": 7},
            "providers": {"primary": {"id": "openai-codex", "label": "Codex", "quota_cache": "cache/codex_quota.json"}}}

    def setUp(self):
        super().setUp()
        self.now = float(int(self.now))
        self.csv = self.home / "cache" / "dashboard-quota-history.csv"
        self.reset = self.now + 4 * DAY

    def snapshot(self, *windows, ago: float = 0) -> None:
        """windows: (key, used, reset epoch or None[, what the provider calls it])."""
        at = self.now - ago
        out = []
        for key, used, reset, *upstream in windows:
            out.append({"key": key, "label": {"session": "session window", "weekly": "weekly window"}[key],
                        "upstream_label": upstream[0] if upstream else key.title(),
                        "used_percent": round(used, 1), "remaining_percent": round(100.0 - used, 1),
                        "reset_at": None if reset is None else iso(reset),
                        "reset_local": None if reset is None else "01.01 00:00",
                        "reset_in_h": None if reset is None else round((reset - at) / HOUR, 1)})
        (self.home / "cache" / "codex_quota.json").write_text(
            json.dumps({"fetched_at": iso(at), "plan": "Plus", "windows": out}, indent=2), encoding="utf-8")

    def readings(self, *points, key: str = "weekly") -> None:
        """Builds one after another: (hours ago, used[, reset])."""
        for ago_h, used, *reset in points:
            self.snapshot((key, used, reset[0] if reset else self.reset), ago=ago_h * HOUR)
            quota_history.record()

    def one(self) -> dict:
        items = quota_history.forecast(self.now)
        self.assertEqual(len(items), 1)
        return items[0]

    def card(self) -> str:
        with mock.patch.object(gen_usage.time, "time", return_value=self.now):
            return text(gen_usage.quota_card())

    def lines(self) -> list:
        return self.csv.read_text(encoding="utf-8").splitlines()


class HistoryTests(QuotaCase):
    def test_each_new_reading_is_one_line_per_window(self):
        self.snapshot(("session", 20.0, self.now + HOUR), ("weekly", 37.0, None), ago=60)
        quota_history.record()
        self.assertEqual(self.lines(), [HEADER, f"{iso(self.now - 60)},session,20.0,{iso(self.now + HOUR)}",
                                        f"{iso(self.now - 60)},weekly,37.0,"])

    def test_the_same_snapshot_again_adds_nothing(self):
        """The collector got no answer, so the build meets the previous snapshot once more."""
        self.readings((1, 10), (0.5, 11))
        before = self.csv.read_bytes()
        quota_history.record()
        self.assertEqual(self.csv.read_bytes(), before)
        self.assertEqual(len(self.lines()), 3)

    def test_readings_older_than_35_days_are_dropped(self):
        self.csv.write_text(f"{HEADER}\n{iso(self.now - 36 * DAY)},weekly,5.0,\n{iso(self.now - 34 * DAY)},weekly,6.0,\n",
                            encoding="utf-8")
        self.readings((0, 10))
        self.assertEqual([ln.split(",")[2] for ln in self.lines()[1:]], ["6.0", "10.0"])

    def test_the_history_goes_on_after_a_month_without_readings(self):
        """The collector was silent for so long that every old line has gone."""
        self.csv.write_text(f"{HEADER}\n{iso(self.now - 36 * DAY)},weekly,5.0,\n", encoding="utf-8")
        self.snapshot(("weekly", 5, None), ago=36 * DAY)
        quota_history.record()
        self.assertEqual(self.lines(), [HEADER])
        self.readings((0, 10))
        self.assertEqual([ln.split(",")[2] for ln in self.lines()[1:]], ["10.0"])

    def test_a_line_cut_in_the_middle_costs_only_itself(self):
        self.readings((30, 10), (20, 20), (10, 30))
        whole = self.csv.read_text(encoding="utf-8")
        for rest in (f"{iso(self.now - 5 * HOUR)},weekly,9", f"{iso(self.now - 5 * HOUR)},weekly,99.0,2026-1",
                     f"{iso(self.now - 5 * HOUR)[:13]}", '"', "\x00\x00\x00"):
            with self.subTest(rest=rest):
                self.csv.write_text(whole + rest, encoding="utf-8")
                self.readings((0, 40))
                self.assertEqual([ln.split(",")[2] for ln in self.lines()], ["used", "10.0", "20.0", "30.0", "40.0"])
                self.assertIs(self.one()["enough"], False)

    def test_a_file_with_a_bom_and_windows_line_ends_is_still_read(self):
        """Opened in an editor and saved."""
        self.readings((30, 10), (20, 20))
        self.csv.write_bytes(b"\xef\xbb\xbf" + self.csv.read_bytes().replace(b"\n", b"\r\n"))
        self.readings((0, 40))
        self.assertEqual([ln.split(",")[2] for ln in self.lines()], ["used", "10.0", "20.0", "40.0"])

    def _left_alone(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            quota_history.record()
        self.assertIn("left as it is", err.getvalue())
        self.assertNotIn(str(self.home), err.getvalue())
        self.assertIsNone(self.one()["enough"])
        self.assertIn("history of readings cannot be read", self.card())
        self.assertNotIn("Too early", self.card(), "waiting longer will not help here")

    def test_only_a_header_with_a_bom_is_an_empty_history(self):
        self.csv.write_text("\ufeff" + HEADER + "\n", encoding="utf-8")
        self.readings((1, 10.0))
        self.assertEqual(len(self.lines()), 2)

    def test_a_file_that_cannot_be_opened_is_left_alone(self):
        self.readings((30, 10), (20, 20), (10, 30))
        before = self.csv.read_bytes()
        self.snapshot(("weekly", 40, self.reset))
        real = Path.read_text

        def denied(path, *a, **kw):
            if path.name == self.csv.name:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *a, **kw)

        with mock.patch.object(Path, "read_text", denied):
            self._left_alone()
        self.assertEqual(self.csv.read_bytes(), before)

    def test_a_file_saved_by_a_spreadsheet_in_its_own_way_is_left_alone(self):
        self.readings((30, 10), (20, 20), (10, 30))
        ours = self.csv.read_text(encoding="utf-8")
        self.snapshot(("weekly", 40, self.reset))
        for foreign in (ours.replace(",", ";").encode("utf-8"), ours.encode("utf-16")):
            self.csv.write_bytes(foreign)
            self._left_alone()
            self.assertEqual(self.csv.read_bytes(), foreign)

    def test_a_disk_that_refuses_the_write_does_not_stop_the_build(self):
        self.snapshot(("weekly", 40, self.reset))
        err = io.StringIO()
        with mock.patch.object(quota_history, "atomic_write", side_effect=OSError(28, "No space left", str(self.csv))), \
                contextlib.redirect_stderr(err):
            quota_history.record()
        self.assertIn("was not saved", err.getvalue())
        self.assertNotIn(str(self.home), err.getvalue())

    def test_without_a_snapshot_there_is_neither_history_nor_forecast(self):
        quota_history.record()
        self.assertFalse(self.csv.exists())
        self.assertIsNone(quota_history.forecast(self.now))
        (self.home / "cache" / "codex_quota.json").write_text('{"fetched_at": "2026', encoding="utf-8")
        quota_history.record()
        self.assertFalse(self.csv.exists())
        self.assertIsNone(quota_history.forecast(self.now))


class ForecastTests(QuotaCase):
    def test_a_pace_that_does_not_last_names_the_moment(self):
        """10% → 40% in 30 hours is 1% an hour: the remaining 60% end in 60 hours, the reset is in 96."""
        self.readings((30, 10), (15, 20), (0, 40))
        self.assertEqual(self.one(), {"key": "weekly", "label": "weekly window", "left": 60.0, "reset": self.reset,
                                      "runs_out": self.now + 60 * HOUR, "enough": False, "since": self.now - 30 * HOUR})

    def test_a_pace_that_lasts_is_enough(self):
        self.readings((30, 10), (15, 15), (0, 20))    # 80% more would take 240 hours
        self.assertEqual((self.one()["enough"], self.one()["runs_out"]), (True, None))
        self.assertIn("enough until the reset", self.card())
        self.assertIn("not a promise", self.card())

    def test_an_end_minutes_before_the_reset_is_within_the_error(self):
        # 1% an hour, 48% left and 48 h 5 min to go
        self.reset = self.now + 48 * HOUR + 5 * MIN
        self.readings((52, 0.0), (26, 26.0), (0, 52.0))
        self.assertEqual((self.one()["enough"], self.one()["runs_out"]), (True, None))

    def test_nothing_used_since_the_first_reading_is_enough(self):
        self.readings((30, 40), (15, 40), (0, 40))
        self.assertEqual((self.one()["enough"], self.one()["runs_out"]), (True, None))

    def test_a_reset_time_that_shifts_a_little_is_the_same_window(self):
        self.readings((30, 10, self.reset - 4 * MIN), (15, 20, self.reset + 3 * MIN), (0, 40, self.reset + 7))
        self.assertEqual(self.one()["since"], self.now - 30 * HOUR)
        self.assertAlmostEqual(self.one()["runs_out"], self.now + 60 * HOUR, delta=1)

    def test_readings_before_a_reset_do_not_count(self):
        """The previous week ended at 5%, below what is used now: only its reset time tells it apart."""
        self.reset = self.now + 5 * DAY
        self.readings((70, 1, self.now - 2 * DAY), (60, 5, self.now - 2 * DAY), (40, 10), (20, 30), (0, 50))
        self.assertEqual(self.one()["since"], self.now - 40 * HOUR)
        self.assertEqual(self.one()["runs_out"], self.now + 50 * HOUR)

    def test_a_quota_given_back_early_starts_the_count_again(self):
        """The provider returned the quota without moving the reset time."""
        self.readings((60, 50), (50, 80), (40, 10), (20, 30), (0, 50))
        self.assertEqual(self.one()["since"], self.now - 40 * HOUR)
        self.assertEqual(self.one()["runs_out"], self.now + 50 * HOUR)

    def test_a_window_nobody_has_used_yet_is_not_a_long_history(self):
        """Until the first request the reset moves along with the clock: seven days from every reading."""
        self.readings(*[(h / 2, 0, self.now - h / 2 * HOUR + 7 * DAY) for h in range(100, -1, -1)])
        self.assertIsNone(self.one()["enough"])
        self.assertEqual(self.one()["since"], self.now)

    def test_one_busy_working_day_is_not_a_pace(self):
        """Eight hours of work, 40% gone: by the straight line it ends tonight, though the night is quiet."""
        self.readings((8, 10), (6, 20), (4, 30), (2, 40), (0, 50))
        self.assertEqual((self.one()["enough"], self.one()["runs_out"]), (None, None))
        card = self.card()
        self.assertIn("Too early to forecast", card)
        since = datetime.fromtimestamp(self.now - 8 * HOUR, timezone(timedelta(hours=7)))
        self.assertIn("since " + since.strftime("%a %d.%m %H:%M"), card)

    def test_how_long_to_watch_depends_on_what_is_left_until_the_reset(self):
        """A quarter of the time left, but at least an hour and at most a day."""
        for left_h, span_h, spoken in ((40, 9.9, False), (40, 10.1, True), (160, 23.9, False), (160, 24, True),
                                       (2, 0.9, False), (2, 1, True)):
            with self.subTest(left_h=left_h, span_h=span_h):
                self.csv.unlink(missing_ok=True)
                self.reset = self.now + left_h * HOUR
                self.readings((span_h, 10), (span_h / 2, 11), (0, 12))
                self.assertEqual(self.one()["enough"] is not None, spoken)

    def test_two_readings_are_not_a_pace(self):
        self.readings((30, 10), (0, 40))
        self.assertIsNone(self.one()["enough"])

    def test_the_five_hour_window_and_the_week_are_judged_separately(self):
        five = self.now + 2 * HOUR
        for ago_h, session, week in ((30, 90, 10), (15, 70, 11), (2, 20, 12), (1, 50, 12), (0, 80, 13)):
            at = self.now - ago_h * HOUR
            reset = five if ago_h <= 2 else at + HOUR
            self.snapshot(("session", session, reset), ("weekly", week, self.reset), ago=ago_h * HOUR)
            quota_history.record()
        session, week = quota_history.forecast(self.now)
        self.assertEqual((session["key"], session["enough"], session["runs_out"]), ("session", False, self.now + 40 * MIN))
        self.assertEqual((week["key"], week["enough"], week["runs_out"]), ("weekly", True, None))
        card = self.card()
        self.assertLess(card.index("runs out on"), card.index("weekly window"))
        self.assertGreater(card.index("enough until the reset"), card.index("weekly window"))

    def test_several_weekly_windows_do_not_mix(self):
        """Anthropic: a week for all models and one for Opus; the collector gives both the key "weekly"
        (agent/account_usage.py v1.1.0: "Current week", "Opus week")."""
        for ago_h, everything, opus in ((30, 10, 50), (15, 15, 50), (0, 20, 50)):
            self.snapshot(("weekly", everything, self.reset - DAY, "Current week"),
                          ("weekly", opus, self.reset - DAY, "Opus week"), ago=ago_h * HOUR)
            quota_history.record()
        first, second = quota_history.forecast(self.now)
        self.assertEqual((first["left"], first["enough"], first["since"]), (80.0, True, self.now - 30 * HOUR))
        self.assertEqual((second["left"], second["enough"], second["since"]), (50.0, True, self.now - 30 * HOUR))
        self.assertEqual((first["key"], second["key"]), ("weekly", "weekly"))

    def test_the_reading_on_the_page_counts_even_if_it_was_not_saved(self):
        self.readings((30, 10), (15, 20))
        self.snapshot(("weekly", 40, self.reset))
        self.assertEqual(self.one()["runs_out"], self.now + 60 * HOUR)

    def test_an_unknown_reset_gives_no_forecast(self):
        self.readings((30, 10, None), (15, 20, None), (0, 40, None))
        self.assertEqual((self.one()["enough"], self.one()["runs_out"], self.one()["reset"]), (None, None, None))
        self.assertIn("time of the next reset is not known", self.card())

    def test_an_empty_quota_is_not_enough_and_needs_no_forecast(self):
        self.readings((0, 100))
        self.assertEqual((self.one()["left"], self.one()["enough"], self.one()["runs_out"]), (0.0, False, None))
        card = self.card()
        self.assertIn("0% free", card)
        for said in ("orecast", "pace"):
            self.assertNotIn(said, card)


class CardTests(QuotaCase):
    def test_the_moment_is_printed_in_the_owners_time(self):
        """24.12.2026 11:00 UTC is Thursday 18:00 in Pattaya; the reset is two days and six hours later."""
        end = datetime(2026, 12, 24, 11, tzinfo=timezone.utc).timestamp()
        self.now = end - 60 * HOUR
        self.reset = end + 54 * HOUR
        with mock.patch.object(quota_history.time, "time", return_value=self.now):
            self.readings((30, 10), (15, 20), (0, 40))
            card = self.card()
        self.assertIn("At the current pace it runs out on Thu 24.12 18:00, 2 d 6 h before the reset", card)
        self.assertIn("a projection, not a promise", card)

    def test_the_attention_block_can_lead_to_the_card(self):
        self.readings((0, 40))
        self.assertIn('id="quota"', gen_usage.quota_card())

    def test_an_old_snapshot_has_no_forecast(self):
        self.readings((40, 10), (20, 20), (4, 40))
        self.assertEqual((self.one()["enough"], self.one()["runs_out"], self.one()["left"]), (None, None, 60.0))
        card = self.card()
        self.assertIn("old snapshot", card)
        for said in ("orecast", "pace"):
            self.assertNotIn(said, card)

    def test_an_old_snapshot_of_an_empty_quota_says_nothing_about_now(self):
        self.readings((4, 100))
        self.assertIsNone(self.one()["enough"])

    def test_a_window_that_has_reset_since_the_snapshot_has_no_forecast(self):
        self.reset = self.now - 10 * MIN
        self.readings((4, 80), (2, 90), (1, 100))
        self.assertIsNone(self.one()["enough"], "the quota that ran out belongs to the previous window")
        self.assertIn("has reset since", self.card())
        self.assertNotIn("orecast", self.card())

    def test_an_end_that_is_already_behind_is_not_announced_as_ahead(self):
        """The last reading is two hours old and had one hour left at that pace."""
        self.readings((32, 39), (17, 69), (2, 98))
        self.assertLess(self.one()["runs_out"], self.now)
        self.assertIn("should have run out by now", self.card())
        self.assertNotIn("runs out on", self.card())


if __name__ == "__main__":
    unittest.main()
