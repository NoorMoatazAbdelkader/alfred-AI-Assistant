"""The desktop app: overlay window, microphone light, hotkeys, and the wiring between the parts."""
import ctypes
import json
import logging
import re
import sys
import threading
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPointF, QRectF, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon, QWidget

from . import remote, settings as store
from .brain import Assistant, ModelError, warm
from .phone import Phone
from .voice import CLOSE_WORDS, Listener, Speaker

FLOATING = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
STOP_WORDS = re.compile(r"\W*(stop|cancel|never ?mind|be quiet|quiet)\W*", re.I)
GOLD, RED = QColor("#ffc44d"), QColor("#ff3a24")


def paint_microphone(painter, size, on):
    """The microphone light: gold when the microphone is open, dark and crossed out when it is not."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 40, size / 40)
    painter.setPen(QPen(RED, 2))
    painter.setBrush(GOLD if on else QColor("#1a0504"))
    painter.drawEllipse(QRectF(3, 3, 34, 34))
    ink = QColor("#1c0d02") if on else QColor("#c9a08c")
    painter.setPen(QPen(ink, 2, c=Qt.PenCapStyle.RoundCap))
    painter.setBrush(ink)
    painter.drawRoundedRect(QRectF(17, 10, 6, 11), 3, 3)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(13, 12, 14, 13), 180 * 16, 180 * 16)
    painter.drawLine(QPointF(20, 25), QPointF(20, 29))
    if not on:
        painter.setPen(QPen(RED, 2.5, c=Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(11, 29), QPointF(29, 11))


class Light(QWidget):
    """Always on screen, so it is never a secret whether the microphone is open."""

    def __init__(self, app):
        super().__init__(None, FLOATING)
        self._app, self._on, self._pressed = app, False, None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.resize(40, 40)
        corner = QApplication.primaryScreen().availableGeometry().bottomRight()
        self.move(corner.x() - 56, corner.y() - 56)
        self.set_on(False)

    def set_on(self, on):
        self._on = on
        text = "Microphone on, waiting for \"Jarvis\"" if on else "Microphone off"
        self.setToolTip(f"{text}. Click to open, right-click for more.")
        self.setAccessibleName(text)
        self.update()

    def paintEvent(self, _):
        paint_microphone(QPainter(self), 40, self._on)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event):
        if self._pressed and (event.globalPosition().toPoint() - self._pressed).manhattanLength() > 6:
            self._pressed = None
            self.windowHandle().startSystemMove()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = None
            self._app.open(typing=True)

    def contextMenuEvent(self, event):
        self._app.menu.popup(event.globalPos())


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
    def hide(self):
        self._app.hide()

    @Slot()
    def drag(self):
        self._app.view.windowHandle().startSystemMove()

    @Slot(result=str)
    def settings(self):
        s = self._app.settings
        return json.dumps({k: s[k] for k in ("listen", "speak", "server", "server_port", "phone_enabled")}
                          | {"phones": [p["name"] for p in s["phones"]]})

    @Slot(str, result=str)
    def save(self, text):
        return self._app.save(json.loads(text))

    @Slot(result=str)
    def pair(self):
        try:
            code = self._app.phone.new_code()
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
    KEYS = {1: (0x20, "talk"), 2: (0x4A, "open")}  # Ctrl+Alt+Space, Ctrl+Alt+J

    def __init__(self, app):
        super().__init__()
        self._app = app
        self.missing = [number for number, (key, _) in self.KEYS.items()
                        if not ctypes.windll.user32.RegisterHotKey(None, number, 0x4000 | 1 | 2, key)]

    def nativeEventFilter(self, kind, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x312 and msg.wParam in self.KEYS:
            if self.KEYS[msg.wParam][1] == "talk":
                self._app.talk()
            else:
                self._app.open(typing=True)
            return True, 0
        return False, 0


class App(QObject):
    happened = Signal(dict)  # from any thread to the window thread

    def __init__(self, qt):
        super().__init__()
        self.settings = store.load()
        self.phone = Phone(self.settings)
        self.assistant = self.phone.assistant = Assistant(self.settings, self.phone)
        self.assistant.listeners.append(self.happened.emit)
        self._spoken = self._from_pc = self.is_open = False
        self._page_is_ready, self._waiting = False, []

        def tell(kind, **more):
            self.happened.emit({"kind": kind, "text": "", **more})

        self.speaker = Speaker(lambda on: tell("voice", text="speaking" if on else "off"))
        self.listener = Listener(
            self.speaker, on_command=lambda text: tell("heard_command", text=text),
            on_state=lambda state: tell("voice", text=state), on_mic=lambda is_open: tell("mic", open=is_open),
            on_level=lambda level: tell("level", level=level), on_error=lambda text: tell("error", text=text),
            is_open=lambda: self.is_open)
        self.happened.connect(self._on_event)

        self.view = QWebEngineView()
        self.view.setWindowFlags(FLOATING)
        self.view.setWindowTitle("Jarvis")
        self.view.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.view.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        page = Page(self.view)
        page.setBackgroundColor(Qt.GlobalColor.transparent)
        self.view.setPage(page)
        self._bridge = Bridge(self)
        self._channel = QWebChannel()
        self._channel.registerObject("bridge", self._bridge)
        page.setWebChannel(self._channel)
        screen = QApplication.primaryScreen().availableGeometry()
        self.view.resize(min(960, screen.width()), min(680, screen.height()))
        self.view.move(screen.center() - self.view.rect().center())
        self.view.load(QUrl.fromLocalFile(str(Path(__file__).with_name("overlay.html"))))

        self.menu = QMenu()
        self.menu.addAction("Open Jarvis (Ctrl+Alt+J)", lambda: self.open(typing=True))
        self._mute = self.menu.addAction("", self._toggle_mute)
        self.menu.addSeparator()
        self.menu.addAction("Quit Jarvis", qt.quit)
        self.light = Light(self)
        self.light.show()
        self.tray = QSystemTrayIcon()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(
            lambda why: why == QSystemTrayIcon.ActivationReason.Trigger and self.open(typing=True))
        self._show_mic(False)
        self.tray.show()

        self.hotkeys = Hotkeys(self)
        qt.installNativeEventFilter(self.hotkeys)
        if self.hotkeys.missing:
            tell("error", text="Another program already uses Ctrl+Alt+Space or Ctrl+Alt+J, so that shortcut is off.")
        self.open(typing=False)
        threading.Thread(target=self._start_up, daemon=True).start()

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
        self._send_state("Loading the AI into the graphics card")
        step("The AI", lambda: warm(self.settings["model"]))
        self.assistant.emit("state", "idle")
        if self.settings["listen"]:
            self.listener.listen_for_name(True)

    def _send_state(self, text):
        self.happened.emit({"kind": "starting", "text": text})

    def _warm_again(self):
        """The AI leaves the graphics card after 30 quiet minutes; fetch it back while the user is still talking."""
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
        elif kind == "approval" or (kind == "voice" and text == "listening"):
            self.open(typing=False)
            if kind == "voice":
                self._warm_again()
        self._send_to_page(event)
        if not (self.settings["speak"] and self._from_pc):
            return
        if kind == "approval":
            self.speaker.say("I need your approval for this.")
        elif kind == "error":
            self.speaker.say(text)
        elif kind == "reply" and text:
            self.speaker.say(text)
            if self._spoken and text.rstrip().endswith("?"):
                self.listener.talk_now()  # it asked something, so the answer does not need the name

    def _show_mic(self, on):
        self.light.set_on(on)
        picture = QPixmap(64, 64)
        picture.fill(Qt.GlobalColor.transparent)
        painter = QPainter(picture)
        paint_microphone(painter, 64, on)
        painter.end()
        self.tray.setIcon(QIcon(picture))
        self.tray.setToolTip("Jarvis, microphone " + ("on" if on else "off"))
        self._mute.setText("Turn the microphone off" if self.settings["listen"] else "Turn the microphone on")

    # --- commands ---

    def open(self, typing):
        if not self.view.isVisible():
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            self.view.move(screen.availableGeometry().center() - self.view.rect().center())
        self.is_open = True
        self.view.show()
        self.view.raise_()
        if typing:
            self.view.activateWindow()
            self.view.setFocus()
            self._send_to_page({"kind": "focus", "text": ""})

    def hide(self):
        """Close the window. Jarvis keeps waiting next to the clock, and a running job carries on."""
        self.is_open = False
        self.view.hide()

    def command(self, text, spoken):
        self._spoken = spoken
        if CLOSE_WORDS.fullmatch(text):
            self.speaker.stop()
            if self.assistant.state == "waiting":
                self.assistant.stop()  # nobody can see the question any more, so the answer is no
            self.hide()
        elif STOP_WORDS.fullmatch(text):
            self.stop()
        else:
            self.speaker.stop()
            self.assistant.submit(text)

    def talk(self):
        self.speaker.stop()
        self.open(typing=False)
        self.listener.talk_now()

    def stop(self):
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
    store.DATA.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(store.DATA / "jarvis.log", maxBytes=500_000, backupCount=1, encoding="utf-8")])
    sys.excepthook = lambda *error: logging.error("Unexpected error", exc_info=error)
    qt = QApplication(sys.argv)
    qt.setApplicationName("Jarvis")
    qt.setQuitOnLastWindowClosed(False)

    # Started twice: show the one that is running and leave.
    other = QLocalSocket()
    other.connectToServer("jarvis-overlay")
    if other.waitForConnected(300):
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        other.disconnectFromServer()
        return
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.listen("jarvis-overlay")

    app = App(qt)
    server.newConnection.connect(lambda: (server.nextPendingConnection().deleteLater(), app.open(typing=True)))
    qt.exec()


if __name__ == "__main__":
    main()
