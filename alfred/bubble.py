"""The small bubble in the corner of the screen, and the approval card that opens beside it."""
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

FLOATING = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
GOLD, RED = QColor("#ffc44d"), QColor("#ff3a24")
SIZE, SMALL, BIG = 104, 18, 46  # the window, and the bubble's radius when waiting and when busy
NAMES = {"idle": "waiting", "starting": "starting", "listening": "listening", "heard": "thinking",
         "thinking": "thinking", "acting": "working", "waiting": "needs your approval", "speaking": "speaking"}

# The hologram again, with fewer points.
N = 260
_i = np.arange(N)
_y = 1 - 2 * (_i + 0.5) / N
_a = _i * 2.39996
BALL = np.stack([np.sqrt(1 - _y ** 2) * np.cos(_a), _y, np.sqrt(1 - _y ** 2) * np.sin(_a)], 1)
SHADES = [QColor(255, int(58 + 138 * s), int(36 + 41 * s), int(120 + 135 * s)) for s in np.linspace(0, 1, 8)]


def _shape(state, t, level):
    if state in ("listening", "speaking"):
        bumps = np.abs(np.sin(BALL[:, 0] * 5 + t * 3) * np.cos(BALL[:, 1] * 6 - t * 2) * np.sin(BALL[:, 2] * 4 + t))
        return BALL * (0.62 + 0.6 * level * bumps ** 0.7)[:, None]
    if state in ("thinking", "heard"):
        turn = _i / N * 11 + (_i % 2) * math.pi + t
        return np.stack([np.cos(turn) * 0.42, (_i / N - 0.5) * 1.5, np.sin(turn) * 0.42], 1)
    if state == "acting":
        around, tube = _i / N * math.tau * 13, _i * 2.4
        ring = 0.62 + 0.16 * np.cos(tube)
        return np.stack([ring * np.cos(around), 0.16 * np.sin(tube), ring * np.sin(around)], 1)
    if state == "waiting":  # an exclamation mark
        part = _i / N
        up = np.where(part < 0.75, -0.6 + part * 1.05, 0.42 + (part - 0.75) * 0.7)
        return np.stack([(_i * 0.618 % 1 - 0.5) * 0.2, up, np.zeros(N)], 1)
    return BALL * 0.7


def paint_microphone(painter, size, on):
    """The microphone light: gold when the microphone is open, dark and crossed out when it is not."""
    painter.save()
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
    painter.restore()


class Bubble(QWidget):
    """Always on screen, so it is never a secret whether the microphone is open. Grows while Alfred is busy."""

    def __init__(self, on_click, menu):
        super().__init__(None, FLOATING)
        self._on_click, self._menu = on_click, menu
        self._mic, self._state, self._level, self._pressed = False, "idle", 0.0, None
        self._t, self._loud, self._radius, self._points = 0.0, 0.0, float(SMALL), BALL * 0.7
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Alfred bubble")
        self.resize(SIZE, SIZE)
        area = QApplication.primaryScreen().availableGeometry()
        self.move(area.right() - SIZE - 4, area.bottom() - SIZE - 4)
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._step)
        self._describe()

    def set_mic(self, on):
        self._mic = on
        self._describe()

    def set_state(self, state):
        self._state = state
        self._timer.start()
        self._describe()

    def set_level(self, level):
        self._level = level

    def _describe(self):
        text = f"Alfred, {NAMES[self._state]}. Microphone {'on' if self._mic else 'off'}"
        self.setToolTip(f"{text}. Click to open, right-click for more.")
        self.setAccessibleName(text)
        self.update()

    def _step(self):
        self._t += 0.033
        level = self._level if self._state == "listening" else 0.3 + 0.5 * abs(math.sin(self._t * 7) * math.sin(self._t * 3))
        self._loud += (level - self._loud) * 0.35
        self._points = self._points + (_shape(self._state, self._t, self._loud) - self._points) * 0.22
        goal = SMALL if self._state == "idle" else BIG
        self._radius += (goal - self._radius) * 0.25
        if self._state == "idle" and self._radius < SMALL + 0.5:
            self._radius = float(SMALL)
            self._timer.stop()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        middle, r = QPointF(SIZE / 2, SIZE / 2), self._radius
        if r < SMALL + 4:
            p.translate(SIZE / 2 - 20, SIZE / 2 - 20)
            paint_microphone(p, 40, self._mic)
            return
        glow = QRadialGradient(middle, r)
        glow.setColorAt(0, QColor(110, 18, 12, 245))
        glow.setColorAt(1, QColor(14, 3, 3, 245))
        p.setBrush(glow)
        p.setPen(QPen(GOLD if self._mic else QColor("#7a2a20"), 2.5))  # the gold rim means the microphone is open
        p.drawEllipse(middle, r, r)
        turn = 0 if self._state == "waiting" else self._t * 0.9
        x = self._points[:, 0] * math.cos(turn) + self._points[:, 2] * math.sin(turn)
        z = -self._points[:, 0] * math.sin(turn) + self._points[:, 2] * math.cos(turn)
        near = np.clip(((z + 0.8) / 1.6 * 7).astype(int), 0, 7)
        if self._state == "waiting":
            near[:] = 7
        dot = 1.5 * r / BIG
        for px, py, shade in zip(x * r + SIZE / 2, (self._points[:, 1] - z * 0.2) * r + SIZE / 2, near):
            p.setPen(QPen(SHADES[shade], dot + shade * 0.12, c=Qt.PenCapStyle.RoundCap))
            p.drawPoint(QPointF(px, py))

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
            self._on_click()

    def contextMenuEvent(self, event):
        self._menu.popup(event.globalPos())


class Card(QWidget):
    """Asks for approval beside the bubble, without opening the full window."""

    def __init__(self, answer):
        super().__init__(None, FLOATING)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Alfred needs your approval")
        self.setStyleSheet("""
            QFrame#card { background: #260806; border: 1px solid #ffc44d; border-radius: 10px }
            QPlainTextEdit { background: transparent; border: 0; color: #fff0d6; font: 10pt 'Segoe UI' }
            QPushButton { background: #140402; color: #fff0d6; border: 1px solid #ff3a24; border-radius: 5px;
                          padding: 8px 16px; font: 10pt 'Segoe UI' }
            QPushButton:hover, QPushButton:focus { border-color: #ffc44d }
            QPushButton#yes { background: #ffc44d; color: #1c0d02; border-color: #ffc44d }
            QPushButton#yes:focus { border: 2px solid #fff0d6 }
            QPushButton:disabled { background: #4a3520; color: #a08a70 }""")
        frame = QFrame(self, objectName="card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        self._text = QPlainTextEdit(readOnly=True)
        self._no, self._yes = QPushButton("Do not allow"), QPushButton("Allow", objectName="yes")
        self._no.clicked.connect(lambda: answer(False))
        self._yes.clicked.connect(lambda: answer(True))
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(self._no)
        buttons.addWidget(self._yes)
        inside = QVBoxLayout(frame)
        inside.setContentsMargins(12, 12, 12, 12)
        inside.addWidget(self._text)
        inside.addLayout(buttons)

    def ask(self, text, bubble):
        self._text.setPlainText(text)
        self.resize(360, min(420, 110 + 20 * sum(1 + len(line) // 44 for line in text.split("\n"))))
        area = bubble.screen().availableGeometry()
        spot = bubble.frameGeometry()
        x = min(max(area.left() + 8, spot.right() - self.width()), area.right() - self.width() - 8)
        y = spot.top() - self.height() - 4
        self.move(x, y if y > area.top() else spot.bottom() + 4)
        self._yes.setEnabled(False)  # so a click meant for the app underneath cannot allow it by accident
        QTimer.singleShot(600, lambda: self._yes.setEnabled(True))
        self.show()
