#!/usr/bin/env python3
"""Period phrases for fuel questions ("past month" is 30 days, "last month" is the calendar month)."""
import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "boat-chat"))
import app
import query_planner

NOW = dt.datetime(2026, 12, 23, 9, 0, tzinfo=app.LOCAL_TZ)


class _Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def _summary(days=365, window=None, **_kwargs):
    label = window["label"] if window else f"last {days} days"
    return {"available": True, "label": label, "running_minutes": 600,
            "totals": {"distance_nm": 212.0, "fuel_gallons": 151.0, "fuel_liters": 571.6},
            "economy": {"nm_per_gallon": 1.4, "gallons_per_nm": 0.71}, "sample_counts": {"matched_minutes": 600},
            "start_local": window.get("start_local") if window else None,
            "stop_local": window.get("stop_local") if window else None,
            "first_running_sample_local": "example start", "last_running_sample_local": "example stop"}


class FuelPeriodTests(unittest.TestCase):
    def collect(self, message):
        with mock.patch.object(app.dt, "datetime", _Clock), \
             mock.patch.object(app, "fuel_economy_summary", side_effect=_summary) as economy, \
             mock.patch.object(app, "fuel_usage_summary", return_value={}) as usage:
            context = app.collect_context(message)
        return context, economy, usage

    def test_this_past_month_is_a_period_not_a_clarification(self):
        for phrase in ("this past month", "the past month", "past month", "past week", "past year"):
            with self.subTest(phrase=phrase):
                kind = app.classify_question(f"show me fuel economy for {phrase}")
                self.assertTrue(kind["fuel_economy"])
                self.assertFalse(kind["fuel_economy_needs_window"])

    def test_past_month_is_thirty_days_in_planner_and_fuel_window(self):
        expected = app.resolve_fuel_usage_window("last 30 days", NOW)
        for phrase, days in (("this past month", 30), ("the past month", 30), ("past month", 30), ("past week", 7), ("past year", 365)):
            with self.subTest(phrase=phrase):
                planned = query_planner.resolve_time_window(phrase, NOW)
                self.assertEqual(f"last {days} days", planned["label"])
                self.assertEqual(NOW - dt.timedelta(days=days), planned["start"])
                window = app.resolve_fuel_usage_window(phrase, NOW)
                self.assertEqual(NOW - dt.timedelta(days=days), window["start"])
                if days == 30:
                    self.assertEqual(expected["cache_key"], window["cache_key"])
                    self.assertEqual(expected["label"], window["label"])

    def test_last_month_is_the_previous_calendar_month(self):
        window = app.resolve_fuel_usage_window("fuel economy last month", NOW)
        self.assertEqual((dt.date(2026, 11, 1), dt.date(2026, 12, 1)), (window["start"].date(), window["stop"].date()))
        january = app.resolve_fuel_usage_window("last month", NOW.replace(year=2027, month=1, day=15))
        self.assertEqual((dt.date(2026, 12, 1), dt.date(2027, 1, 1)), (january["start"].date(), january["stop"].date()))

    def test_this_month_runs_from_the_first_to_now(self):
        window = app.resolve_fuel_usage_window("this month", NOW)
        self.assertEqual(dt.date(2026, 12, 1), window["start"].date())
        self.assertEqual(NOW, window["stop"])

    def test_economy_branch_uses_the_named_window(self):
        for message, label in (("fuel economy last month", "last month"), ("fuel economy this month", "this month"),
                               ("show me fuel economy for this past month", "last 30 days"),
                               ("fuel economy last year", "last year")):
            with self.subTest(message=message):
                _context, economy, _usage = self.collect(message)
                self.assertEqual(label, economy.call_args.kwargs["window"]["label"])

    def test_economy_without_a_period_still_asks(self):
        context, economy, _usage = self.collect("what is my fuel economy?")
        economy.assert_not_called()
        self.assertIn("What time window", app.generate_answer("what is my fuel economy?", context))

    def test_usage_this_past_month_uses_thirty_days(self):
        _context, _economy, usage = self.collect("how much fuel did I use this past month?")
        self.assertEqual(NOW - dt.timedelta(days=30), usage.call_args.args[0]["start"])

    def test_strict_returns_none_and_default_stays_seven_days(self):
        self.assertIsNone(app.resolve_fuel_usage_window("fuel economy", NOW, strict=True))
        self.assertEqual("last 7 days", app.resolve_fuel_usage_window("fuel economy", NOW)["label"])

    def test_scenario_one_is_answered_without_a_model(self):
        message = "show me fuel economy for this past month"
        context, _economy, _usage = self.collect(message)
        with mock.patch.object(app, "call_model") as model:
            answer = app.generate_answer(message, context)
        model.assert_not_called()
        self.assertIn("last 30 days", answer)
        self.assertIn("1.4 NM/gal", answer)

    def test_scenario_one_lists_the_readings_it_used(self):
        def economy(**kwargs):
            return {**_summary(**kwargs), "last_running_sample_utc": "2026-12-22T20:00:00Z"}

        with mock.patch.object(app, "fuel_economy_summary", side_effect=economy):
            context = app.collect_context("show me fuel economy for this past month")
        labels = [row["label"] for row in app.answer_experience(context)["evidence"]]
        self.assertIn("Fuel used", labels)
        self.assertIn("Distance", labels)

    def test_window_from_tool_covers_enum_and_range(self):
        expected = {"today": "today", "last_7_days": "last 7 days", "last_month": "last month",
                    "this_month": "this month", "last_30_days": "last 30 days", "last_365_days": "last 365 days"}
        for name, label in expected.items():
            with self.subTest(name=name):
                window = app.window_from_tool(name, NOW)
                self.assertEqual(label, window["label"])
                self.assertEqual({"label", "cache_key", "start", "stop", "start_local", "stop_local", "start_utc", "stop_utc"}, set(window))
        ranged = app.window_from_tool("2026-11-01/2026-11-30", NOW)
        self.assertEqual("range:2026-11-01:2026-11-30", ranged["cache_key"])
        self.assertEqual((dt.date(2026, 11, 1), dt.date(2026, 12, 1)), (ranged["start"].date(), ranged["stop"].date()))
        self.assertEqual(NOW, app.window_from_tool("2026-12-23/2026-12-23", NOW)["stop"])
        for bad in ("last_90_days", "2026-11-30/2026-11-01", "2027-01-01/2027-01-02", "2026-13-01/2026-13-02", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app.window_from_tool(bad, NOW)


if __name__ == "__main__":
    unittest.main()
