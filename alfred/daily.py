"""The day: prayers, water, vitamins, meals and walks, workout, to-dos, the user's own cards, and when to remind about each."""
import copy
import json
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta

from . import cards, prayers
from .settings import DATA

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DEFAULTS = {
    "place": None, "latitude": None, "longitude": None, "method": None,  # None: guessed from the time zone
    "hanafi": False, "prayer_reminders": True, "early": 10, "hijri_adjust": 0,
    "adjust": {p: 0 for p in prayers.PRAYERS},  # minutes, to match the user's own mosque
    "water_goal": 2000, "water_glass": 250, "water_every": 90, "water_from": "09:00", "water_to": "22:00",
    "vitamins": [],  # {"id", "name", "time", "days": [0-6, Monday first]}
    "meals": [{"id": "m1", "name": "Breakfast", "time": "08:00"}, {"id": "m2", "name": "Lunch", "time": "14:00"},
              {"id": "m3", "name": "Dinner", "time": "20:00"}],
    "walk_after": 10, "walk_minutes": 15,
    "workout_time": "18:00", "workout": [""] * 7,  # "Push: bench press 4x8, dips 3x10", Monday first
    "bedtime": "",
    "cards": None,  # the dashboard in its order, see cards.py; None: the ones Alfred comes with
}
NUMBERS = {"early": (0, 60), "hijri_adjust": (-2, 2), "water_goal": (250, 10000), "water_glass": (50, 2000),
           "water_every": (0, 480), "walk_after": (0, 120), "walk_minutes": (1, 120)}
TIMES = ("water_from", "water_to", "workout_time", "bedtime")
LATER = 10 * 60
EMPTY = {"prayers": {}, "water": [], "vitamins": [], "meals": {}, "workout": False, "asked": {}, "later": {}, "water_asked": 0,
         "checks": {}, "counts": {}, "count_asked": {}}  # the user's own cards, by card id
KEPT = {"lists": {}, "notes": {}, "timers": {}}  # what stays when a new day starts, by card id


def clock(moment):
    return f"{moment:%I:%M %p}".lstrip("0")


class Daily:
    def __init__(self, settings, save, changed=lambda: None, path=None):
        self._settings, self._save_settings, self._changed = settings, save, changed
        self._path = path or DATA / "daily.json"
        self._lock = threading.RLock()  # the assistant's actions come from another thread
        self._sun = (None, None)
        try:
            saved = json.loads(self._path.read_text("utf-8"))
        except FileNotFoundError:
            saved = {}
        except ValueError:
            logging.exception("The saved day could not be read, so a new one starts")
            saved = {}
        self._day, self._log = saved.get("day"), copy.deepcopy(EMPTY) | saved.get("log", {})
        self._todos = saved.get("todos", [])  # {"id", "text", "done"}
        self._kept = copy.deepcopy(KEPT) | saved.get("kept", {})

    # --- settings ---

    @property
    def config(self):
        config = copy.deepcopy(DEFAULTS) | self._settings["daily"]
        if config["place"] is None:
            config |= prayers.home()
        config["cards"] = cards.complete(config["cards"])
        return config

    def configure(self, new):
        """Check and keep changed settings. Returns a message if something is wrong."""
        try:
            clean = self._check(new)
        except (ValueError, TypeError, KeyError) as error:
            return str(error) if isinstance(error, ValueError) else "Something in this form is not filled in right"
        with self._lock:
            self._settings["daily"] = {**self._settings["daily"], **clean}
            self._sun = (None, None)
            self._save_settings()
        self._changed()
        return ""

    @staticmethod
    def _check(new):
        clean = {}
        for key, value in new.items():
            if key in NUMBERS:
                clean[key] = cards.number(value, {
                    "early": "The early reminder", "hijri_adjust": "The Islamic date change", "water_goal": "The goal",
                    "water_glass": "The glass", "water_every": "The time between reminders",
                    "walk_after": "The wait after a meal", "walk_minutes": "The walk"}[key], *NUMBERS[key])
            elif key in TIMES:
                clean[key] = cards.when(value, key.replace("_", " ").capitalize(), empty=not key.startswith("water"))
            elif key == "latitude":
                clean[key] = cards.degrees(value, "Latitude", 90)
            elif key == "longitude":
                clean[key] = cards.degrees(value, "Longitude", 180)
            elif key == "place":
                clean[key] = str(value)[:80]
            elif key == "method":
                if value not in prayers.METHODS:
                    raise ValueError("Choose a calculation method")
                clean[key] = value
            elif key in ("hanafi", "prayer_reminders"):
                clean[key] = value is True
            elif key == "adjust":
                clean[key] = {p: cards.number(value[p], prayers.NAMES[p], -30, 30) for p in prayers.PRAYERS}
            elif key == "meals":
                clean[key] = Daily._timed(value, "meals")
            elif key == "vitamins":
                clean[key] = [row | {"days": cards.days(item["days"], row["name"])}
                              for row, item in zip(Daily._timed(value, "vitamins"), value, strict=True)]
            elif key == "workout":
                clean[key] = cards.week(value)
            elif key == "cards":
                clean[key] = cards.check(value)
            else:
                raise ValueError("Unknown setting")
        if clean.get("water_from", "") >= clean.get("water_to", "~"):
            raise ValueError("The last water reminder must be later than the first")
        return clean

    @staticmethod
    def _timed(items, what):
        return [row | {"time": cards.when(item["time"], row["name"], empty=False)}
                for row, item in zip(cards.rows(items, what), items, strict=True)]

    # --- the cards on the dashboard ---

    def arrange(self, places):
        """Keep a new order, size and visibility. What is inside the cards stays as it is."""
        with self._lock:
            now = {card["id"]: card for card in self.config["cards"]}
            moved = [now.pop(p["id"]) | {k: p[k] for k in ("shown", "wide", "tall")} for p in places if p["id"] in now]
            return self.configure({"cards": moved + list(now.values())})

    def save_card(self, card):
        """Add one of the user's own cards, or change what is in it. Returns a message if something is wrong."""
        with self._lock:
            now = self.config["cards"]
            if card.get("id") in cards.BUILT_IN:
                return "This card cannot be changed here"
            old = next((c for c in now if c["id"] == card.get("id")), None)
            if old:
                new = [old | card | {"type": old["type"]} if c is old else c for c in now]
            else:
                new = now + [card]
            try:
                wrong = cards.missing(next(c for c in new if c["id"] == card["id"]))
            except (ValueError, TypeError, KeyError):
                wrong = ""  # configure says what it is
            return wrong or self.configure({"cards": new})

    def remove_card(self, card_id):
        """Delete one of the user's own cards with everything in it."""
        with self._lock:
            if card_id in cards.BUILT_IN:
                return
            self.configure({"cards": [c for c in self.config["cards"] if c["id"] != card_id]})
            for part in (*self._kept.values(), *(self._log[k] for k in ("checks", "counts", "count_asked"))):
                part.pop(card_id, None)
            self._store()
        self._changed()

    def shows(self, card_id):
        return any(c["id"] == card_id and c["shown"] for c in self.config["cards"])

    def link(self, card_id, item_id):
        """Where a shortcut goes."""
        for card in self.config["cards"]:
            if card["id"] == card_id and card["type"] == "links":
                return next((i["target"] for i in card["items"] if i["id"] == item_id), None)

    def _card(self, card, day, now):
        """One card with what is in it today."""
        found, card_id = {k: card[k] for k in ("id", "type", "shown", "wide", "tall")}, card["id"]
        if card["type"] in cards.BUILT_IN:
            return found | {"title": cards.BUILT_IN[card_id], "own": False}
        found |= {"title": card["title"], "own": True}
        match card["type"]:
            case "checklist":
                done = self._log["checks"].get(card_id, [])
                found |= {"planned": bool(card["items"]), "items": [
                    {"id": i["id"], "name": i["name"], "time": clock(self._at(day, i["time"])) if i["time"] else "", "done": i["id"] in done}
                    for i in card["items"] if day.weekday() in i["days"]]}
            case "counter":
                found |= {k: card[k] for k in ("unit", "step", "goal")} | {"total": self._total(card_id)}
            case "list":
                found["items"] = copy.deepcopy(self._kept["lists"].get(card_id, []))
            case "note":
                found["text"] = self._kept["notes"].get(card_id, "")
            case "countdown":
                found |= {"date": card["date"], "at": self._moment(card).timestamp(), "timed": bool(card["time"])}
            case "timer":
                end = self._timer_end(card_id)
                found |= {"minutes": card["minutes"], "until": end if end and end > now.timestamp() else None}
            case "week":
                found |= {"text": card["text"][day.weekday()], "day": DAYS[day.weekday()], "planned": any(card["text"]),
                          "time": clock(self._at(day, card["time"])) if card["time"] else ""}
            case "links":
                found["items"] = [{"id": i["id"], "name": i["name"]} for i in card["items"]]
        return found

    def _total(self, card_id):
        total = round(sum(self._log["counts"].get(card_id, [])), 2)
        return int(total) if total == int(total) else total

    def _timer_end(self, card_id):
        timer = self._kept["timers"].get(card_id)
        return timer and timer["start"] + timer["length"] * 60

    @staticmethod
    def _moment(card):
        """When a countdown ends. Without a time, that is the start of the day."""
        return datetime.fromisoformat(f"{card['date']}T{card['time'] or '00:00'}").astimezone()

    # --- the day ---

    def prayer_times(self, day):
        c = self.config
        key = (day, c["latitude"], c["longitude"], c["method"], c["hanafi"], *c["adjust"].values())
        if self._sun[0] != key:
            found = None if c["latitude"] is None else prayers.times(day, c["latitude"], c["longitude"], c["method"], c["hanafi"])
            if found:
                found = {p: at + timedelta(minutes=c["adjust"].get(p, 0)) for p, at in found.items()}
            self._sun = (key, found)
        return self._sun[1]

    def day_of(self, now):
        """A day runs until 3 at night, or until Fajr if that is earlier: Isha at 00:30 still belongs to yesterday."""
        start = datetime(now.year, now.month, now.day, 3).astimezone()
        if found := self.prayer_times(now.date()):
            start = min(start, found["fajr"] - timedelta(minutes=70))
        return now.date() if now >= start else now.date() - timedelta(days=1)

    @staticmethod
    def _at(day, text):
        """A clock time on that day. Before 3 at night counts as late the same evening."""
        hour, minute = map(int, text.split(":"))
        day += timedelta(days=hour < 3)
        return datetime(day.year, day.month, day.day, hour, minute).astimezone()

    def _today(self, now):
        """Start a new page when the day has changed. Unfinished to-dos move along."""
        day = self.day_of(now)
        if self._day != day.isoformat():
            self._day, self._log = day.isoformat(), copy.deepcopy(EMPTY)
            self._todos = [t for t in self._todos if not t["done"]]
            self._kept["lists"] = {k: [t for t in items if not t["done"]] for k, items in self._kept["lists"].items()}
            self._store()
        return day

    def _store(self):
        self._path.parent.mkdir(exist_ok=True)
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps({"day": self._day, "log": self._log, "todos": self._todos, "kept": self._kept}, indent=1), "utf-8")
        os.replace(temp, self._path)

    def _vitamins(self, day):
        return [v for v in self.config["vitamins"] if day.weekday() in v["days"]]

    def _finish_walks(self, now):
        for meal in self._log["meals"].values():
            if meal.get("walk") and not meal.get("done") and now.timestamp() >= meal["walk"] + meal["length"] * 60:
                meal["done"] = True
                self._store()

    def view(self, now=None):
        """Everything the dashboard shows. Moments are seconds since 1970."""
        now = now or datetime.now().astimezone()
        with self._lock:
            day, c, log = self._today(now), self.config, self._log
            self._finish_walks(now)
            found, following = self.prayer_times(day), None
            if found:
                for name in prayers.PRAYERS:
                    if found[name] > now:
                        following = {"id": name, "name": self._name(name, day), "at": found[name].timestamp()}
                        break
                else:
                    tomorrow = prayers.times(day + timedelta(days=1), c["latitude"], c["longitude"], c["method"], c["hanafi"])
                    if tomorrow:
                        at = tomorrow["fajr"] + timedelta(minutes=c["adjust"].get("fajr", 0))
                        following = {"id": "tomorrow", "name": "Fajr", "at": at.timestamp()}
            return {
                "date": f"{day:%A} {day.day} {day:%B}", "hijri": prayers.hijri(day + timedelta(days=c["hijri_adjust"])),
                "place": c["place"].split("/")[-1].replace("_", " "), "next": following,
                "prayers": [{"id": p, "name": self._name(p, day), "time": clock(at), "at": at.timestamp(),
                             "done": p in log["prayers"], "counts": p != "sunrise"} for p, at in (found or {}).items()],
                "water": {"ml": sum(log["water"]), "goal": c["water_goal"], "glass": c["water_glass"]},
                "vitamins": [{"id": v["id"], "name": v["name"], "time": clock(self._at(day, v["time"])),
                              "done": v["id"] in log["vitamins"]}
                             for v in sorted(self._vitamins(day), key=lambda v: self._at(day, v["time"]))],
                "meals": [{"id": m["id"], "name": m["name"], "time": clock(self._at(day, m["time"])),
                           **self._meal(m["id"])} for m in sorted(c["meals"], key=lambda m: self._at(day, m["time"]))],
                "walk": c["walk_minutes"],
                "workout": {"day": DAYS[day.weekday()], "text": c["workout"][day.weekday()], "done": log["workout"],
                            "time": clock(self._at(day, c["workout_time"])) if c["workout_time"] else "",
                            "planned": any(c["workout"])},
                "bedtime": clock(self._at(day, c["bedtime"])) if c["bedtime"] else "",
                "todos": copy.deepcopy(self._todos),
                "cards": [self._card(card, day, now) for card in c["cards"]]}

    @staticmethod
    def _name(prayer, day):
        return "Jumu'ah" if prayer == "dhuhr" and day.weekday() == 4 else prayers.NAMES[prayer]

    def _meal(self, meal_id):
        meal = self._log["meals"].get(meal_id, {})
        state = "done" if meal.get("done") else "walking" if meal.get("walk") else "ate" if meal.get("ate") else ""
        return {"state": state, "until": meal["walk"] + meal["length"] * 60 if state == "walking" else None}

    def mark(self, what, name="", now=None):
        """Tick something, or take the tick away again."""
        now = now or datetime.now().astimezone()
        with self._lock:
            self._today(now)
            log = self._log
            if what == "water":  # an amount in ml; minus takes the last glass back
                amount = int(name or self.config["water_glass"])
                if amount > 0:
                    log["water"].append(min(amount, 5000))
                    log["water_asked"] = now.timestamp()
                    log["later"].pop("water", None)
                elif log["water"]:
                    log["water"].pop()
            elif what == "prayer" and name in prayers.PRAYERS:
                if log["prayers"].pop(name, None) is None:
                    log["prayers"][name] = clock(now)
            elif what == "vitamin" and any(v["id"] == name for v in self.config["vitamins"]):
                log["vitamins"].remove(name) if name in log["vitamins"] else log["vitamins"].append(name)
            elif what == "meal" and any(m["id"] == name for m in self.config["meals"]):  # eaten, walking, walked, and back to nothing
                state = self._meal(name)["state"]
                meal = log["meals"].setdefault(name, {})
                if not state:
                    meal["ate"] = now.timestamp()
                    log["asked"].pop(f"meal:{name}", None)
                    log["later"].pop(f"meal:{name}", None)
                elif state == "ate":
                    meal |= {"walk": now.timestamp(), "length": self.config["walk_minutes"]}
                elif state == "walking":
                    meal |= {"done": True, "early": True}
                else:
                    del log["meals"][name]
                    log["asked"].pop(f"walked:{name}", None)
            elif what == "workout":
                log["workout"] = not log["workout"]
            elif what == "todo":
                self._change_list(self._todos, "tick", name)
            elif what == "add_todo":
                self._change_list(self._todos, "add", name)
            elif what == "remove_todo":
                self._change_list(self._todos, "remove", name)
            elif not self._mark_own(what, *name.partition(":")[::2], now):
                return
            self._store()
        self._changed()

    @staticmethod
    def _change_list(items, change, value):
        if change == "add":
            text = cards.short(value, 200)
            if text and len(items) < 50:
                items.append({"id": str(time.time_ns()), "text": text, "done": False})
        for item in [i for i in items if i["id"] == value]:
            if change == "tick":
                item["done"] = not item["done"]
            elif change == "remove":
                items.remove(item)

    def _mark_own(self, what, card_id, value, now):
        """The same for the user's own cards: what is one of the kinds of cards, sometimes with what to do."""
        kind, _, change = what.partition(".")
        card = next((c for c in self.config["cards"] if c["id"] == card_id and c["type"] == kind), None)
        if not card or card_id in cards.BUILT_IN:
            return False
        log = self._log
        if kind == "checklist" and any(i["id"] == value for i in card["items"]):
            done = log["checks"].setdefault(card_id, [])
            done.remove(value) if value in done else done.append(value)
        elif kind == "counter" and change == "undo":
            if log["counts"].get(card_id):
                log["counts"][card_id].pop()
        elif kind == "counter":
            log["counts"].setdefault(card_id, []).append(cards.number(value or card["step"], "The amount", 0.01, 1_000_000, whole=False))
            log["count_asked"][card_id] = now.timestamp()
            log["later"].pop(f"counter:{card_id}", None)
        elif kind == "list":
            self._change_list(self._kept["lists"].setdefault(card_id, []), change, value)
        elif kind == "note":
            self._kept["notes"][card_id] = value[:4000]
        elif kind == "timer":
            if (self._timer_end(card_id) or 0) > now.timestamp():
                del self._kept["timers"][card_id]
            else:
                self._kept["timers"][card_id] = {"start": now.timestamp(), "length": card["minutes"]}
                log["asked"].pop(f"timer:{card_id}", None)
        else:
            return False
        return True

    # --- reminders ---

    def _plan(self, day, now):
        """Everything that can be reminded about today and is not done: key, from when, until when, and the words."""
        c, log = self.config, self._log
        hour = timedelta(hours=1)
        shown = {card["id"] for card in c["cards"] if card["shown"]}  # a hidden card stays quiet
        found = self.prayer_times(day)
        if found and c["prayer_reminders"] and "prayers" in shown:
            order = list(found)
            for name in prayers.PRAYERS:
                at, label = found[name], self._name(name, day)
                end = found[order[order.index(name) + 1]] if name != "isha" else at + 3 * hour
                if name in log["prayers"] or now >= end:
                    continue
                if c["early"]:
                    early = at - timedelta(minutes=c["early"])
                    yield f"early:{name}", early, at, dict(
                        title=f"{label} in {max(1, round((at - now).total_seconds() / 60))} minutes", detail=f"At {clock(at)}", yes="OK", later=False)
                yield f"prayer:{name}", at, min(end, at + hour / 2), dict(
                    title=f"Time for {label}", yes="Prayed", later=True,
                    detail=f"{prayers.NAMES[order[order.index(name) + 1]]} is at {clock(end)}" if name != "isha" else clock(at))
        tomorrow = self._at(day + timedelta(days=1), "03:00")
        for v in self._vitamins(day) if "vitamins" in shown else []:
            if v["id"] not in log["vitamins"]:
                yield f"vitamin:{v['id']}", self._at(day, v["time"]), tomorrow, dict(
                    title="Time for your vitamins", detail=v["name"], yes="Taken", later=True)
        for m in c["meals"] if "meals" in shown else []:
            meal, state = log["meals"].get(m["id"], {}), self._meal(m["id"])["state"]
            if state in ("", "ate"):
                ate = datetime.fromtimestamp(meal["ate"]).astimezone() if state else self._at(day, m["time"])
                at = ate + timedelta(minutes=c["walk_after"])
                yield f"meal:{m['id']}", at, at + hour, dict(
                    title=f"Time for a {c['walk_minutes']} minute walk", detail=f"After {m['name'].lower()}", yes="Start walk", later=True)
            elif not meal.get("early"):
                at = datetime.fromtimestamp(meal["walk"] + meal["length"] * 60).astimezone()
                yield f"walked:{m['id']}", at, at + hour / 2, dict(
                    title="Walk finished", detail=f"{meal['length']} minutes after {m['name'].lower()}", yes="OK", later=False)
        if "water" in shown and c["water_every"] and sum(log["water"]) < c["water_goal"]:
            first = self._at(day, c["water_from"])
            at = datetime.fromtimestamp(max(first.timestamp(), log["water_asked"] + c["water_every"] * 60)).astimezone()
            yield "water", at, self._at(day, c["water_to"]), dict(
                title="Time for some water", detail=f"{sum(log['water'])} of {c['water_goal']} ml today",
                yes=f"Drank {c['water_glass']} ml", later=True)
        workout = c["workout"][day.weekday()]
        if "workout" in shown and workout and c["workout_time"] and not log["workout"]:
            at = self._at(day, c["workout_time"])
            name, _, exercises = workout.partition(":")
            yield "workout", at, at + 4 * hour, dict(title=f"Workout: {name.strip()}", detail=exercises.strip(), yes="Done", later=True)
        if "workout" in shown and c["bedtime"]:  # it is on the same card
            at = self._at(day, c["bedtime"])
            yield "bedtime", at, at + hour, dict(title="Time to sleep", detail=f"Your bedtime is {clock(at)}", yes="OK", later=True)
        for card in c["cards"]:
            if card["shown"] and card["id"] not in cards.BUILT_IN:
                yield from self._plan_own(card, day, now, tomorrow)

    def _plan_own(self, card, day, now, tomorrow):
        log, card_id, title = self._log, card["id"], card["title"]
        hour = timedelta(hours=1)
        if card["type"] == "checklist":
            for item in card["items"]:
                if item["time"] and day.weekday() in item["days"] and item["id"] not in log["checks"].get(card_id, []):
                    yield f"checklist:{card_id}:{item['id']}", self._at(day, item["time"]), tomorrow, dict(
                        title=item["name"], detail=title, yes="Done", later=True)
        elif card["type"] == "counter" and card["every"]:
            total, unit = self._total(card_id), f" {card['unit']}".rstrip()
            if not card["goal"] or total < card["goal"]:
                next_time = log["count_asked"].get(card_id, 0) + card["every"] * 60
                at = datetime.fromtimestamp(max(self._at(day, card["from"]).timestamp(), next_time)).astimezone()
                yield f"counter:{card_id}", at, self._at(day, card["to"]), dict(
                    title=title, detail=f"{total} of {card['goal']}{unit} today" if card["goal"] else f"{total}{unit} today",
                    yes=f"Add {card['step']}{unit}", later=True)
        elif card["type"] == "countdown":
            at = self._moment(card) if card["time"] else self._moment(card) + 9 * hour
            yield f"countdown:{card_id}:{at.timestamp():.0f}", at, min(tomorrow, at + 18 * hour), dict(
                title=title if card["time"] else f"Today: {title}", detail=f"It is {clock(at)}" if card["time"] else "Your countdown is over", yes="OK", later=True)
        elif card["type"] == "timer" and (end := self._timer_end(card_id)):
            at = datetime.fromtimestamp(end).astimezone()
            length = self._kept["timers"][card_id]["length"]
            yield f"timer:{card_id}", at, at + hour / 2, dict(
                title=f"{title} finished", detail=f"{length} minute{'s' * (length != 1)}", yes="OK", later=False)
        elif card["type"] == "week" and card["time"] and (text := card["text"][day.weekday()]):
            at = self._at(day, card["time"])
            yield f"week:{card_id}", at, at + 4 * hour, dict(title=title, detail=text, yes="OK", later=True)

    def due(self, now=None):
        """The next reminder to show now, or None. Each is shown once, and again if the answer was Later."""
        now = now or datetime.now().astimezone()
        with self._lock:
            day, log, ready = self._today(now), self._log, []
            for key, start, end, words in self._plan(day, now):
                later = log["later"].get(key)
                if later is not None:
                    show = later <= now.timestamp()
                else:
                    show = start <= now < end and (key not in log["asked"] or key.startswith(("water", "counter:")))
                if show:
                    ready.append((start, key, words))
            if not ready:
                return None
            _, key, words = min(ready, key=lambda r: r[0])
            keys = [k for _, k, _ in ready if k.startswith("vitamin:")] if key.startswith("vitamin:") else [key]
            if len(keys) > 1:  # all of them at once instead of one by one
                words["detail"] = ", ".join(w["detail"] for _, k, w in ready if k in keys)
            for k in keys:
                log["asked"][k] = now.timestamp()
                log["later"].pop(k, None)
            if key == "water":
                log["water_asked"] = now.timestamp()
            if key.startswith("counter:"):
                log["count_asked"][key.partition(":")[2]] = now.timestamp()
            if key.startswith("timer:"):
                self._kept["timers"].pop(key.partition(":")[2])  # over, also if a new day starts now
            self._store()
            return words | {"key": "|".join(keys)}

    def answer(self, key, choice, now=None):
        """choice is "yes", "later", or "" when nobody reacted."""
        now = now or datetime.now().astimezone()
        with self._lock:
            for part in key.split("|"):
                what, _, name = part.partition(":")
                if choice == "later":
                    self._log["later"][part] = now.timestamp() + LATER
                    self._store()
                elif choice == "yes":
                    if what == "meal":
                        if not self._meal(name)["state"]:
                            self.mark("meal", name, now)  # eaten
                        if self._meal(name)["state"] == "ate":
                            self.mark("meal", name, now)  # walking
                    elif what == "prayer" and name not in self._log["prayers"] or \
                            what == "vitamin" and name not in self._log["vitamins"] or \
                            what == "workout" and not self._log["workout"] or what == "water":
                        self.mark(what, "" if what == "water" else name, now)
                    elif what == "checklist":
                        card_id, _, item = name.partition(":")
                        if item not in self._log["checks"].get(card_id, []):
                            self.mark(what, name, now)
                    elif what == "counter":
                        self.mark(what, f"{name}:", now)

    # --- for the assistant ---

    def summary(self, now=None):
        now = now or datetime.now().astimezone()
        v = self.view(now)
        shown = {card["id"] for card in v["cards"] if card["shown"]}
        tick = lambda done: "done" if done else "not done"
        lines = [f"Now: {clock(now)}, {now:%A} {now.day} {now:%B}"]
        if self.day_of(now) != now.date():
            lines.append(f"The rest is still the list of {v['date']}, until 3 at night")
        if "prayers" in shown:
            if v["next"]:
                minutes = max(0, round((v["next"]["at"] - now.timestamp()) / 60))
                lines.append(f"Next prayer: {v['next']['name']} in {minutes // 60} hours {minutes % 60} minutes")
            lines += [f"{p['name']} {p['time']}" + (f", {tick(p['done'])}" if p["counts"] else "") for p in v["prayers"]]
        if "water" in shown:
            lines.append(f"Water: {v['water']['ml']} of {v['water']['goal']} ml")
        if "vitamins" in shown:
            lines += [f"Vitamin {x['name']} at {x['time']}: {tick(x['done'])}" for x in v["vitamins"]]
        if "meals" in shown:
            lines += [f"{m['name']} at {m['time']}: " + {"": "not eaten yet", "ate": "eaten, no walk yet", "walking": "walking now", "done": "eaten and walked"}[m["state"]] for m in v["meals"]]
        w = v["workout"]
        if "workout" in shown:
            lines.append(f"Workout today: {w['text']} at {w['time'] or 'any time'}, {tick(w['done'])}" if w["text"] else "Workout today: rest day" if w["planned"] else "No workout schedule yet")
        if "todos" in shown:
            lines += [f"To do: {t['text']}, {tick(t['done'])}" for t in v["todos"]]
        for card in v["cards"]:
            if card["shown"] and card["own"]:
                lines += self._about(card, now, tick)
        return "\n".join(lines)[:6000]

    @staticmethod
    def _about(card, now, tick):
        title = card["title"]
        match card["type"]:
            case "checklist" | "list":
                return [f"{title}: {i['name'] if 'name' in i else i['text']}" + (f" at {i['time']}" if i.get("time") else "") + f", {tick(i['done'])}"
                        for i in card["items"]] or [f"{title}: nothing on it today"]
            case "counter":
                return [f"{title}: {card['total']}" + (f" of {card['goal']}" if card["goal"] else "") + f" {card['unit']}".rstrip() + " today"]
            case "note":
                return [f"Note {title}: {' '.join(card['text'].split())[:500] or 'empty'}"]
            case "countdown":
                days = (date.fromisoformat(card["date"]) - now.date()).days
                when = "today" if not days else f"in {days} day{'s' * (days != 1)}" if days > 0 else f"{-days} day{'s' * (days != -1)} ago"
                return [f"{title}: {when}, on {card['date']}" + (f" at {clock(datetime.fromtimestamp(card['at']).astimezone())}" if card["timed"] else "")]
            case "timer":
                left = card["until"] and max(1, round((card["until"] - now.timestamp()) / 60))
                return [f"Timer {title}: " + (f"{left} minutes left" if left else f"not running, {card['minutes']} minutes long")]
            case "week":
                return [f"{title} today: {card['text'] or 'nothing planned'}" + (f" at {card['time']}" if card["text"] and card["time"] else "")]
        return []

    def find(self, what, name):
        """The id for a spoken name, among what can be ticked. None if unclear."""
        v = self.view()
        if not self.shows(what + "s"):
            return None
        rows = {"prayer": [p for p in v["prayers"] if p["counts"]], "vitamin": v["vitamins"], "meal": v["meals"],
                "todo": [t | {"name": t["text"]} for t in v["todos"]]}[what]
        return match_name(rows, name, lambda r: (r["name"], r["id"]))

    def own(self, *kinds):
        """The user's own cards of these kinds that are on the dashboard."""
        return [c for c in self.view()["cards"] if c["own"] and c["shown"] and c["type"] in kinds]

    def find_own(self, name, *kinds):
        """One of the user's own cards by its spoken name. For a counter, what it counts is fine too."""
        return match_name(self.own(*kinds), name, lambda c: (c["title"], *filter(None, [c.get("unit")])))

    def own_lines(self):
        """Every line that can be ticked on the user's own cards."""
        return [{"what": c["type"] + (".tick" if c["type"] == "list" else ""), "key": f"{c['id']}:{i['id']}",
                 "name": i.get("name") or i["text"], "done": i["done"]} for c in self.own("checklist", "list") for i in c["items"]]

    def about_cards(self):
        """One line for the assistant's instructions, so it knows what the user's own cards are called."""
        found = []
        for c in self.own("checklist", "counter", "list", "note", "countdown", "timer", "week"):
            more = ": " + ", ".join(i["name"] for i in c["items"]) if c["type"] == "checklist" and c["items"] else \
                f" of {c['unit']}" if c["type"] == "counter" and c["unit"] else ""
            found.append(f"\"{c['title']}\" ({KIND_WORDS[c['type']]}{more})")
        return "; ".join(found)[:1500]

    def not_needed(self):
        """Actions for cards that are not on the dashboard."""
        kinds = {c["type"] for c in self.own(*cards.KINDS)}
        needs = {"log_water": self.shows("water"), "log_workout": self.shows("workout"), "start_walk": self.shows("meals"),
                 "add_todo": self.shows("todos") or "list" in kinds, "log_amount": "counter" in kinds, "start_timer": "timer" in kinds}
        return {name for name, needed in needs.items() if not needed}


KIND_WORDS = {"checklist": "checklist", "counter": "counter", "list": "list", "note": "note", "countdown": "countdown",
              "timer": "timer", "week": "weekly plan"}


def match_name(rows, name, words):
    """The only row with this name; failing that, the only one with the name in it, or in the name."""
    wanted = name.lower().strip()
    if not wanted:
        return None
    for fits in (lambda w: w == wanted, lambda w: wanted in w, lambda w: len(w) > 2 and w in wanted):
        if found := [r for r in rows if any(fits(w.lower()) for w in words(r))]:
            return found[0] if len(found) == 1 else None
    return None
