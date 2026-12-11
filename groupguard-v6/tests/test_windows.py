"""Durations, clock times and daily windows (windows.py)."""
import os
import sys
import unittest
from datetime import timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import windows as w  # noqa: E402


class DurationTests(unittest.TestCase):
    def test_units(self):
        self.assertEqual(w.parse_duration("2h"), 7200)
        self.assertEqual(w.parse_duration("30m"), 1800)
        self.assertEqual(w.parse_duration("45s"), 45)
        self.assertEqual(w.parse_duration("1d"), 86400)
        self.assertEqual(w.parse_duration("2w"), 14 * 86400)

    def test_persian_words_and_digits(self):
        self.assertEqual(w.parse_duration("۲ساعت"), 7200)
        self.assertEqual(w.parse_duration("۳۰ دقیقه"), 1800)
        self.assertEqual(w.parse_duration("1 روز"), 86400)
        self.assertEqual(w.parse_duration("2 hours"), 7200)

    def test_a_bare_number_uses_the_default_unit(self):
        self.assertEqual(w.parse_duration("90"), 90 * 60)
        self.assertEqual(w.parse_duration("90", "s"), 90)
        self.assertEqual(w.parse_duration("2", "h"), 7200)

    def test_zero_is_a_duration(self):
        self.assertEqual(w.parse_duration("0"), 0)
        self.assertEqual(w.parse_duration("0h"), 0)

    def test_garbage_is_not(self):
        for bad in ("", "h", "abc", "2x", "-5m", "1.5h", "2h30", "m5", None):
            self.assertIsNone(w.parse_duration(bad), bad)

    def test_too_long_is_not_accepted(self):
        self.assertIsNone(w.parse_duration("9999999d"))
        self.assertIsNone(w.parse_duration("400d"))
        self.assertEqual(w.parse_duration("365d"), 365 * 86400)

    def test_formatting(self):
        self.assertEqual(w.fmt_duration(20), "20 ثانیه")
        self.assertEqual(w.fmt_duration(120), "2 دقیقه")
        self.assertEqual(w.fmt_duration(7200), "2 ساعت")
        self.assertEqual(w.fmt_duration(5400), "1 ساعت و 30 دقیقه")
        self.assertEqual(w.fmt_duration(90000), "1 روز و 1 ساعت")

    def test_formatting_edges(self):
        # nothing, and less than nothing, is «0 seconds» (never «1» and never an empty text)
        self.assertEqual(w.fmt_duration(0), "0 ثانیه")
        self.assertEqual(w.fmt_duration(-5), "0 ثانیه")
        self.assertEqual(w.fmt_duration(0.4), "0 ثانیه")
        # a minute starts at exactly 60 seconds; 59.6 rounds up to it
        self.assertEqual(w.fmt_duration(59), "59 ثانیه")
        self.assertEqual(w.fmt_duration(59.6), "1 دقیقه")
        self.assertEqual(w.fmt_duration(60), "1 دقیقه")
        self.assertEqual(w.fmt_duration(90), "1 دقیقه و 30 ثانیه")
        # seconds only matter for short times; minutes only for times under a day
        self.assertEqual(w.fmt_duration(3601), "1 ساعت")
        self.assertEqual(w.fmt_duration(3661), "1 ساعت و 1 دقیقه")
        self.assertEqual(w.fmt_duration(86400 + 60), "1 روز")
        self.assertEqual(w.fmt_duration(2 * 86400), "2 روز")


class ClockTests(unittest.TestCase):
    def test_clock_times(self):
        self.assertEqual(w.parse_clock("21:30"), 21 * 60 + 30)
        self.assertEqual(w.parse_clock("9"), 540)
        self.assertEqual(w.parse_clock("۰۹:۰۵"), 545)
        self.assertEqual(w.parse_clock("0:00"), 0)
        self.assertEqual(w.parse_clock("23:59"), 1439)

    def test_not_a_time(self):
        for bad in ("24:00", "12:60", "abc", "", "1:2", "12:345", None):
            self.assertIsNone(w.parse_clock(bad), bad)

    def test_window(self):
        self.assertEqual(w.parse_window("23:00-07:00"), (1380, 420))
        self.assertEqual(w.parse_window("23 تا 7"), (1380, 420))
        self.assertEqual(w.parse_window("۰۹:۰۰ - ۱۷:۳۰"), (540, 1050))
        self.assertEqual(w.parse_window("1-5"), (60, 300))

    def test_not_a_window(self):
        for bad in ("", "23:00", "23:00-23:00", "a-b", "1-2-3", "25-3", None):
            self.assertIsNone(w.parse_window(bad), bad)

    def test_in_window_without_and_with_midnight(self):
        day = (540, 1050)                       # 09:00-17:30
        self.assertTrue(w.in_window(day, 540))
        self.assertTrue(w.in_window(day, 1049))
        self.assertFalse(w.in_window(day, 1050))
        self.assertFalse(w.in_window(day, 100))
        night = (1380, 420)                     # 23:00-07:00
        self.assertTrue(w.in_window(night, 1380))
        self.assertTrue(w.in_window(night, 0))
        self.assertTrue(w.in_window(night, 419))
        self.assertFalse(w.in_window(night, 420))
        self.assertFalse(w.in_window(night, 720))
        self.assertFalse(w.in_window(night, 1379))

    def test_seconds_to_the_end(self):
        night = (1380, 420)
        self.assertEqual(w.seconds_to_end(night, 1400.0), (420 + 1440 - 1400) * 60)   # before midnight
        self.assertEqual(w.seconds_to_end(night, 60.0), (420 - 60) * 60)               # after midnight

    def test_the_end_itself_is_a_whole_day_away_never_zero(self):
        # at the very minute the window ends the answer is «tomorrow's end», not 0 (a zero would be a busy loop)
        self.assertEqual(w.seconds_to_end((1380, 420), 420.0), 86400.0)
        self.assertEqual(w.seconds_to_end((540, 1050), 1050.0), 86400.0)
        self.assertEqual(w.seconds_to_end((540, 1050), 1049.5), 30.0)

    def test_seconds_to_the_start(self):
        night = (1380, 420)
        self.assertEqual(w.seconds_to_start(night, 1400.0), 0.0)
        self.assertEqual(w.seconds_to_start(night, 720.0), (1380 - 720) * 60)
        day = (540, 1050)
        self.assertEqual(w.seconds_to_start(day, 1100.0), (540 + 1440 - 1100) * 60)

    def test_seconds_to_the_start_in_the_last_minute_before_it(self):
        day = (540, 1050)
        self.assertEqual(w.seconds_to_start(day, 539.5), 30.0)             # not «tomorrow»
        self.assertEqual(w.seconds_to_start(day, 538.0), 120.0)
        self.assertEqual(w.seconds_to_start(day, 540.0), 0.0)               # the start minute itself is inside
        self.assertEqual(w.seconds_to_start(day, 1050.0), (540 + 1440 - 1050) * 60)    # right at the end

    def test_formatting(self):
        self.assertEqual(w.fmt_window((1380, 420)), "23:00-07:00")
        self.assertEqual(w.fmt_clock(545), "09:05")

    def test_minute_of_day_uses_the_given_zone(self):
        tz = timezone(timedelta(hours=3, minutes=30))
        # 2026-12-01 00:00:00 UTC = 03:30 there
        ts = 1796083200.0
        self.assertAlmostEqual(w.minute_of_day(ts, tz), 3 * 60 + 30)
        self.assertAlmostEqual(w.minute_of_day(ts + 30, tz), 3 * 60 + 30.5)


if __name__ == "__main__":
    unittest.main()
