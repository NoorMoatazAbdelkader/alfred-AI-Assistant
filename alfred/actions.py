"""The fixed list of things the assistant can do. The model can only name one of these and fill in its inputs."""
import inspect
import os
import re
import shutil
import time
import zipfile
from collections import deque
from pathlib import Path

from . import remote, windows
from .daily import match_name

HOME = Path.home().resolve()
PROJECT = Path(__file__).resolve().parents[1]
USER_FOLDERS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")
# AppData holds other programs' secrets; the PowerShell folders hold scripts Windows runs by itself.
BLOCKED_FOLDERS = {"appdata", "windowspowershell", "powershell"}
# Files that only show content when opened. Anything else could run as a program.
OPENABLE = set(""".txt .md .log .csv .json .xml .yaml .yml .pdf .rtf .doc .docx .xls .xlsx .ppt .pptx .odt .ods .odp
.epub .jpg .jpeg .png .gif .bmp .webp .tif .tiff .heic .svg .mp3 .wav .flac .m4a .ogg .aac .mp4 .mkv .mov .avi .webm
.zip .7z .rar""".split())
MAX_UNZIPPED = 50 * 1024**3
MAX_ENTRIES = 100_000


class Refused(Exception):
    """The request is not allowed or cannot be done; the text says why."""


class Context:
    """What actions need from the app: settings, a way to ask the user, and the phone link."""

    def __init__(self, settings, confirm, phone, daily=None, pc=None):
        self.settings = settings
        self._confirm = confirm
        self.phone = phone  # has check() and offer(path)
        self.daily, self.pc = daily, pc

    def ask(self, text):
        if not self._confirm(text):
            raise Refused("The user did not approve this. Do not try it again unless they ask.")


ACTIONS = {}


def action(description, **params):
    """Register a function. params: name="description", or name=("description", [allowed values])."""

    def register(func):
        signature = list(inspect.signature(func).parameters.values())[1:]
        properties = {}
        for p in signature:
            spec = params[p.name]
            text, allowed = spec if isinstance(spec, tuple) else (spec, None)
            properties[p.name] = {"type": "string", "description": text} | ({"enum": allowed} if allowed else {})
        ACTIONS[func.__name__] = {
            "run": func,
            "schema": {"type": "function", "function": {
                "name": func.__name__, "description": description,
                "parameters": {"type": "object", "properties": properties,
                               "required": [p.name for p in signature if p.default is p.empty]}}}}
        return func

    return register


def run(context, name, args):
    """Check the inputs, then run one action. Raises Refused with a reason."""
    if name not in ACTIONS:
        raise Refused(f"There is no action called {name!r}.")
    schema = ACTIONS[name]["schema"]["function"]["parameters"]
    if not isinstance(args, dict) or set(args) - set(schema["properties"]):
        raise Refused("Unknown inputs for this action.")
    if missing := set(schema["required"]) - set(args):
        raise Refused(f"Missing input: {', '.join(sorted(missing))}.")
    for key, value in args.items():
        if not isinstance(value, str) or len(value) > 2000 or not value.isprintable():
            raise Refused(f"{key} must be plain text on one line.")
        if value not in schema["properties"][key].get("enum", [value]):
            raise Refused(f"{key} must be one of {schema['properties'][key]['enum']}.")
    try:
        return ACTIONS[name]["run"](context, **args)
    except (OSError, zipfile.BadZipFile, remote.RemoteError) as error:
        raise Refused(str(error)) from error


# --- path checks ---

def _blocked(path):
    return any(_private(part) for part in path.relative_to(HOME).parts) or path.is_relative_to(PROJECT)


def _private(name):
    name = name.lower()
    return name.startswith((".", "ntuser")) or name in BLOCKED_FOLDERS


def safe_path(text, exists=True):
    """Turn text into a real path inside the user's folder, following links first, or refuse."""
    text = text.strip().strip('"')
    if not text or not text.isprintable():
        raise Refused("That is not a valid path.")
    if text[:2].replace("/", "\\") == "\\\\":
        raise Refused("Network and device paths are not allowed.")
    path = Path(text).expanduser()
    if path.drive and not path.root:
        raise Refused("Write the full path, such as C:\\Users\\...")
    path = HOME / path
    if os.path.isreserved(path):
        raise Refused("That name is not allowed by Windows.")
    path = path.resolve()
    if not path.is_relative_to(HOME):
        raise Refused(f"I can only use files inside {HOME}.")
    if _blocked(path):
        raise Refused("That folder is off limits because it holds program data, hidden files or secrets.")
    if exists and not path.exists():
        raise Refused(f"{path} does not exist. Use find_files to look for it.")
    return path


def _changeable(path):
    if path == HOME or path in [HOME / name for name in USER_FOLDERS] or PROJECT.is_relative_to(path):
        raise Refused(f"I will not move or delete {path} itself.")
    return path


def _unique(path):
    """path, or 'name (2).ext' and so on if it is taken."""
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def _size(path):
    size = path.stat().st_size if path.is_file() else sum(
        os.lstat(os.path.join(folder, f)).st_size for folder, _, files in os.walk(path) for f in files)
    return f"{size / 1024**2:.1f} MB"


# --- files ---

@action("Find files and folders by name in the user's folder. Returns full paths.",
        words="Words that must all be in the name, for example 'budget xlsx'",
        folder="Folder to search in, for example 'Downloads'. Empty for everywhere")
def find_files(context, words, folder=""):
    root = safe_path(folder) if folder.strip() else HOME
    wanted, found, deadline = words.lower().split(), [], time.monotonic() + 15
    folders, note = deque([root]), ""
    while folders:  # nearest folders first, because that is where people keep things
        try:
            entries = list(os.scandir(folders.popleft()))
        except OSError:
            continue  # no permission, or just removed
        for e in entries:
            if _private(e.name) or e.path == str(PROJECT):
                continue
            if all(w in e.name.lower() for w in wanted):
                found.append(e.path)
            if e.is_dir(follow_symlinks=False) and not e.is_junction() and e.name not in ("node_modules", "__pycache__"):
                folders.append(e.path)
        if len(found) >= 40 or time.monotonic() > deadline:
            note = "\n(The search stopped early; there may be more. Name a folder to narrow it.)"
            break
    return "\n".join(found[:40]) + note if found else "Nothing found." + note


@action("List what is in a folder.", folder="Folder path, for example 'Downloads' or 'Documents\\Work'")
def list_folder(context, folder):
    path = safe_path(folder)
    if not path.is_dir():
        raise Refused("That is not a folder.")
    names = sorted(e.name + ("\\" if e.is_dir() else "") for e in os.scandir(path) if not e.name.startswith("."))
    return f"{path} has {len(names)} items:\n" + "\n".join(names[:100])


@action("Read the start of a text file so you can answer questions about it.", path="File path")
def read_text_file(context, path):
    file = safe_path(path)
    if not file.is_file():
        raise Refused("That is not a file.")
    with open(file, "rb") as f:
        data = f.read(8000)
    if b"\0" in data:
        raise Refused("That is not a text file.")
    return data.decode("utf-8", "replace")


@action("Open a document, picture, music, video or folder in its usual app.", path="File or folder path")
def open_file(context, path):
    target = safe_path(path)
    if target.is_file() and target.suffix.lower() not in OPENABLE:
        raise Refused(f"I do not open {target.suffix or 'unknown'} files, because they can run as programs.")
    os.startfile(target)
    return f"Opened {target}"


@action("Move or rename a file or folder. Missing folders in the destination are created.",
        source="What to move", destination="Existing folder to move it into, or the full new path including the name")
def move_file(context, source, destination):
    src = _changeable(safe_path(source))
    dst = safe_path(destination, exists=False)
    if dst.is_dir() and dst != src:
        dst = safe_path(str(dst / src.name), exists=False)
    if dst.is_relative_to(src) and dst != src:
        raise Refused("A folder cannot be moved into itself.")
    if dst.exists() and not (src.samefile(dst)):
        _changeable(dst)
        if src.is_relative_to(dst):
            raise Refused("That would replace the folder the item is in.")
        context.ask(f"Replace this?\n{dst}\nwith\n{src}\n\nThe old one goes to the Recycle Bin.")
        windows.recycle(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.drive != dst.drive:
        raise Refused("Moving between drives is not supported.")
    os.rename(src, dst)  # on Windows this fails rather than overwrites
    return f"Moved {src} to {dst}"


@action("Delete a file or folder by moving it to the Recycle Bin.", path="File or folder path")
def delete_file(context, path):
    target = _changeable(safe_path(path))
    kind = "folder and everything in it" if target.is_dir() else "file"
    context.ask(f"Move this {kind} to the Recycle Bin?\n{target}\n({_size(target)})")
    windows.recycle(target)
    return f"Moved {target} to the Recycle Bin"


@action("Compress a file or folder into a new .zip next to it. The original stays.", path="File or folder path")
def compress(context, path):
    src = safe_path(path)
    if src == HOME:
        raise Refused("That is your whole user folder. Pick a smaller one.")
    if src.is_file():
        items, skipped = [(src, src.name)], 0
    else:
        items, skipped = [], 0
        for folder, folders, files in os.walk(src):
            if not folders and not files:
                items.append((Path(folder), str(Path(folder).relative_to(src.parent))))
            for name in files:
                file = Path(folder, name)
                if file.is_symlink():
                    skipped += 1
                else:
                    items.append((file, str(file.relative_to(src.parent))))
    target = _unique(src.with_name((src.stem if src.is_file() else src.name) + ".zip"))
    part = _unique(target.with_name(target.name + ".part"))
    try:
        with zipfile.ZipFile(part, "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for file, name in items:
                z.write(file, name)
        os.rename(part, target)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return f"Created {target} ({_size(target)})" + (f". Skipped {skipped} links" if skipped else "")


@action("Extract a .zip into a new folder next to it.", path="Path of the .zip file")
def extract(context, path):
    src = safe_path(path)
    if not zipfile.is_zipfile(src):
        raise Refused("That is not a zip file. I can only extract .zip.")
    target = _unique(src.with_suffix("") if src.suffix else src.with_name(src.name + " extracted"))
    with zipfile.ZipFile(src) as z:
        entries = z.infolist()
        total = sum(e.file_size for e in entries)
        if len(entries) > MAX_ENTRIES or total > min(MAX_UNZIPPED, shutil.disk_usage(src.parent).free - 1024**3):
            raise Refused(f"That zip unpacks to {total / 1024**3:.1f} GB in {len(entries)} files, which is too much.")
        for e in entries:
            name = Path(e.filename)
            if name.is_absolute() or name.drive or name.root or ".." in name.parts or os.path.isreserved(name):
                raise Refused(f"That zip is unsafe: it contains the path {e.filename!r}. Nothing was extracted.")
            if e.flag_bits & 1:
                raise Refused("That zip has a password. Please extract it yourself.")
        target.mkdir()
        try:
            for e in entries:
                out = target / e.filename
                if e.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                with z.open(e) as packed, open(out, "xb") as f:
                    shutil.copyfileobj(packed, f, 1024**2)
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)  # only the folder created above
            raise
    return f"Extracted {len(entries)} items to {target}"


# --- apps ---

_apps = []


@action("Open an installed app by name.", name="App name, for example 'Spotify' or 'Calculator'")
def open_app(context, name):
    if not _apps:
        _apps.extend(a for a in windows.start_apps() if "uninstall" not in a[0].lower())
    wanted = name.lower().strip()
    if not wanted:
        raise Refused("Which app?")
    for test in (lambda n: n == wanted, lambda n: n.startswith(wanted), lambda n: wanted in n):
        if matches := [a for a in _apps if test(a[0].lower())]:
            break
    else:
        raise Refused(f"No app called {name!r} is in the Start menu.")
    if len(matches) > 1:
        raise Refused("Several apps match; ask the user which: " + ", ".join(a[0] for a in matches[:10]))
    os.startfile("shell:AppsFolder\\" + matches[0][1])
    return f"Opened {matches[0][0]}"


@action("List the open windows.")
def list_windows(context):
    return "\n".join(f"{title} [{program}]" for _, title, program in windows.list_windows()) or "No open windows."


@action("Switch to, minimize, maximize or close an open window.",
        window="Part of the window title or the program name, for example 'notepad'",
        what=("What to do", ["switch_to", "minimize", "maximize", "close"]))
def control_window(context, window, what):
    wanted = window.lower().strip()
    found = windows.list_windows() if wanted else []
    matches = [w for w in found if wanted in w[1].lower()] or [w for w in found if wanted in w[2].lower()]
    if not matches:
        raise Refused(f"No open window matches {window!r}.")
    if len(matches) > 1 and what == "close":
        raise Refused("Several windows match; ask the user which: " + "; ".join(w[1] for w in matches[:10]))
    windows.control_window(matches[0][0], what)
    return f"{what.replace('_', ' ')}: {matches[0][1]}"


@action("Control music, video and sound volume.", key=("Which control", list(windows.MEDIA_KEYS)))
def media(context, key):
    for _ in range(5 if key.startswith("volume") else 1):  # one key press is only 2%
        windows.press(windows.MEDIA_KEYS[key])
    return f"Pressed {key.replace('_', ' ')}"


@action("Open a website's home page in the browser.", address="Site name only, for example 'youtube.com'")
def open_website(context, address):
    host = re.sub(r"^https?://", "", address.strip().lower()).rstrip("/")
    if not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}", host):
        raise Refused("Give only a site name such as youtube.com.")
    context.ask(f"Open this website?\nhttps://{host}")
    os.startfile(f"https://{host}")
    return f"Opened https://{host}"


# --- the user's day ---

@action("See the user's day: the time, prayer times and the next prayer, water, vitamins, meals and walks, workout, to-do list, and the user's own cards such as lists, counters, notes and countdowns.")
def my_day(context):
    return context.daily.summary()


@action("See how busy this PC is: processor, memory, graphics card and its temperature, free drive space.")
def pc_status(context):
    return context.pc.summary()


@action("Write down that the user drank water.", ml="How many millilitres, for example 300. Leave empty for one glass, when the user gives no amount")
def log_water(context, ml=""):
    amount = re.fullmatch(r"\s*(\d{1,4})?\s*(ml|millilit(?:er|re)s?)?\s*", ml, re.I)
    if not amount or amount[1] and not 0 < int(amount[1]) <= 5000:
        raise Refused("Give the amount of water in ml, for example 300.")
    context.daily.mark("water", amount[1] or "")
    water = context.daily.view()["water"]
    return f"Water written down. Today: {water['ml']} of {water['goal']} ml"


@action("Write down that the user finished today's workout.")
def log_workout(context):
    if not context.daily.view()["workout"]["done"]:
        context.daily.mark("workout")
    return "Workout marked as done"


@action("Write down that the user prayed, took a vitamin, ate a meal, finished a to-do, or did something from one of their own checklists or lists.",
        kind=("What it was. other: something from the user's own cards", ["prayer", "vitamin", "meal", "todo", "other"]),
        name="Its name in the user's words, for example Asr, zinc, dinner or buy milk. For vitamins, all means every one of today")
def log_done(context, kind, name):
    daily = context.daily
    if kind == "vitamin" and daily.shows("vitamins") and name.strip().lower() in ("", "all", "vitamins", "my vitamins", "all vitamins"):
        left = [v for v in daily.view()["vitamins"] if not v["done"]]
        for v in left:
            daily.mark("vitamin", v["id"])
        return f"Marked as taken: {', '.join(v['name'] for v in left) or 'nothing was left for today'}"
    found = kind != "other" and daily.find(kind, name)
    if not found and (line := match_name(daily.own_lines(), name, lambda r: (r["name"],))):  # it is easy to mix up the lists
        if not line["done"]:
            daily.mark(line["what"], line["key"])
        return f"{line['name']}: marked as done"
    found = found or _named(daily, kind, name)
    if kind == "meal":
        if not found["state"]:
            daily.mark("meal", found["id"])
        return f"{found['name']}: eaten"
    if not found["done"]:
        daily.mark(kind, found["id"])
    return f"{found['name']}: marked as done"


@action("Start the timer for the user's walk after a meal.", meal="Which meal, for example dinner")
def start_walk(context, meal):
    daily = context.daily
    eaten = [m for m in daily.view()["meals"] if m["state"] == "ate"]
    found = eaten[0] if not meal.strip() and len(eaten) == 1 else _named(daily, "meal", meal)
    if found["state"] == "done":
        raise Refused(f"The walk after {found['name'].lower()} was already finished today.")
    for _ in range({"": 2, "ate": 1}.get(found["state"], 0)):  # eaten first, then walking
        daily.mark("meal", found["id"])
    return f"Walk after {found['name'].lower()} started"


@action("Add an amount to one of the user's own counters, for example pages read or cups of coffee.",
        card="The counter's name", amount="Only the number, for example 10. Leave empty when the user gives no number")
def log_amount(context, card, amount=""):
    daily = context.daily
    found = _own_card(daily, card, "counter")
    number = re.fullmatch(r"\s*(?:(\d{1,7}(?:[.,]\d+)?)\D*)?", amount)
    if not number or number[1] and not 0.01 <= float(number[1].replace(",", ".")) <= 1_000_000:
        raise Refused("Nothing was saved. Give the amount as a number.")
    daily.mark("counter", f"{found['id']}:{(number[1] or '').replace(',', '.')}")
    now = daily.find_own(found["title"], "counter")
    return f"{found['title']} written down. Today: {now['total']}" + (f" of {now['goal']}" if now["goal"] else "") + f" {now['unit']}".rstrip()


@action("Start one of the user's own timers.", card="The timer's name")
def start_timer(context, card):
    found = _own_card(context.daily, card, "timer")
    if not found["until"]:
        context.daily.mark("timer", f"{found['id']}:")
    return f"{found['title']} is running, for {found['minutes']} minutes" if not found["until"] else f"{found['title']} was already running"


def _own_card(daily, name, kind):
    cards = daily.own(kind)
    found = daily.find_own(name, kind)
    if not found and len(cards) == 1 and re.fullmatch(rf"\W*(?:(?:my|the)\W+)?(?:{kind})?\W*", name, re.I):
        found = cards[0]  # "start the timer" is clear when there is only one
    if not found:
        names = ", ".join(c["title"] for c in cards)
        raise Refused(f"Nothing was saved. Ask the user which one: {names}." if names else f"Nothing was saved. There is no {kind} on the dashboard.")
    return found


def _named(daily, kind, name):
    found = kind != "other" and daily.find(kind, name)
    if not found:
        rows = daily.own_lines() if kind == "other" else daily.view()[kind + "s"] if daily.shows(kind + "s") else []
        names = [r.get("name") or r.get("text") for r in rows if r.get("counts", True)]
        raise Refused(f"Nothing was saved. Ask the user which one: {', '.join(names)}." if names else "Nothing was saved. There are none on the dashboard today.")
    return found


@action("Add something to the user's to-do list, or to one of their own lists.", text="What to add",
        card="Only for one of the user's own lists: its name. Leave empty for the to-do list")
def add_todo(context, text, card=""):
    if not text.strip():
        raise Refused("What should be on the list?")
    daily, lists = context.daily, context.daily.own("list")
    if (card.strip() and not re.fullmatch(r"\W*(?:my |the )?to.?dos?(?: list)?\W*", card, re.I)) or not daily.shows("todos"):
        found = lists[0] if not card.strip() and len(lists) == 1 else _own_card(daily, card, "list")
        daily.mark("list.add", f"{found['id']}:{text}")
        if len(daily.find_own(found["title"], "list")["items"]) == len(found["items"]):
            raise Refused("That list is full.")
        return f"Added to {found['title']}: {text.strip()[:200]}"
    before = len(context.daily.view()["todos"])
    context.daily.mark("add_todo", text)
    if len(context.daily.view()["todos"]) == before:
        raise Refused("The to-do list is full.")
    return f"Added to the list: {text.strip()[:200]}"


# --- other devices ---

@action("Send a file or folder from this PC to the home server.", path="File or folder path")
def send_to_server(context, path):
    src = safe_path(path)
    if src == HOME:
        raise Refused("That is your whole user folder. Pick a smaller one.")
    remote.check(context.settings)
    context.ask(f"Send this to your home server ({context.settings['server']})?\n{src}\n({_size(src)})")
    return f"Sent to the server as {remote.send(context.settings, src)}"


@action("Run one command on the home server. The user sees and approves the exact command.",
        command="The exact shell command")
def run_on_server(context, command):
    remote.check(context.settings)
    context.ask(f"Run this command on {context.settings['server']}?\n\n{command}")
    return remote.run_command(context.settings, command)


@action("Send a file from this PC to the user's phone. Compress a folder first.", path="File path")
def send_to_phone(context, path):
    src = safe_path(path)
    if not src.is_file():
        raise Refused("Only single files can go to the phone. Compress the folder first, then send the zip.")
    context.phone.check()
    context.ask(f"Send this file to your phone?\n{src}\n({_size(src)})")
    context.phone.offer(src)
    return f"{src.name} is ready to download on the phone page"
