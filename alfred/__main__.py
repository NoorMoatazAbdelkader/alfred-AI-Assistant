"""The desktop app: the overlay window, hotkeys, and the wiring between the parts."""
import ctypes
import json
import logging
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPointF, QRect, QRectF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPen, QPixmap, QRegion
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from . import prayers, remote, settings as store
from .brain import SLEEP_SECONDS, Assistant, ModelError, warm
from .daily import Daily
from .pc import Pc
from .phone import Phone
from .voice import CLOSE_WORDS, Listener, Speaker

STOP_WORDS = re.compile(r"\W*(stop|cancel|never ?mind|be quiet|quiet)\W*", re.I)
DASHBOARD = re.compile(r"\W*(?:(?:please|can you|could you|alfred)\W+)*(?:(?:open|show|display|bring up|pull up)\W+)?"
                       r"(?:(?:me|up|my|the|your)\W+)*dash ?board\W*(?:please)?\W*", re.I)
CLOSE_DASHBOARD = re.compile(r"\W*(?:close|hide)\W+(?:(?:my|the|your)\W+)?dash ?board\W*(?:please)?\W*", re.I)
# Short answers while a reminder is on screen.
REMINDER_DONE = re.compile(r"\W*(?:(?:i|i'm|i am|i've|i have)\W+)?(?:just\W+)?(?:done|did it|finished|prayed|taken|took (?:it|them)|started|okay|ok)\W*", re.I)
REMINDER_LATER = re.compile(r"\W*(?:remind me\W+)?(?:later|snooze|not now)(?:\W+please)?\W*", re.I)
FLOATING = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool


def paint_microphone(painter, on):
    """The microphone light next to the clock: bright when the microphone is open, dark and crossed out when not."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(1.6, 1.6)
    painter.setPen(QPen(QColor("#9cc7f0" if on else "#405f7d"), 2))
    painter.setBrush(QColor("#105596" if on else "#030a1d"))
    painter.drawEllipse(QRectF(3, 3, 34, 34))
    ink = QColor("#ffffff" if on else "#b3c4d8")
    painter.setPen(QPen(ink, 2, c=Qt.PenCapStyle.RoundCap))
    painter.setBrush(ink)
    painter.drawRoundedRect(QRectF(17, 10, 6, 11), 3, 3)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(13, 12, 14, 13), 180 * 16, 180 * 16)
    painter.drawLine(QPointF(20, 25), QPointF(20, 29))
    if not on:
        painter.setPen(QPen(QColor("#e3ecf6"), 2.5, c=Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(11, 29), QPointF(29, 11))


class Page(QWebEnginePage):
    def acceptNavigationRequest(self, url, kind, main_frame):
        return url.isLocalFile() or url.scheme() == "qrc"

    def javaScriptConsoleMessage(self, level, message, line, source):
        logging.warning("overlay line %s: %s", line, message)


class Bridge(QObject):
    """What the overlay page can call."""
    event = Signal(str)

    def __init__(self, app):
        super().__init__()
        self._app = app

    @Slot()
    def ready(self):
        self._app.page_ready()

    @Slot(str)
    def submit(self, text):
        self._app.command(text, spoken=False)

    @Slot(str, bool)
    def answer(self, number, allowed):
        self._app.assistant.answer(number, allowed)

    @Slot()
    def talk(self):
        self._app.talk()

    @Slot()
    def stop(self):
        self._app.stop()

    @Slot()
    def open(self):
        self._app.open()

    @Slot()
    def close(self):
        self._app.close()

    @Slot()
    def dashboard(self):
        self._app.open_dashboard()

    @Slot(result=str)
    def day(self):
        return json.dumps(self._app.daily.view())

    @Slot(result=str)
    def readings(self):
        return json.dumps(self._app.pc.read())

    @Slot(str, str)
    def mark(self, what, name):
        self._app.daily.mark(what, name)

    @Slot(result=str)
    def daySettings(self):
        return json.dumps({"config": self._app.daily.config, "methods": list(prayers.METHODS), "places": {
            place: [latitude, longitude, prayers.method_for(country)]
            for place, (latitude, longitude, country) in prayers.places().items()}})

    @Slot(str, result=str)
    def saveDay(self, text):
        return self._app.daily.configure(json.loads(text))

    @Slot(str)
    def arrange(self, text):
        self._app.daily.arrange(json.loads(text))

    @Slot(str, result=str)
    def saveCard(self, text):
        return self._app.daily.save_card(json.loads(text))

    @Slot(str)
    def removeCard(self, card_id):
        self._app.daily.remove_card(card_id)

    @Slot(str, str, result=str)
    def openLink(self, card_id, item_id):
        """Only what the user typed in as a shortcut, and only from a click: the assistant has no action for it."""
        try:
            if not (target := self._app.daily.link(card_id, item_id)):
                return "Not found"
            os.startfile(target)
        except OSError:
            logging.exception("A shortcut did not open")
            return "Not found"
        self._app.close()  # or he covers what was just opened
        return ""

    @Slot(str, str)
    def remind(self, key, choice):
        self._app.answer_reminder(key, choice)

    @Slot()
    def menu(self):
        self._app.menu.popup(QCursor.pos())

    @Slot(int, int, int, int)
    def area(self, x, y, width, height):
        self._app.view.setMask(QRegion(QRect(x, y, width, height) & self._app.view.rect()))

    @Slot(str)
    def gone(self, used):
        self._app.gone(json.loads(used))

    @Slot(result=str)
    def settings(self):
        s = self._app.settings
        return json.dumps({k: s[k] for k in ("listen", "speak", "server", "server_port", "phone_enabled")}
                          | {"phones": [p["name"] for p in s["phones"]]})

    @Slot(str, result=str)
    def save(self, text):
        return self._app.save(json.loads(text))

    @Slot(bool, result=str)
    def pair(self, away):
        try:
            code = self._app.phone.new_code(away)
            self._app.settings["phone_enabled"] = True
            store.save(self._app.settings)
            return json.dumps(code)
        except OSError as error:
            return json.dumps({"error": f"The phone page could not start: {error}"})

    @Slot(int)
    def forgetPhone(self, index):
        del self._app.settings["phones"][index]
        store.save(self._app.settings)


class Hotkeys(QAbstractNativeEventFilter):
    KEYS = {1: (0x20, "talk"), 2: (0x4A, "open"), 3: (0x44, "open_dashboard")}  # Ctrl+Alt with Space, J and D

    def __init__(self, app):
        super().__init__()
        self._app = app
        self.missing = [number for number, (key, _) in self.KEYS.items()
                        if not ctypes.windll.user32.RegisterHotKey(None, number, 0x4000 | 1 | 2, key)]

    def nativeEventFilter(self, kind, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x312 and msg.wParam in self.KEYS:
            getattr(self._app, self.KEYS[msg.wParam][1])()
            return True, 0
        return False, 0


class App(QObject):
    happened = Signal(dict)  # from any thread to the window thread

    def __init__(self, qt):
        super().__init__()
        self.settings = store.load()
        self.phone = Phone(self.settings)
        self.pc = Pc()
        self.daily = Daily(self.settings, lambda: store.save(self.settings),
                           changed=lambda: self.happened.emit({"kind": "day", "text": ""}))
        self.assistant = self.phone.assistant = Assistant(self.settings, self.phone, daily=self.daily, pc=self.pc)
        self.assistant.listeners.append(self.happened.emit)
        self._spoken = self._from_pc = self.is_open = self._dashboard = False
        self._reminder = None  # the key of the one on screen
        self._page_is_ready, self._waiting = False, []
        self._work, self._voice, self._asking = "starting", "off", False

        def tell(kind, **more):
            self.happened.emit({"kind": kind, "text": "", **more})

        self.speaker = Speaker(lambda on: tell("voice", text="speaking" if on else "off"))
        self.listener = Listener(
            self.speaker, on_command=lambda text: tell("heard_command", text=text),
            on_state=lambda state: tell("voice", text=state), on_mic=lambda is_open: tell("mic", open=is_open),
            on_level=lambda level: tell("level", level=level), on_error=lambda text: tell("error", text=text),
            is_open=lambda: self.is_open)
        self.happened.connect(self._on_event)

        # One see-through window over the whole screen. The page says which part of it Alfred really covers.
        self.view = QWebEngineView()
        self.view.setWindowFlags(FLOATING)
        self.view.setWindowTitle("Alfred")
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.view.setGeometry(QApplication.primaryScreen().availableGeometry())
        self.view.setMask(QRegion(0, 0, 1, 1))
        page = Page(self.view)
        page.setBackgroundColor(Qt.GlobalColor.transparent)
        self.view.setPage(page)
        self._bridge = Bridge(self)
        self._channel = QWebChannel()
        self._channel.registerObject("bridge", self._bridge)
        page.setWebChannel(self._channel)
        self.view.load(QUrl.fromLocalFile(str(Path(__file__).with_name("overlay.html"))))

        # Darkens everything else while a question waits. Clicks go straight through it.
        self.dim = QWidget(None, FLOATING | Qt.WindowType.WindowTransparentForInput)
        self.dim.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.dim.setStyleSheet("background: #010208")
        self.dim.setWindowOpacity(0.6)

        self.menu = QMenu()
        self.menu.addAction("Open Alfred (Ctrl+Alt+J)", self.open)
        self.menu.addAction("Dashboard (Ctrl+Alt+D)", self.open_dashboard)
        self._mute = self.menu.addAction("", self._toggle_mute)
        self.menu.addSeparator()
        self.menu.addAction("Quit Alfred", qt.quit)
        self.tray = QSystemTrayIcon()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda why: why == QSystemTrayIcon.ActivationReason.Trigger and self.open())
        self._show_mic(False)
        self.tray.show()

        self.hotkeys = Hotkeys(self)
        qt.installNativeEventFilter(self.hotkeys)
        if self.hotkeys.missing:
            tell("error", text="Another program already uses Ctrl+Alt with Space, J or D, so that shortcut is off.")
        self._appear()
        threading.Thread(target=self._start_up, daemon=True).start()
        self._clock = QTimer(self, interval=5000)
        self._clock.timeout.connect(self._check_reminders)
        self._used = time.monotonic()
        self._clock.timeout.connect(self._check_sleep)
        self._clock.start()

    def _start_up(self):
        """The slow parts, away from the window."""
        def step(what, run):
            try:
                run()
            except Exception as error:
                logging.exception("Starting %s failed", what)
                self.happened.emit({"kind": "error", "text": f"{what} did not start: {error}"})

        step("Voice", self.speaker.load)
        step("Hearing", self.listener.load)
        if self.settings["phone_enabled"]:
            step("The phone page", self.phone.start)
        step("The AI", lambda: warm(self.settings["model"]))
        self.assistant.emit("state", "idle")
        if self.settings["listen"]:
            self.listener.listen_for_name(True)

    def _check_sleep(self):
        """The voice leaves the graphics card when nobody uses Alfred. Ollama does the same with the AI by itself."""
        if self._work != "idle" or self._voice != "off" or self._asking:
            self._used = time.monotonic()
        elif not self.speaker.asleep and time.monotonic() - self._used > SLEEP_SECONDS:
            threading.Thread(target=self.speaker.sleep, daemon=True).start()

    def _wake(self):
        """Fetch the AI and the voice back while the user is still talking or typing."""
        self._used = time.monotonic()
        threading.Thread(target=self.speaker.load, daemon=True).start()

        def run():
            try:
                warm(self.settings["model"])
            except (OSError, ModelError):
                logging.exception("Loading the AI failed")  # the command itself will report it
        threading.Thread(target=run, daemon=True).start()

    # --- events ---

    def _send_to_page(self, event):
        if self._page_is_ready:
            self._bridge.event.emit(json.dumps(event))
        else:
            self._waiting.append(event)

    def page_ready(self):
        self._page_is_ready = True
        self._send_to_page({"kind": "used", "used": self.settings["used"]})
        waiting, self._waiting = self._waiting, []
        for event in waiting:
            self._send_to_page(event)

    def _on_event(self, event):
        kind, text = event["kind"], event["text"]
        if kind == "heard_command":
            self.command(text, spoken=True)
            return
        if kind == "mic":
            self._show_mic(event["open"])
        elif kind == "user":
            self._from_pc = event["source"] == "You"
        elif kind == "state":
            self._work = text
        elif kind == "voice":
            self._voice = text
            if text == "listening":
                self._wake()
        elif kind == "approval":
            self._asking = True
        elif kind == "approval_done":
            self._asking = False
        elif kind == "error" and self._work == "starting":
            self.tray.showMessage("Alfred", text)
        if kind in ("state", "voice", "approval") and not self._is_quiet():
            self._appear()
        if self._asking and self._from_pc and not self.dim.isVisible():
            self.dim.setGeometry(self.view.screen().geometry())
            self.dim.show()
            self.view.raise_()
        elif not self._asking:
            self.dim.hide()
        if kind not in ("user", "text", "reply"):  # what was said is never written down on screen
            self._send_to_page(event)
        if not self._from_pc:
            return
        if not self.settings["speak"]:
            if kind in ("reply", "error") and text:  # with the voice off, this is the only way to answer
                self.tray.showMessage("Alfred", text)
            return
        if kind == "approval":
            self.speaker.say("I need your approval for this.")
        elif kind == "error":
            self.speaker.say(text)
        elif kind == "reply" and text:
            self.speaker.say(text)
            if self._spoken and text.rstrip().endswith("?"):
                self.listener.talk_now()  # it asked something, so the answer does not need the name

    def _is_quiet(self):
        return self._work == "idle" and self._voice == "off" and not self._asking \
            and not self._reminder and not self.is_open

    def _appear(self):
        """Alfred is only on screen while he has something to do, on the screen where the mouse is."""
        if not self.view.isVisible():
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            self.view.setGeometry(screen.availableGeometry())
            self.view.show()
        self.view.raise_()

    def gone(self, used):
        """The page has faded out."""
        if self._is_quiet():
            self.view.hide()
        if used != self.settings["used"]:
            self.settings["used"] = used  # movements get shorter the more often they are seen
            store.save(self.settings)

    def _show_mic(self, on):
        picture = QPixmap(64, 64)
        picture.fill(Qt.GlobalColor.transparent)
        painter = QPainter(picture)
        paint_microphone(painter, on)
        painter.end()
        self.tray.setIcon(QIcon(picture))
        self.tray.setToolTip("Alfred, microphone " + ("on" if on else "off"))
        self._mute.setText("Turn the microphone off" if self.settings["listen"] else "Turn the microphone on")

    # --- commands ---

    # --- the day ---

    def _check_reminders(self):
        """Show the next reminder, but never in the middle of something else."""
        busy = self._work != "idle" or self._voice != "off" or self._asking or self.is_open and not self._dashboard
        if busy or self._reminder or not self._page_is_ready:
            return
        try:
            reminder = self.daily.due()
        except Exception:
            logging.exception("Checking the reminders failed")
            return
        if reminder:
            self._reminder = reminder["key"]
            self._appear()
            self._send_to_page({"kind": "reminder", "text": "", **reminder})
            if self.settings["speak"]:
                self.speaker.say(reminder["title"] + ".")

    def answer_reminder(self, key, choice):
        if key == self._reminder:
            self._reminder = None
            self.daily.answer(key, choice)

    def open_dashboard(self, typing=True):
        self.is_open = self._dashboard = True
        self._appear()
        if typing:
            self.view.activateWindow()
            self.view.setFocus()
        self._send_to_page({"kind": "dashboard", "text": ""})

    def open(self):
        self.is_open, self._dashboard = True, False
        self._wake()
        self._appear()
        self.view.activateWindow()
        self.view.setFocus()
        self._send_to_page({"kind": "window", "text": "", "open": True, "focus": True})

    def close(self):
        """Alfred leaves the screen but keeps waiting for his name, and a running job carries on."""
        self.is_open = self._dashboard = False
        self._send_to_page({"kind": "window", "text": "", "open": False})

    def command(self, text, spoken):
        self._spoken = spoken
        choice = self._reminder and ("yes" if REMINDER_DONE.fullmatch(text) else "later" if REMINDER_LATER.fullmatch(text) else "")
        if choice:
            self.speaker.stop()
            self.answer_reminder(self._reminder, choice)
            self._send_to_page({"kind": "reminder_done", "text": choice})
        elif DASHBOARD.fullmatch(text):
            self.speaker.stop()
            self.open_dashboard(typing=not spoken)  # a spoken command must not take the keyboard away from a game
        elif CLOSE_WORDS.fullmatch(text) or CLOSE_DASHBOARD.fullmatch(text):
            self.speaker.stop()
            if self.assistant.state == "waiting":
                self.assistant.stop()  # nobody can see the question any more, so the answer is no
            self.close()
        elif STOP_WORDS.fullmatch(text):
            self.stop()
        else:
            self.speaker.stop()
            self._wake()
            if not self._dashboard:  # that stays open, to show what changed
                self.close()
            self.assistant.submit(text)

    def talk(self):
        self.speaker.stop()
        self.listener.talk_now()

    def stop(self):
        self.listener.cancel()
        self.speaker.stop()
        self.assistant.stop()

    def _toggle_mute(self):
        self.settings["listen"] = not self.settings["listen"]
        store.save(self.settings)
        self.listener.listen_for_name(self.settings["listen"])
        self._show_mic(self.settings["listen"])

    def save(self, new):
        """Check and apply the settings form. Returns a message if something is wrong."""
        if new["server"] and not remote.TARGET.fullmatch(new["server"]):
            return "Write the server as name@address, for example sam@192.168.1.20"
        if not str(new["server_port"]).isdigit() or not 0 < int(new["server_port"]) < 65536:
            return "The port must be a number, normally 22"
        try:
            if new["phone_enabled"]:
                self.phone.start()
            else:
                self.phone.stop()
        except OSError as error:
            return f"The phone page could not start: {error}"
        self.settings.update(
            listen=bool(new["listen"]), speak=bool(new["speak"]), server=new["server"],
            server_port=int(new["server_port"]), phone_enabled=bool(new["phone_enabled"]))
        store.save(self.settings)
        self.listener.listen_for_name(self.settings["listen"])
        self._show_mic(self.settings["listen"])
        return ""


def main():
    sys.stdout = sys.stdout or open(os.devnull, "w")  # pythonw has none, and the voice model prints its progress
    sys.stderr = sys.stderr or open(os.devnull, "w")
    store.DATA.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(store.DATA / "alfred.log", maxBytes=500_000, backupCount=1, encoding="utf-8")])
    sys.excepthook = lambda *error: logging.error("Unexpected error", exc_info=error)
    qt = QApplication(sys.argv)
    qt.setApplicationName("Alfred")
    qt.setQuitOnLastWindowClosed(False)

    # Started twice: show the one that is running and leave.
    other = QLocalSocket()
    other.connectToServer("alfred-overlay")
    if other.waitForConnected(300):
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        other.disconnectFromServer()
        return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen("alfred-overlay")

    app = App(qt)
    server.newConnection.connect(lambda: (server.nextPendingConnection().deleteLater(), app.open()))
    qt.exec()


if __name__ == "__main__":
    main()
