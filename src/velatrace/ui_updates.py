"""Updates control: a bell button (React Bits Bell Toggle look), its menu, and a toast (Swipe
Toast look). Clean-room Qt, no React Bits code. The checking itself lives in updates.py; this
module only shows its results. Motion goes through ui_effects, so set_motion(False) snaps it."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from .ui_effects import motion_enabled
from .ui_style import DANGER, _fade, colors

SHADOW = 10


def _panel(painter, rect, radius=12):
    """Solid rounded panel with a soft shadow, as the Glide Select menu draws it."""
    c = colors()
    for spread in range(1, 5):
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(-spread, -spread + 3, spread, spread + 3), radius + spread, radius + spread)
        painter.fillPath(path, _fade(c["shadow"], .16 / spread))
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.fillPath(path, c["solid"])
    painter.setPen(QPen(c["edge"], 1))
    painter.drawPath(path)


def ago(seconds):
    if seconds < 90:
        return "just now"
    minutes = seconds / 60
    if minutes < 90:
        return f"{minutes:.0f} min ago"
    hours = minutes / 60
    return f"{hours:.0f} h ago" if hours < 36 else f"{hours / 24:.0f} days ago"


class BellButton(QPushButton):
    """Icon button with a bell; a red dot when an update waits, and one decaying ring when it arrives."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(34, 32)
        self.setAccessibleName("Updates and release notes")
        self.badge, self.swing = False, 0.0
        self._ring = QVariantAnimation(self, duration=820, startValue=0.0, endValue=1.0)
        self._ring.valueChanged.connect(self._swing)

    def set_badge(self, on, ring=True):
        changed = on and not self.badge
        self.badge = on
        self.setAccessibleDescription("A new version is available" if on else "")
        if changed and ring and motion_enabled() and self.isVisible():
            self._ring.start()
        self.update()

    def _swing(self, t):
        # Five half-swings of 17 degrees, dying out evenly.
        self.swing = 17 * (1 - t) * math.sin(math.pi * 5 * t)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)  # VelaStyle draws the glass button
        c = colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = c["fg"] if self.isEnabled() else c["muted"]
        cx, top = self.width() / 2, self.height() / 2 - 8
        painter.translate(cx, top + 2)  # hangs from its crown
        painter.rotate(self.swing)
        painter.translate(-cx, -(top + 2))
        bell = QPainterPath(QPointF(cx - 6, top + 12))
        bell.cubicTo(QPointF(cx - 6, top + 3), QPointF(cx - 4.5, top + 1.5), QPointF(cx, top + 1.5))
        bell.cubicTo(QPointF(cx + 4.5, top + 1.5), QPointF(cx + 6, top + 3), QPointF(cx + 6, top + 12))
        bell.lineTo(QPointF(cx + 7.5, top + 13.5))
        bell.lineTo(QPointF(cx - 7.5, top + 13.5))
        bell.closeSubpath()
        painter.setPen(QPen(ink, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(bell)
        painter.drawArc(QRectF(cx - 2, top + 14, 4, 3.5), 180 * 16, 180 * 16)  # clapper
        painter.resetTransform()
        if self.badge:
            painter.setPen(QPen(c["solid"], 1.5))
            painter.setBrush(DANGER)
            painter.drawEllipse(QPointF(cx + 6.5, top + 3), 3.5, 3.5)


class UpdatesMenu(QWidget):
    """Popup under the bell: version, status, the actions and the automatic-check switch."""
    check = Signal()
    notes = Signal()
    install = Signal()  # the Update button
    release = Signal()
    skip = Signal()
    auto = Signal(bool)

    def __init__(self, anchor, version, info, auto_on, checking=False, checked_at=0.0):
        super().__init__(anchor, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SHADOW + 14, SHADOW + 12, SHADOW + 14, SHADOW + 12)
        layout.setSpacing(8)
        title = QLabel(f"VelaTrace {version}")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        self.status = QLabel(self._status(info, checking, checked_at))
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        available = bool(info and info.get("is_newer") and not info.get("error"))
        if available:
            update = QPushButton("Update")
            update.setObjectName("primary")
            update.setToolTip("Downloads and installs it after you confirm. KiCad then needs a restart.")
            update.clicked.connect(self.install)
            layout.addWidget(update)
            row = QHBoxLayout()
            for text, signal in (("Release page", self.release), ("Skip this version", self.skip)):
                button = QPushButton(text)
                button.setObjectName("textButton")
                button.clicked.connect(signal)
                row.addWidget(button)
            row.addStretch()
            layout.addLayout(row)
        row = QHBoxLayout()
        self.check_button = QPushButton("Checking…" if checking else "Check for updates")
        self.check_button.setEnabled(not checking)
        self.check_button.clicked.connect(self.check)
        row.addWidget(self.check_button)
        notes = QPushButton("What's new")
        notes.setToolTip("Release notes of the newest version")
        notes.clicked.connect(self.notes)
        notes.setEnabled(bool(info and info.get("notes_markdown")))
        row.addWidget(notes)
        layout.addLayout(row)
        self.auto_box = QCheckBox("Check automatically (once a day)")
        self.auto_box.setChecked(auto_on)
        self.auto_box.setToolTip("Asks GitHub for the latest release. Off by default; nothing else is sent.")
        self.auto_box.toggled.connect(self.auto)
        layout.addWidget(self.auto_box)
        for signal in (self.check, self.notes, self.install, self.release, self.skip):
            signal.connect(self.close)
        self.setFixedWidth(300 + 2 * SHADOW)

    @staticmethod
    def _status(info, checking, checked_at):
        if checking:
            return "Checking GitHub for a newer release…"
        if info is None:
            return "Not checked yet. Updates are checked only when you ask, or daily if you turn it on."
        if info.get("error"):
            return f"Couldn't check: {info['error']}."
        when = ago(max(0.0, time.time() - checked_at))
        if info.get("is_newer"):
            return f"Version {info['latest']} is available (checked {when})."
        return f"You have the latest version (checked {when})."

    def pop(self, anchor):
        self.adjustSize()
        at = anchor.mapToGlobal(QPoint(anchor.width() - self.width() + SHADOW, anchor.height() + 4 - SHADOW))
        screen = (anchor.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        at.setX(max(screen.left(), min(at.x(), screen.right() - self.width())))
        self.move(at)
        self.show()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        _panel(painter, QRectF(self.rect()).adjusted(SHADOW + .5, SHADOW + .5, -SHADOW - .5, -SHADOW - .5))


class Toast(QFrame):
    """Swipe Toast: a card that rises into the window's bottom-right corner, with a title, a dimmer
    line, actions and a close cross. A fuse line burns along the bottom when it closes itself;
    hovering pauses it. Drag it right to dismiss. Escape closes it. Never blocks the window."""
    closed = Signal(str)

    def __init__(self, host, title, text="", actions=(), duration=0):
        super().__init__(host)
        self.host, self.duration, self.left = host, duration, float(duration)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self.setFixedWidth(356)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 10, 12)
        layout.setSpacing(4)
        top = QHBoxLayout()
        heading = QLabel(title)
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        heading.setWordWrap(True)
        top.addWidget(heading, 1)
        cross = QPushButton("✕")
        cross.setObjectName("textButton")
        cross.setAccessibleName("Close")
        cross.setFixedWidth(26)
        cross.clicked.connect(lambda: self.dismiss("close"))
        top.addWidget(cross, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        if text:
            body = QLabel(text)
            body.setObjectName("muted")
            body.setWordWrap(True)
            body.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            layout.addWidget(body)
        if actions:
            row = QHBoxLayout()
            row.setContentsMargins(0, 4, 6, 0)
            row.addStretch()
            for index, (label, callback) in enumerate(actions):
                button = QPushButton(label)
                button.setObjectName("primary" if index == 0 else "textButton")
                button.clicked.connect(lambda _=False, cb=callback, lb=label: (cb(), self.dismiss("action:" + lb)))
                row.insertWidget(1, button) if index else row.addWidget(button)
            layout.addLayout(row)
        self.rise = QVariantAnimation(self, duration=240, startValue=0.0, endValue=1.0)
        self.rise.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.rise.valueChanged.connect(self._place)
        self.tick = QTimer(self, interval=50, timeout=self._burn)
        self.drag, self.offset, self.shown, self._done = None, 0.0, 0.0, False
        self.floor = None  # callable: the lowest y the card may reach in its host
        host.installEventFilter(self)

    def pop(self):
        self.adjustSize()
        self.show()
        self.raise_()
        if motion_enabled():
            self.rise.start()
        else:
            self._place(1.0)
        if self.duration:
            self.tick.start()

    def _place(self, value):
        self.shown = float(value)
        margin = 16
        x = self.host.width() - self.width() - margin + self.offset
        bottom = self.host.height() - margin
        if self.floor is not None:
            bottom = max(self.height() + 8, min(bottom, self.floor()))
        y = bottom - self.height() * self.shown + (1 - self.shown) * margin
        self.move(int(x), int(y))
        self.update()

    def _burn(self):
        if not self.underMouse() and self.isVisible():
            self.left -= self.tick.interval()
            self.update()
            if self.left <= 0:
                self.dismiss("timeout")

    def dismiss(self, reason):
        if self._done:
            return
        self._done = True
        self.tick.stop()
        self.host.removeEventFilter(self)
        self.closed.emit(reason)
        self.close()

    def eventFilter(self, obj, event):
        if obj is self.host and event.type() == event.Type.Resize:
            self._place(self.shown)
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            return self.dismiss("escape")
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        self.drag = event.position().x()

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.offset = max(0.0, event.position().x() - self.drag + self.offset)
            self._place(self.shown)

    def mouseReleaseEvent(self, event):
        self.drag = None
        if self.offset > 40:
            self.dismiss("swipe")
        else:
            self.offset = 0.0
            self._place(self.shown)

    def paintEvent(self, event):
        c = colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.fillPath(path, c["solid"])
        painter.setPen(QPen(_fade(c["focus"], .55), 1))
        painter.drawPath(path)
        if self.duration:
            share = max(0.0, self.left / self.duration)
            painter.setClipPath(path)
            painter.setPen(QPen(c["focus"], 2.5))
            painter.drawLine(QPointF(rect.left(), rect.bottom() - 1), QPointF(rect.left() + rect.width() * share,
                                                                               rect.bottom() - 1))
