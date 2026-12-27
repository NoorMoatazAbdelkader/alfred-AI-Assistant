import json
from datetime import datetime, timedelta

import pytest

from alfred import actions
from alfred.daily import Daily
from alfred.pc import Pc

CAIRO = {"place": "Africa/Cairo", "latitude": 30.05, "longitude": 31.25, "method": "Egypt (General Authority of Survey)"}
QUIET = CAIRO | {"prayer_reminders": False, "water_every": 0, "meals": [], "workout_time": ""}


def at(hour, minute=0, day=28):  # a Monday; Fajr 5:17, Dhuhr 11:56, Asr 14:45, Maghrib 17:03 in Cairo
    return datetime(2026, 12, day, hour, minute).astimezone()


@pytest.fixture
def make(tmp_path):
    def make(**config):
        return Daily({"daily": {k: v for k, v in config.items()}}, lambda: None, path=tmp_path / "daily.json")
    return make


@pytest.fixture
def cairo(monkeypatch):
    """The expected clock times below only hold on a PC set to Cairo time."""
    if datetime(2026, 12, 28).astimezone().utcoffset() != timedelta(hours=2):
        pytest.skip("not on Cairo time")


def test_prayer_reminders(make, cairo):
    d = make(**QUIET | {"prayer_reminders": True, "early": 10})
    assert d.due(at(14, 30)) is None
    assert d.due(at(14, 36))["title"] == "Asr in 9 minutes"
    assert d.due(at(14, 37)) is None  # once only
    now = d.due(at(14, 45))
    assert (now["title"], now["detail"], now["key"]) == ("Time for Asr", "Maghrib is at 5:03 PM", "prayer:asr")
    d.answer("prayer:asr", "later", at(14, 46))
    assert d.due(at(14, 55)) is None
    assert d.due(at(14, 56))["title"] == "Time for Asr"
    d.answer("prayer:asr", "yes", at(15))
    assert [p["done"] for p in d.view(at(15))["prayers"]] == [False, False, False, True, False, False]
    assert d.view(at(15))["next"]["name"] == "Maghrib"


def test_later_does_not_reach_past_the_next_prayer(make, cairo):
    d = make(**QUIET | {"prayer_reminders": True, "early": 0})
    assert d.due(at(14, 45))
    d.answer("prayer:asr", "later", at(16, 58))
    assert d.due(at(17, 9))["title"] == "Time for Maghrib"


def test_friday_and_after_isha(make, cairo):
    d = make(**QUIET)
    assert d.view(at(9, day=25))["prayers"][2]["name"] == "Jumu'ah"
    assert d.view(at(23))["next"]["id"] == "tomorrow" and d.view(at(23))["next"]["at"] > at(23).timestamp()


def test_old_reminders_are_not_shown_after_a_late_start(make, cairo):
    d = make(**QUIET | {"prayer_reminders": True, "early": 10})
    assert d.due(at(13)) is None


def test_adjusted_to_the_mosque(make, cairo):
    d = make(**QUIET | {"adjust": {"fajr": 0, "dhuhr": 4, "asr": 0, "maghrib": 0, "isha": 0}})
    assert d.view(at(9))["prayers"][2]["time"] == "12:00 PM"


def test_vitamins_together_and_only_on_their_days(make):
    vitamins = [{"id": "a", "name": "D3", "time": "09:00", "days": [0]}, {"id": "b", "name": "Omega 3", "time": "09:00", "days": list(range(7))},
                {"id": "c", "name": "Zinc", "time": "21:00", "days": list(range(7))}]
    d = make(**QUIET, vitamins=vitamins)
    one = d.due(at(9))
    assert one["detail"] == "D3, Omega 3"
    d.answer(one["key"], "yes", at(9, 1))
    assert [v["done"] for v in d.view(at(9, 2))["vitamins"]] == [True, True, False]
    d.answer(one["key"], "yes", at(9, 3))  # a second answer must not untick them
    assert [v["done"] for v in d.view(at(9, 4))["vitamins"]] == [True, True, False]
    assert [v["name"] for v in d.view(at(9, day=29))["vitamins"]] == ["Omega 3", "Zinc"]


def test_walk_after_a_meal(make):
    meals = [{"id": "m2", "name": "Lunch", "time": "14:00"}]
    d = make(**QUIET | {"meals": meals, "walk_after": 10, "walk_minutes": 15})
    d.mark("meal", "m2", at(13))
    assert d.due(at(13, 9)) is None
    one = d.due(at(13, 10))
    assert (one["title"], one["detail"], one["yes"]) == ("Time for a 15 minute walk", "After lunch", "Start walk")
    d.answer(one["key"], "yes", at(13, 12))
    assert d.view(at(13, 20))["meals"][0]["state"] == "walking"
    assert d.due(at(13, 20)) is None
    assert d.view(at(13, 27))["meals"][0]["state"] == "done"
    assert d.due(at(13, 27))["title"] == "Walk finished"
    assert d.due(at(14, 10)) is None  # nothing more for this lunch


def test_walk_reminder_at_the_usual_time_and_stopping_early(make):
    d = make(**QUIET | {"meals": [{"id": "m2", "name": "Lunch", "time": "14:00"}]})
    one = d.due(at(14, 10))
    d.answer(one["key"], "yes", at(14, 11))
    d.mark("meal", "m2", at(14, 15))  # done early
    assert d.due(at(14, 30)) is None
    d.mark("meal", "m2", at(14, 31))
    assert d.view(at(14, 32))["meals"][0]["state"] == ""


def test_water(make):
    d = make(**QUIET | {"water_every": 90, "water_goal": 500})
    assert d.due(at(8, 59)) is None
    one = d.due(at(9))
    assert one["detail"] == "0 of 500 ml today"
    d.answer("water", "later", at(9, 1))
    d.mark("water", "250", at(9, 5))
    assert d.due(at(9, 12)) is None  # already drank, so Later is over
    assert d.due(at(10, 35))["detail"] == "250 of 500 ml today"
    assert d.due(at(12)) is None and d.due(at(12, 6))  # nobody answered: again after 90 minutes
    d.mark("water", "", at(12, 7))
    assert d.view(at(12, 7))["water"]["ml"] == 500
    assert d.due(at(15)) is None  # goal reached
    d.mark("water", "-1", at(15))
    assert d.view(at(15))["water"]["ml"] == 250


def test_workout_and_bedtime(make):
    d = make(**QUIET | {"workout_time": "18:00", "workout": ["Push: bench 4x8, dips"] + [""] * 6, "bedtime": "00:30"})
    one = d.due(at(18))
    assert (one["title"], one["detail"]) == ("Workout: Push", "bench 4x8, dips")
    assert d.due(at(18, 1)) is None
    assert d.due(at(0, 30, day=29))["title"] == "Time to sleep"  # still Monday's evening
    assert d.due(at(18, day=29)) is None  # rest day


def test_the_day_ends_at_night_and_todos_move_along(make, tmp_path):
    d = make(**QUIET)
    d.mark("water", "300", at(22))
    d.mark("add_todo", "  Buy   milk ", at(22))
    d.mark("add_todo", "Call home", at(22))
    d.mark("todo", d.view(at(22))["todos"][0]["id"], at(22))
    assert d.view(at(1, day=29))["water"]["ml"] == 300
    again = make(**QUIET)  # after a restart
    assert again.view(at(23))["todos"][0] | {"id": ""} == {"id": "", "text": "Buy milk", "done": True}
    fresh = again.view(at(9, day=29))
    assert fresh["water"]["ml"] == 0 and [t["text"] for t in fresh["todos"]] == ["Call home"]
    assert json.loads((tmp_path / "daily.json").read_text())["day"] == "2026-12-29"


@pytest.mark.parametrize("bad", [
    {"water_goal": "lots"}, {"latitude": 95}, {"method": "x"}, {"workout_time": "25:00"}, {"walk_minutes": 0},
    {"vitamins": [{"id": "a", "name": " ", "time": "09:00", "days": [1]}]}, {"vitamins": [{"id": "a", "name": "D", "time": "", "days": [1]}]},
    {"vitamins": [{"id": "a", "name": "D", "time": "09:00", "days": []}]}, {"meals": [{"name": "x"}]}, {"nonsense": 1}, {"workout": ["x"]},
    {"water_from": "22:00", "water_to": "09:00"}])
def test_wrong_settings_change_nothing(make, bad):
    d = make()
    before = d.config
    assert d.configure(bad)
    assert d.config == before


def test_good_settings_are_kept(make):
    d = make()
    assert d.configure({"water_goal": "3000", "hanafi": True, "workout": ["Legs: squats"] + [""] * 6, **CAIRO}) == ""
    assert d.config["water_goal"] == 3000 and d.config["workout"][0] == "Legs: squats" and d.config["meals"][1]["name"] == "Lunch"


def test_a_damaged_file_does_not_stop_the_app(make, tmp_path):
    (tmp_path / "daily.json").write_text("{oops")
    assert make().view()["water"]["ml"] == 0


def test_spoken_requests(do, make):
    do.context.daily = d = make(**CAIRO, vitamins=[{"id": "a", "name": "Vitamin D3", "time": "09:00", "days": list(range(7))}])
    do.context.pc = Pc()
    assert "250 of 2000" in do("log_water")
    assert "550 of 2000" in do("log_water", ml="300 ml")
    for name in ("D3", "D3", "all", ""):  # said twice is still taken
        do("log_done", kind="vitamin", name=name)
    do("log_done", kind="prayer", name="dhuhr")
    do("log_done", kind="meal", name="lunch")
    assert "lunch" in do("start_walk", meal="")
    do("start_walk", meal="Dinner")
    do("add_todo", text="Buy milk")
    do("log_done", kind="todo", name="milk")
    do("log_workout"), do("log_workout")
    v = d.view()
    assert v["vitamins"][0]["done"] and v["prayers"][2]["done"] and v["todos"][0]["done"] and v["workout"]["done"]
    assert [m["state"] for m in v["meals"]] == ["", "walking", "walking"]
    for name in ("", "sunrise", "zzz"):
        with pytest.raises(actions.Refused, match="Nothing was saved"):
            do("log_done", kind="prayer", name=name)
    with pytest.raises(actions.Refused):
        do("log_water", ml="a lot")
    with pytest.raises(actions.Refused):
        do("start_walk", meal="")
    assert "Vitamin D3" in do("my_day") and "Processor" in do("pc_status")
