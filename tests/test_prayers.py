"""Compared with times published by aladhan.com for the same places, days and methods."""
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from alfred import prayers


@pytest.mark.parametrize("day,latitude,longitude,method,hanafi,zone,published", [
    (date(2026, 12, 28), 30.05, 31.25, "Egypt (General Authority of Survey)", False, "Africa/Cairo", "05:17 06:50 11:56 14:45 17:03 18:26"),
    (date(2026, 6, 21), 51.5083, -0.1253, "Muslim World League", False, "Europe/London", "02:31 04:43 13:02 17:25 21:22 23:27"),
    (date(2026, 3, 15), 40.7142, -74.0064, "North America (ISNA)", True, "America/New_York", "05:53 07:08 13:05 17:16 19:03 20:18"),
    (date(2026, 12, 28), 21.4225, 39.8262, "Umm al-Qura, Makkah", False, "Asia/Riyadh", "05:35 06:57 12:22 15:26 17:47 19:17"),
    (date(2026, 9, 1), 24.8667, 67.05, "Karachi", True, "Asia/Karachi", "04:55 06:13 12:32 17:04 18:51 20:09"),
    (date(2026, 10, 15), -33.8667, 151.2167, "Muslim World League", False, "Australia/Sydney", "04:48 06:14 12:41 16:17 19:08 20:30")])
def test_published_times(day, latitude, longitude, method, hanafi, zone, published):
    found = prayers.times(day, latitude, longitude, method, hanafi)
    for (name, moment), want in zip(found.items(), published.split(), strict=True):
        local = moment.astimezone(ZoneInfo(zone))
        hour, minute = map(int, want.split(":"))
        assert abs(local.hour * 60 + local.minute - hour * 60 - minute) <= 1, (name, f"{local:%H:%M}", want)


def test_no_sunrise_near_the_pole():
    assert prayers.times(date(2026, 12, 21), 69.65, 18.96, "Muslim World League") is None


def test_places_and_first_guess():
    assert prayers.places()["Africa/Cairo"] == (30.05, 31.25, "EG")
    assert prayers.places()["America/New_York"] == (40.7142, -74.0064, "US")
    assert prayers.method_for("EG").startswith("Egypt") and prayers.method_for("GB") == "Muslim World League"
    assert prayers.home()["method"] in prayers.METHODS


@pytest.mark.parametrize("day,published", [(date(2026, 12, 28), 19), (date(2026, 3, 15), 26), (date(2026, 10, 15), 4)])
def test_islamic_date_is_within_a_day(day, published):
    assert abs(int(prayers.hijri(day).split()[0]) - published) <= 1
