"""The day: prayers, water, vitamins, meals and walks, workout, to-dos, and when to remind about each."""
import copy
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta

from . import prayers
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
}
NUMBERS = {"early": (0, 60), "hijri_adjust": (-2, 2), "water_goal": (250, 10000), "water_glass": (50, 2000),
           "water_every": (0, 480), "walk_after": (0, 120), "walk_minutes": (1, 120)}
TIMES = ("water_from", "water_to", "workout_time", "bedtime")
LATER = 10 * 60
EMPTY = {"prayers": {}, "water": [], "vitamins": [], "meals": {}, "workout": False, "asked": {}, "later": {}, "water_asked": 0}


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

    # --- settings ---

    @property
    def config(self):
        config = copy.deepcopy(DEFAULTS) | self._settings["daily"]
        if config["place"] is None:
            config |= prayers.home()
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
        def number(value, name, low, high, whole=True):
            try:
                value = int(value) if whole else float(value)
            except (ValueError, TypeError):
                value = None
            if value is None or not low <= value <= high:
                raise ValueError(f"{name} must be a number from {low} to {high}")
            return value

        def when(value, name, empty=True):
            if (value or not empty) and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                raise ValueError(f"{name} needs a time")
            return value

        def rows(items, what):
            if len(items) > 20:
                raise ValueError(f"That is too many {what}")
            seen, kept = set(), []
            for item in items:
                name = " ".join(item["name"].split())[:60]
                if not name:
                    raise ValueError(f"Give every one of the {what} a name, or remove it")
                kept.append({"id": str(item["id"])[:40], "name": name, "time": when(item["time"], name, empty=False)})
                if kept[-1]["id"] in seen:
                    raise ValueError("Two rows have the same number")
                seen.add(kept[-1]["id"])
            return kept

        clean = {}
        for key, value in new.items():
            if key in NUMBERS:
                clean[key] = number(value, {
                    "early": "The early reminder", "hijri_adjust": "The Islamic date change", "water_goal": "The goal",
                    "water_glass": "The glass", "water_every": "The time between reminders",
                    "walk_after": "The wait after a meal", "walk_minutes": "The walk"}[key], *NUMBERS[key])
            elif key in TIMES:
                clean[key] = when(value, key.replace("_", " ").capitalize(), empty=not key.startswith("water"))
            elif key == "latitude":
                clean[key] = number(value, "Latitude", -90, 90, whole=False)
            elif key == "longitude":
                clean[key] = number(value, "Longitude", -180, 180, whole=False)
            elif key == "place":
                clean[key] = str(value)[:80]
            elif key == "method":
                if value not in prayers.METHODS:
                    raise ValueError("Choose a calculation method")
                clean[key] = value
            elif key in ("hanafi", "prayer_reminders"):
                clean[key] = value is True
            elif key == "adjust":
                clean[key] = {p: number(value[p], prayers.NAMES[p], -30, 30) for p in prayers.PRAYERS}
            elif key == "meals":
                clean[key] = rows(value, "meals")
            elif key == "vitamins":
                clean[key] = [row | {"days": sorted({number(d, "Day", 0, 6) for d in item["days"]})}
                              for row, item in zip(rows(value, "vitamins"), value, strict=True)]
                if any(not v["days"] for v in clean[key]):
                    raise ValueError("Choose at least one day for every vitamin")
            elif key == "workout":
                if len(value) != 7:
                    raise ValueError("The workout needs seven days")
                clean[key] = [" ".join(str(text).split())[:300] for text in value]
            else:
                raise ValueError("Unknown setting")
        if clean.get("water_from", "") >= clean.get("water_to", "~"):
            raise ValueError("The last water reminder must be later than the first")
        return clean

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
            self._store()
        return day

    def _store(self):
        self._path.parent.mkdir(exist_ok=True)
        temp = self._path.with_suffix(".tmp")
        temp.write_text(json.dumps({"day": self._day, "log": self._log, "todos": self._todos}, indent=1), "utf-8")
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
                "todos": copy.deepcopy(self._todos)}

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
                for todo in self._todos:
                    if todo["id"] == name:
                        todo["done"] = not todo["done"]
            elif what == "add_todo":
                text = " ".join(name.split())[:200]
                if text and len(self._todos) < 50:
                    self._todos.append({"id": str(time.time_ns()), "text": text, "done": False})
            elif what == "remove_todo":
                self._todos = [t for t in self._todos if t["id"] != name]
            else:
                return
            self._store()
        self._changed()

    # --- reminders ---

    def _plan(self, day, now):
        """Everything that can be reminded about today and is not done: key, from when, until when, and the words."""
        c, log = self.config, self._log
        hour = timedelta(hours=1)
        found = self.prayer_times(day)
        if found and c["prayer_reminders"]:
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
        for v in self._vitamins(day):
            if v["id"] not in log["vitamins"]:
                yield f"vitamin:{v['id']}", self._at(day, v["time"]), tomorrow, dict(
                    title="Time for your vitamins", detail=v["name"], yes="Taken", later=True)
        for m in c["meals"]:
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
        if c["water_every"] and sum(log["water"]) < c["water_goal"]:
            first = self._at(day, c["water_from"])
            at = datetime.fromtimestamp(max(first.timestamp(), log["water_asked"] + c["water_every"] * 60)).astimezone()
            yield "water", at, self._at(day, c["water_to"]), dict(
                title="Time for some water", detail=f"{sum(log['water'])} of {c['water_goal']} ml today",
                yes=f"Drank {c['water_glass']} ml", later=True)
        workout = c["workout"][day.weekday()]
        if workout and c["workout_time"] and not log["workout"]:
            at = self._at(day, c["workout_time"])
            name, _, exercises = workout.partition(":")
            yield "workout", at, at + 4 * hour, dict(title=f"Workout: {name.strip()}", detail=exercises.strip(), yes="Done", later=True)
        if c["bedtime"]:
            at = self._at(day, c["bedtime"])
            yield "bedtime", at, at + hour, dict(title="Time to sleep", detail=f"Your bedtime is {clock(at)}", yes="OK", later=True)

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
                    show = start <= now < end and (key not in log["asked"] or key == "water")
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

    # --- for the assistant ---

    def summary(self, now=None):
        now = now or datetime.now().astimezone()
        v = self.view(now)
        tick = lambda done: "done" if done else "not done"
        lines = [f"Now: {clock(now)}, {now:%A} {now.day} {now:%B}"]
        if self.day_of(now) != now.date():
            lines.append(f"The rest is still the list of {v['date']}, until 3 at night")
        if v["next"]:
            minutes = max(0, round((v["next"]["at"] - now.timestamp()) / 60))
            lines.append(f"Next prayer: {v['next']['name']} in {minutes // 60} hours {minutes % 60} minutes")
        lines += [f"{p['name']} {p['time']}" + (f", {tick(p['done'])}" if p["counts"] else "") for p in v["prayers"]]
        lines.append(f"Water: {v['water']['ml']} of {v['water']['goal']} ml")
        lines += [f"Vitamin {x['name']} at {x['time']}: {tick(x['done'])}" for x in v["vitamins"]]
        lines += [f"{m['name']} at {m['time']}: " + {"": "not eaten yet", "ate": "eaten, no walk yet", "walking": "walking now", "done": "eaten and walked"}[m["state"]] for m in v["meals"]]
        w = v["workout"]
        lines.append(f"Workout today: {w['text']} at {w['time'] or 'any time'}, {tick(w['done'])}" if w["text"] else "Workout today: rest day" if w["planned"] else "No workout schedule yet")
        lines += [f"To do: {t['text']}, {tick(t['done'])}" for t in v["todos"]]
        return "\n".join(lines)

    def find(self, what, name):
        """The id for a spoken name, among what can be ticked. None if unclear."""
        v = self.view()
        rows = {"prayer": [p for p in v["prayers"] if p["counts"]], "vitamin": v["vitamins"], "meal": v["meals"],
                "todo": [t | {"name": t["text"]} for t in v["todos"]]}[what]
        wanted = name.lower().strip()
        matches = [r for r in rows if wanted in (r["name"].lower(), r["id"])] or [r for r in rows if wanted and wanted in r["name"].lower()]
        return matches[0] if len(matches) == 1 else None
