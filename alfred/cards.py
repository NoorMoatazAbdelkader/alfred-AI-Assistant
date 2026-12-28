"""The dashboard's cards: the ones Alfred comes with, and the ones the user makes. This file checks what may be in them."""
import os
import re
from datetime import date

BUILT_IN = {"prayers": "Prayers", "water": "Water", "meals": "Meals and walks", "vitamins": "Vitamins",
            "workout": "Workout", "todos": "To do", "pc": "This PC"}
KINDS = ("checklist", "counter", "list", "note", "countdown", "timer", "week", "links")
MAX_CARDS = 40
MAX_ROWS = 20
HELP = "a website such as youtube.com, or the full path of a file or folder"
_SITE = re.compile(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}(:\d{1,5})?([/?#]\S*)?", re.I)


def number(value, name, low, high, whole=True):
    try:
        value = int(value) if whole else round(float(value), 2)
    except (ValueError, TypeError, OverflowError):
        value = None
    if value is None or not low <= value <= high:
        raise ValueError(f"{name} must be a number from {low} to {high}")
    return int(value) if value == int(value) else value


def degrees(value, name, most):
    try:
        value = float(value)
    except (ValueError, TypeError):
        value = None
    if value is None or not -most <= value <= most:
        raise ValueError(f"{name} must be a number from {-most} to {most}")
    return value


def when(value, name, empty=True):
    if (value or not empty) and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError(f"{name} needs a time")
    return value


def short(text, size):
    return " ".join(str(text).split())[:size].strip()


def key(value):
    """Ids are joined with a colon elsewhere, so they must not contain one."""
    if not re.fullmatch(r"[\w-]{1,40}", str(value), re.ASCII):
        raise ValueError("Something in this form is not filled in right")
    return str(value)


def rows(items, what):
    """The id and name of each row, checked."""
    if len(items) > MAX_ROWS:
        raise ValueError(f"That is too many {what}: {MAX_ROWS} is the most")
    kept = []
    for item in items:
        name = short(item["name"], 60)
        if not name:
            raise ValueError(f"Give every one of the {what} a name, or remove it")
        kept.append({"id": key(item["id"]), "name": name})
    if len({row["id"] for row in kept}) < len(kept):
        raise ValueError("Two rows have the same number")
    return kept


def days(chosen, name):
    chosen = sorted({number(d, "Day", 0, 6) for d in chosen})
    if not chosen:
        raise ValueError(f"Choose at least one day for {name}")
    return chosen


def week(texts):
    if len(texts) != 7:
        raise ValueError("The week needs seven days")
    return [short(text, 300) for text in texts]


def target(text):
    """A website, or a file, folder or program on this PC."""
    text = str(text).strip().strip('"').strip()
    if re.fullmatch(r"https?://[^\s\"<>]+", text, re.I):
        return text[:1000]
    if os.path.isabs(text) and len(text) < 1000:
        return os.path.normpath(text)
    if _SITE.fullmatch(text):
        return f"https://{text}"[:1000]
    raise ValueError(f"\"{text[:60]}\" is not {HELP}" if text else "Every shortcut needs a website, file or folder")


def missing(card):
    """The first shortcut to something that is not on this PC. Only for a card that is being changed: what is deleted
    later must not stand in the way of other changes. A network place can take long to answer, so it is not looked at."""
    for item in card["items"] if card["type"] == "links" else []:
        place = target(item["target"])
        if os.path.isabs(place) and not place.startswith("\\\\") and not os.path.exists(place):
            return f"\"{place[-60:]}\" was not found on this PC"
    return ""


def _own(card):
    """The parts that belong to each kind of card."""
    kind = card["type"]
    if kind == "checklist":
        return {"items": [row | {"time": when(item["time"], row["name"]), "days": days(item["days"], row["name"])}
                          for row, item in zip(rows(card["items"], "lines"), card["items"], strict=True)]}
    if kind == "counter":
        every = number(card["every"], "The time between reminders", 0, 720)
        if 0 < every < 5:
            raise ValueError("Leave at least 5 minutes between reminders, or put 0 for none")
        first, last = when(card["from"], "The first reminder", empty=False), when(card["to"], "The last reminder", empty=False)
        if first >= last:
            raise ValueError("The last reminder must be later than the first")
        return {"unit": short(card["unit"], 20), "step": number(card["step"], "One press", 0.01, 100_000, whole=False),
                "goal": number(card["goal"] or 0, "The goal", 0, 1_000_000, whole=False), "every": every, "from": first, "to": last}
    if kind == "countdown":
        try:
            on = date.fromisoformat(card["date"])
        except (ValueError, TypeError):
            raise ValueError("Choose a date") from None
        if not 2000 <= on.year <= 2200:
            raise ValueError("Choose a date between 2000 and 2200")
        return {"date": on.isoformat(), "time": when(card["time"], "The countdown")}
    if kind == "timer":
        return {"minutes": number(card["minutes"], "The minutes", 1, 600)}
    if kind == "week":
        return {"text": week(card["text"]), "time": when(card["time"], "The reminder")}
    if kind == "links":
        return {"items": [row | {"target": target(item["target"])}
                          for row, item in zip(rows(card["items"], "shortcuts"), card["items"], strict=True)]}
    return {}  # what is in a list or a note is kept with the day, not here


def check(cards):
    """Every card in its order, with only what belongs in it. Raises ValueError with words for the user."""
    if len(cards) > MAX_CARDS:
        raise ValueError(f"{MAX_CARDS} cards is the most")
    kept, titles = [], set()
    for card in cards:
        place = {"id": key(card["id"]), "type": card["type"], "shown": card.get("shown", True) is True,
                 "wide": number(card.get("wide", 1), "The width", 1, 3), "tall": card.get("tall") is True}
        if place["id"] in BUILT_IN:
            kept.append(place | {"type": place["id"]})
            continue
        if place["type"] not in KINDS:
            raise ValueError("Choose what kind of card it is")
        title = short(card["title"], 40)
        if not title:
            raise ValueError("Give the card a name")
        if title.lower() in titles or title.lower() in (name.lower() for name in BUILT_IN.values()):
            raise ValueError(f"There is already a card called {title}")
        titles.add(title.lower())
        kept.append(place | {"title": title} | _own(card))
    if len({card["id"] for card in kept}) < len(kept):
        raise ValueError("Two cards have the same number")
    return kept


def complete(saved):
    """The saved cards, plus any that Alfred comes with and that are not in there yet."""
    saved = saved or []
    there = {card["id"] for card in saved}
    return saved + [{"id": name, "type": name, "shown": True, "wide": 1, "tall": False} for name in BUILT_IN if name not in there]
