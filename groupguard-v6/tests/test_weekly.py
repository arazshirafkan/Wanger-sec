"""Tests for the pure part of the weekly timer posts: day / time / time-zone words and the
arithmetic of "this week's Thursday" (no Telegram, no network).

Run from the project folder:   python -m unittest discover -s tests -v
"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import commands  # noqa: E402
import config  # noqa: E402
import state as state_mod  # noqa: E402
import weekly  # noqa: E402

TEHRAN = timezone(timedelta(hours=3, minutes=30))
THU, SAT, MON = 3, 5, 0


def at(y, m, d, hh=0, mm=0, tz=TEHRAN):
    return datetime(y, m, d, hh, mm, tzinfo=tz).timestamp()


class DayWordTests(unittest.TestCase):
    def test_persian_and_english_days(self):
        self.assertEqual(weekly.parse_day("پنجشنبه"), THU)
        self.assertEqual(weekly.parse_day("پنج‌شنبه"), THU)           # with the half-space
        self.assertEqual(weekly.parse_day("Thursday"), THU)
        self.assertEqual(weekly.parse_day("thu"), THU)
        self.assertEqual(weekly.parse_day("شنبه"), SAT)
        self.assertEqual(weekly.parse_day("یکشنبه"), 6)
        self.assertEqual(weekly.parse_day("یک‌شنبه"), 6)
        self.assertEqual(weekly.parse_day("دوشنبه"), MON)
        self.assertEqual(weekly.parse_day("سه‌شنبه"), 1)
        self.assertEqual(weekly.parse_day("چهارشنبه"), 2)
        self.assertEqual(weekly.parse_day("جمعه"), 4)

    def test_plural_form_and_arabic_letters(self):
        self.assertEqual(weekly.parse_day("پنجشنبه‌ها"), THU)
        self.assertEqual(weekly.parse_day("يکشنبه"), 6)               # Arabic ي

    def test_not_a_day(self):
        for word in ("", None, "12:12", "کانال", "روز", "ساعت"):
            self.assertIsNone(weekly.parse_day(word))

    def test_a_day_written_as_two_words(self):
        self.assertEqual(weekly.join_day_words(["پنج", "شنبه", "12:12"]), ["پنجشنبه", "12:12"])
        self.assertEqual(weekly.join_day_words(["@c", "سه", "شنبه"]), ["@c", "سهشنبه"])
        self.assertEqual(weekly.join_day_words(["شنبه"]), ["شنبه"])
        self.assertEqual(weekly.join_day_words(["یک", "شنبه"]), ["یکشنبه"])

    def test_timer_commands_are_known_in_persian_and_english(self):
        for text, name in (("/تایمر @c پنجشنبه 12:12", "addsched"), ("/addsched @c", "addsched"),
                           ("/تایمرها", "scheds"), ("/حذف‌تایمر 1", "rmsched"), ("/ویرایش‌تایمر 1", "editsched"),
                           ("/tz رم", "tz"), ("/منطقه‌زمانی", "tz"), ("/اول‌هفته شنبه", "weekstart"),
                           ("/checkdst", "checkdst"), ("/بررسی", "checkdst")):
            cmd = commands.parse(text)
            self.assertIsNotNone(cmd, text)
            self.assertEqual(cmd.name, name, text)


class TimeWordTests(unittest.TestCase):
    def test_times(self):
        self.assertEqual(weekly.parse_time("12:12"), (12, 12))
        self.assertEqual(weekly.parse_time("۱۲:۱۲"), (12, 12))        # Persian digits
        self.assertEqual(weekly.parse_time("9.05"), (9, 5))
        self.assertEqual(weekly.parse_time("0:00"), (0, 0))
        self.assertEqual(weekly.parse_time("23:59"), (23, 59))

    def test_bad_times(self):
        for word in ("24:00", "12:60", "12", "1212", "ab:cd", "", None, "12:5", "-1:00"):
            self.assertIsNone(weekly.parse_time(word), word)

    def test_format(self):
        self.assertEqual(weekly.fmt_time(9, 5), "09:05")


class TimeZoneTests(unittest.TestCase):
    def test_cities_names_and_offsets(self):
        self.assertEqual(weekly.resolve_tz("تهران")[1], "Asia/Tehran")
        self.assertEqual(weekly.resolve_tz("رم")[1], "Europe/Rome")
        self.assertEqual(weekly.resolve_tz("لس آنجلس")[1], "America/Los_Angeles")
        self.assertEqual(weekly.resolve_tz("Europe/Rome")[1], "Europe/Rome")
        self.assertEqual(weekly.resolve_tz("europe/rome")[1], "Europe/Rome")
        self.assertEqual(weekly.resolve_tz("america/new_york")[1], "America/New_York")
        self.assertEqual(weekly.resolve_tz("UTC")[1], "UTC")
        tz, name = weekly.resolve_tz("+3:30")
        self.assertEqual(name, "UTC+03:30")
        self.assertEqual(tz.utcoffset(None), timedelta(hours=3, minutes=30))
        self.assertEqual(weekly.resolve_tz("-5")[1], "UTC-05:00")
        self.assertEqual(weekly.resolve_tz("UTC+03:30")[1], "UTC+03:30")      # a canonical name is understood again

    def test_garbage(self):
        for word in ("", None, "foo", "../../etc/passwd", "+15", "Europe/Nowhere", "x" * 100, "+3:75"):
            self.assertIsNone(weekly.resolve_tz(word), word)

    def test_tehran_works_without_a_time_zone_database(self):
        with mock.patch.object(weekly, "ZoneInfo", None):
            tz, name = weekly.resolve_tz("تهران")
        self.assertEqual(name, "Asia/Tehran")
        self.assertEqual(tz.utcoffset(None), timedelta(hours=3, minutes=30))
        with mock.patch.object(weekly, "ZoneInfo", None):
            self.assertIsNone(weekly.resolve_tz("Europe/Rome"))          # needs the database

    def test_labels(self):
        self.assertEqual(weekly.tz_label("Asia/Tehran"), "به وقت تهران")
        self.assertEqual(weekly.tz_label("Europe/Rome"), "به وقت Europe/Rome")


class WeekTests(unittest.TestCase):
    def test_week_start(self):
        thu = date(2026, 11, 26)                          # a Thursday
        self.assertEqual(weekly.week_start(thu, SAT), date(2026, 11, 21))
        self.assertEqual(weekly.week_start(date(2026, 11, 21), SAT), date(2026, 11, 21))   # the Saturday itself
        self.assertEqual(weekly.week_start(date(2026, 11, 20), SAT), date(2026, 11, 14))   # the Friday before
        self.assertEqual(weekly.week_start(thu, MON), date(2026, 11, 23))
        self.assertEqual(weekly.week_start(date(2026, 11, 29), MON), date(2026, 11, 23))   # Sunday

    def test_the_moment_of_a_week(self):
        occ = weekly.occurrence(date(2026, 11, 21), THU, SAT, (12, 12), TEHRAN)
        self.assertEqual(occ, datetime(2026, 11, 26, 12, 12, tzinfo=TEHRAN))
        # weeks that start on Monday: Thursday is the fourth day
        occ = weekly.occurrence(date(2026, 11, 23), THU, MON, (12, 12), TEHRAN)
        self.assertEqual(occ.date(), date(2026, 11, 26))
        # the day before the first day is the LAST day of the week
        occ = weekly.occurrence(date(2026, 11, 21), 4, SAT, (8, 0), TEHRAN)       # Friday
        self.assertEqual(occ.date(), date(2026, 11, 27))

    def test_plan_on_the_morning_of_the_day(self):
        now = at(2026, 11, 26, 4, 55)                      # Thursday 04:55 - the very time of this request
        p = weekly.plan(now, THU, (12, 12), TEHRAN, SAT)
        self.assertEqual(p["week"], "2026-11-21")
        self.assertEqual(p["at"], at(2026, 11, 26, 12, 12))
        self.assertTrue(p["future"])

    def test_plan_in_the_middle_of_the_week_and_after_the_moment(self):
        p = weekly.plan(at(2026, 11, 23, 10), THU, (12, 12), TEHRAN, SAT)            # Monday
        self.assertTrue(p["future"])
        self.assertEqual(p["at"], at(2026, 11, 26, 12, 12))
        p = weekly.plan(at(2026, 11, 26, 13, 0), THU, (12, 12), TEHRAN, SAT)         # Thursday afternoon
        self.assertFalse(p["future"])
        self.assertEqual(p["week"], "2026-11-21")
        p = weekly.plan(at(2026, 11, 28, 0, 5), THU, (12, 12), TEHRAN, SAT)          # next Saturday
        self.assertEqual(p["week"], "2026-11-28")                                    # a new week
        self.assertEqual(p["at"], at(2026, 12, 3, 12, 12))
        self.assertTrue(p["future"])

    def test_too_close_counts_as_late(self):
        near = at(2026, 11, 26, 12, 11) + 30           # 12:11:30 for 12:12:00 -> only 30 seconds away
        self.assertFalse(weekly.plan(near, THU, (12, 12), TEHRAN, SAT, margin=120)["future"])
        self.assertTrue(weekly.plan(at(2026, 11, 26, 12, 0), THU, (12, 12), TEHRAN, SAT, margin=120)["future"])

    def test_next_publish(self):
        before = weekly.next_publish(at(2026, 11, 26, 4, 55), THU, (12, 12), TEHRAN, SAT)
        self.assertEqual(before, at(2026, 11, 26, 12, 12))
        after = weekly.next_publish(at(2026, 11, 26, 13, 0), THU, (12, 12), TEHRAN, SAT)
        self.assertEqual(after, at(2026, 12, 3, 12, 12))

    def test_week_start_timestamp(self):
        self.assertEqual(weekly.week_start_ts(at(2026, 11, 26, 4, 55), TEHRAN, SAT), at(2026, 11, 21, 0, 0))

    def test_daylight_saving_follows_the_wall_clock(self):
        rome = weekly.resolve_tz("رم")[0]
        winter = weekly.occurrence(date(2026, 1, 3), THU, SAT, (12, 12), rome)     # Thursday 2026-01-08
        summer = weekly.occurrence(date(2026, 7, 4), THU, SAT, (12, 12), rome)     # Thursday 2026-07-09
        self.assertEqual(winter.astimezone(timezone.utc).hour, 11)                 # UTC+1
        self.assertEqual(summer.astimezone(timezone.utc).hour, 10)                 # UTC+2
        self.assertEqual((winter.hour, winter.minute), (12, 12))
        self.assertEqual((summer.hour, summer.minute), (12, 12))

    def test_fmt_when(self):
        text = weekly.fmt_when(at(2026, 11, 26, 12, 12), TEHRAN, "Asia/Tehran")
        self.assertEqual(text, "پنج‌شنبه 2026-11-26 ساعت 12:12 (به وقت تهران)")


class StateAndConfigTests(unittest.TestCase):
    def test_timers_survive_a_save_and_load_and_numbers_are_not_reused(self):
        st = state_mod.State()
        a = st.add_schedule({"chan": -100123, "day": 3, "time": "12:12"})
        b = st.add_schedule({"chan": -100124, "day": 4, "time": "09:00"})
        self.assertEqual((a, b), (1, 2))
        st.remove_schedule(b)
        self.assertEqual(st.add_schedule({"chan": -100125, "day": 1, "time": "10:10"}), 3)   # not 2 again
        again = state_mod.State.from_json(st.to_json())
        self.assertEqual(sorted(again.schedules), [1, 3])
        self.assertEqual(again.schedules[1]["time"], "12:12")
        self.assertEqual(again.add_schedule({"chan": 1, "day": 1, "time": "01:00"}), 4)

    def test_an_old_state_file_without_timers_still_loads(self):
        st = state_mod.State.from_json('{"v": 2, "admins": {"5": "x"}}')
        self.assertEqual(st.schedules, {})

    def test_timezone_setting(self):
        env = {"API_ID": "1", "API_HASH": "h", "TG_SESSION": "s", "OWNER_ID": "5"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(config, "load_dotenv", lambda *a: None):
            self.assertEqual(config.load_config().timezone, "Asia/Tehran")
        with mock.patch.dict(os.environ, dict(env, TIMEZONE="Europe/Rome"), clear=True), \
                mock.patch.object(config, "load_dotenv", lambda *a: None):
            self.assertEqual(config.load_config().timezone, "Europe/Rome")
        with mock.patch.dict(os.environ, dict(env, TIMEZONE="رم"), clear=True), \
                mock.patch.object(config, "load_dotenv", lambda *a: None):
            self.assertEqual(config.load_config().timezone, "Europe/Rome")
        with mock.patch.dict(os.environ, dict(env, TIMEZONE="Nowhere/Land"), clear=True), \
                mock.patch.object(config, "load_dotenv", lambda *a: None):
            with self.assertRaises(config.ConfigError):
                config.load_config()


if __name__ == "__main__":
    unittest.main()
