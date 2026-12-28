"""The user's own cards on the dashboard. The day is Tuesday 14 July 2026, away from any prayer time where it matters."""
from datetime import datetime, timedelta, timezone

import pytest

from alfred import actions, cards
from alfred.daily import Daily

NOW = datetime(2026, 7, 14, 11, 0, tzinfo=timezone(timedelta(hours=3))).astimezone()
ALL = list(range(7))
START = {
    "checklist": {"items": [{"id": "a", "name": "Stretch", "time": "", "days": ALL}, {"id": "b", "name": "Read a book", "time": "", "days": ALL}]},
    "counter": {"unit": "pages", "step": 5, "goal": 30, "every": 0, "from": "09:00", "to": "22:00"},
    "list": {}, "note": {}, "countdown": {"date": "2026-07-20", "time": ""}, "timer": {"minutes": 25},
    "week": {"text": ["Maths, Lab"] * 7, "time": ""}, "links": {"items": [{"id": "a", "name": "Videos", "target": "youtube.com"}]}}


@pytest.fixture
def daily(tmp_path):
    """Only the user's own cards: the ones Alfred comes with are hidden, so they do not remind."""
    settings = {"daily": {}}
    daily = Daily(settings, lambda: None, lambda: None, tmp_path / "daily.json")
    daily.reopen = lambda: Daily(settings, lambda: None, lambda: None, tmp_path / "daily.json")
    daily.arrange([{"id": name, "shown": False, "wide": 1, "tall": False} for name in cards.BUILT_IN])
    return daily


def add(daily, kind, title=None, **changes):
    assert daily.save_card({"id": f"{kind}1", "type": kind, "title": title or f"My {kind}"} | START[kind] | changes) == ""


def card(daily, kind, now=NOW):
    return next(c for c in daily.view(now)["cards"] if c["id"] == f"{kind}1")


def due(daily, now=NOW):
    found = daily.due(now)
    return found and (found["title"], found["key"])


def test_a_dashboard_from_before_is_the_same(tmp_path):
    daily = Daily({"daily": {"water_goal": 1500}}, lambda: None, lambda: None, tmp_path / "daily.json")
    assert [(c["id"], c["shown"], c["wide"], c["tall"]) for c in daily.view(NOW)["cards"]] == [(name, True, 1, False) for name in cards.BUILT_IN]
    assert daily.about_cards() == "" and daily.not_needed() == {"log_amount", "start_timer"}


def test_arrange(daily):
    add(daily, "note")
    daily.arrange([{"id": "note1", "shown": True, "wide": 3, "tall": True}, {"id": "gone", "shown": True, "wide": 1, "tall": False}])
    found = daily.view(NOW)["cards"]
    assert [c["id"] for c in found] == ["note1", *cards.BUILT_IN]  # what was left out stays, after the others
    assert (found[0]["wide"], found[0]["tall"], found[0]["title"]) == (3, True, "My note")


def test_every_kind_can_be_added_changed_and_removed(daily):
    for kind in cards.KINDS:
        add(daily, kind)
        add(daily, kind, title=f"New {kind}")
        assert card(daily, kind)["title"] == f"New {kind}"
    assert len(daily.reopen().view(NOW)["cards"]) == len(cards.BUILT_IN) + len(cards.KINDS)
    for kind in cards.KINDS:
        daily.remove_card(f"{kind}1")
    daily.remove_card("water")
    assert [c["id"] for c in daily.view(NOW)["cards"]] == list(cards.BUILT_IN)


def test_removing_a_card_removes_what_was_in_it(daily):
    for kind, what, value in (("note", "note", "secret"), ("list", "list.add", "secret"), ("counter", "counter", "5")):
        add(daily, kind)
        daily.mark(what, f"{kind}1:{value}", NOW)
        daily.remove_card(f"{kind}1")
    assert "secret" not in daily._path.read_text("utf-8")
    add(daily, "counter")
    assert card(daily, "counter")["total"] == 0


def test_a_new_day(daily):
    for kind in ("checklist", "counter", "list", "note"):
        add(daily, kind)
    for what, name in (("checklist", "checklist1:a"), ("counter", "counter1:"), ("counter", "counter1:2.5"), ("list.add", "list1:Milk: 2 litres"),
                       ("list.add", "list1:Bread"), ("note", "note1:One\nTwo: three")):
        daily.mark(what, name, NOW)
    daily.mark("list.tick", f"list1:{card(daily, 'list')['items'][0]['id']}", NOW)
    assert [i["done"] for i in card(daily, "checklist")["items"]] == [True, False]
    assert card(daily, "counter")["total"] == 7.5
    assert [(i["text"], i["done"]) for i in card(daily, "list")["items"]] == [("Milk: 2 litres", True), ("Bread", False)]
    daily.mark("counter.undo", "counter1", NOW)
    assert card(daily.reopen(), "counter")["total"] == 5

    tomorrow = NOW + timedelta(days=1)
    assert not any(i["done"] for i in card(daily, "checklist", tomorrow)["items"])
    assert card(daily, "counter", tomorrow)["total"] == 0
    assert [i["text"] for i in card(daily, "list", tomorrow)["items"]] == ["Bread"]
    assert card(daily.reopen(), "note", tomorrow)["text"] == "One\nTwo: three"


def test_reminders(daily):
    line = {"id": "a", "name": "Stretch", "time": "10:59", "days": [1]}
    add(daily, "checklist", items=[line])
    found = due(daily)
    assert found == ("Stretch", "checklist:checklist1:a")
    daily.answer(found[1], "yes", NOW)
    assert card(daily, "checklist")["items"][0]["done"] and not due(daily)
    add(daily, "checklist", items=[line | {"days": [2]}, line | {"id": "b", "time": "11:30"}])
    assert not due(daily)
    daily.remove_card("checklist1")

    add(daily, "counter", every=60)
    found = due(daily)
    assert found == ("My counter", "counter:counter1")
    daily.answer(found[1], "yes", NOW)
    assert card(daily, "counter")["total"] == 5
    assert not due(daily, NOW + timedelta(minutes=59)) and due(daily, NOW + timedelta(minutes=61))
    daily.mark("counter", "counter1:25", NOW)
    assert not due(daily, NOW + timedelta(minutes=61))  # the goal is reached
    daily.remove_card("counter1")

    add(daily, "week", time="10:58", text=["", "Maths", "", "", "", "", ""])
    assert due(daily) == ("My week", "week:week1")
    daily.arrange([{"id": "week1", "shown": False, "wide": 1, "tall": False}])
    assert not due(daily)  # hidden, so quiet


def test_timer(daily):
    add(daily, "timer", title="Study")
    daily.mark("timer", "timer1:", NOW)
    assert card(daily.reopen(), "timer")["until"] == NOW.timestamp() + 25 * 60
    assert not due(daily, NOW + timedelta(minutes=24))
    end = NOW + timedelta(minutes=25, seconds=1)
    found = due(daily, end)
    assert found == ("Study finished", "timer:timer1")
    daily.answer(found[1], "yes", end)
    assert not due(daily, end) and not card(daily, "timer", end)["until"]
    daily.mark("timer", "timer1:", end)  # again, on the same day
    assert due(daily, end + timedelta(minutes=26))
    daily.mark("timer", "timer1:", end + timedelta(minutes=27))
    daily.mark("timer", "timer1:", end + timedelta(minutes=28))  # stopped
    assert not due(daily, end + timedelta(minutes=60))


def test_countdown(daily):
    add(daily, "countdown", title="Exam", date="2026-07-14", time="10:55")
    assert due(daily)[0] == "Exam"
    add(daily, "countdown", title="Exam", date="2026-07-14", time="10:59")
    assert due(daily)[0] == "Exam" and not due(daily)  # changed on the same day, so it counts again
    add(daily, "countdown", title="Exam", date="2026-07-15", time="")
    assert not due(daily)
    assert "Exam: in 1 day, on 2026-07-15" in daily.summary(NOW)
    assert due(daily, NOW + timedelta(days=1)) [0] == "Today: Exam"


@pytest.mark.parametrize(("kind", "changes", "words"), [
    ("note", {"title": "  "}, "name"), ("note", {"title": "water"}, "already a card"), ("note", {"id": "water"}, "cannot be changed"),
    ("note", {"id": "a:b"}, "not filled in"), ("note", {"type": "script"}, "what kind"), ("note", {"wide": 9}, "width"),
    ("counter", {"step": 0}, "One press"), ("counter", {"step": "nan"}, "One press"), ("counter", {"goal": "inf"}, "goal"),
    ("counter", {"every": 2}, "5 minutes"), ("counter", {"from": "22:00", "to": "09:00"}, "later"), ("counter", {"from": ""}, "needs a time"),
    ("countdown", {"date": ""}, "Choose a date"), ("countdown", {"date": "0001-01-01"}, "between"), ("countdown", {"time": "25:00"}, "time"),
    ("timer", {"minutes": 0}, "minutes"), ("week", {"text": ["a"]}, "seven"), ("checklist", {"items": None}, "not filled in"),
    ("checklist", {"items": [{"id": "a", "name": "", "time": "", "days": ALL}]}, "name"),
    ("checklist", {"items": [{"id": "a", "name": "Run", "time": "", "days": []}]}, "at least one day"),
    ("checklist", {"items": [{"id": str(i), "name": "Run", "time": "", "days": ALL} for i in range(21)]}, "too many"),
    *[("links", {"items": [{"id": "a", "name": "X", "target": bad}]}, words) for bad, words in (
        ("", "needs a website"), ("calc", "is not a website"), ("javascript:alert(1)", "is not a website"), ("file:///C:/Windows", "is not a website"),
        ("C:\\no\\such\\file.txt", "was not found"), ("https://a b", "is not a website"))],
])
def test_wrong_input_is_explained_and_not_kept(daily, kind, changes, words):
    before = daily.config["cards"]
    assert words in daily.save_card({"id": "x1", "type": kind, "title": "Mine"} | START[kind] | changes)
    assert daily.config["cards"] == before


def test_shortcuts(daily, tmp_path):
    file = tmp_path / "my notes.txt"
    file.write_text("x")
    add(daily, "links", items=[{"id": "a", "name": "Site", "target": "example.com/a?b=c"}, {"id": "b", "name": "File", "target": f'"{file}"'}])
    assert daily.link("links1", "a") == "https://example.com/a?b=c" and daily.link("links1", "b") == str(file)
    assert daily.link("links1", "c") is None and daily.link("water", "a") is None
    file.unlink()
    add(daily, "note")  # a shortcut to something that is gone does not stop other changes
    assert daily.configure({"water_goal": 1500}) == ""


def test_marks_for_cards_that_are_not_there(daily):
    add(daily, "note")
    for what, name in (("note", "other:x"), ("counter", "note1:5"), ("checklist", "note1:a"), ("list.add", "water:x"), ("water.x", "water:1"), ("", "")):
        daily.mark(what, name, NOW)
    assert card(daily, "note")["text"] == ""


def test_too_many_cards(daily):
    for i in range(cards.MAX_CARDS - len(cards.BUILT_IN)):
        assert daily.save_card({"id": f"n{i}", "type": "note", "title": f"Note {i}"}) == ""
    assert "is the most" in daily.save_card({"id": "last", "type": "note", "title": "Last"})


def test_spoken_requests(daily):
    context = actions.Context({"server": "", "server_port": 22}, None, None)
    context.daily = daily
    for kind in ("checklist", "counter", "list", "timer"):
        add(daily, kind)
    do = lambda action, /, **args: actions.run(context, action, args)
    assert "Stretch: marked as done" in do("log_done", kind="other", name="stretch")
    do("log_done", kind="todo", name="Stretch")  # a mixed-up kind; and saying it twice does not undo it
    now = datetime.now().astimezone()
    assert card(daily, "checklist", now)["items"][0]["done"]
    assert "Today: 10 of 30 pages" in do("log_amount", card="my counter", amount="10 pages")
    assert "Today: 15 of 30 pages" in do("log_amount", card="pages")
    assert "Added to My list: Milk" in do("add_todo", text="Milk", card="my list")
    do("add_todo", text="Eggs")  # the to-do card is hidden, so the only list is meant
    assert [i["text"] for i in card(daily, "list", now)["items"]] == ["Milk", "Eggs"]
    assert "for 25 minutes" in do("start_timer", card="timer") and "already running" in do("start_timer", card="timer")
    for name, args in (("log_amount", dict(card="coffee", amount="1")), ("log_amount", dict(card="my counter", amount="many")),
                       ("log_amount", dict(card="my counter", amount="0")), ("log_done", dict(kind="other", name="swim"))):
        with pytest.raises(actions.Refused, match="Nothing was saved"):
            do(name, **args)
    summary = do("my_day")
    assert "My counter: 15 of 30 pages today" in summary and "Water" not in summary and "Next prayer" not in summary
